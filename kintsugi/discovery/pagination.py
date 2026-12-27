"""pagination-Discovery mit 404-Terminierung (I0.9.5).

docs/02-site-packs.md §Beispiel (``discovery``-Block) und docs/01-architecture.md
§Komponenten/Discovery ("Getrennt vom Fetch, weil sich Paginierungsschemata
unabhaengig vom Seitenlayout aendern").

F1 ist der Grund, dass es dieses Modul gibt: books.toscrape.com liefert **keine**
``sitemap.xml`` und **keine** ``robots.txt`` (beide HTTP 404), das Pack laeuft
deshalb ueber ``catalogue/page-{n}.html``. Verifiziert: 20 Produktlinks je Seite,
``page-51.html`` -> 404, 1000 Produkte gesamt — bequem ueber der DoD-Schwelle.

Jede Index-Seite laeuft durch **denselben** Fetcher wie jede andere Anfrage, die
robots-Pruefung und der 0.5-rps-Limiter gelten also auch hier. Die Ausgabe ist
stabil sortiert — die Duplikatregel des Record-Writers (I0.9.3) haengt an dieser
Reihenfolge.

Zwei Formen (``discovery.emit``):

- ``links`` (books): die paginierten Seiten sind ein Index, geliefert werden die
  Links darauf. Der Walk holt jede Index-Seite und endet am 404 oder an einer Seite
  ohne neue Links.
- ``pages`` (quotes): die paginierten Seiten **sind** die Datenseiten — N Entitaeten
  je Seite, kein Link auf ein Detail. Geliefert werden die Seiten-URLs
  ``page_start..page_stop`` selbst, **ohne** sie zu holen: sonst wuerde jede Seite
  zweimal abgerufen, einmal hier und einmal vom Runner. robots und Rate Limit greifen
  beim Abruf durch den Runner.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import TYPE_CHECKING
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from kintsugi.discovery.base import DiscoveryContext, register
from kintsugi.fetch.robots import RobotsDenied

if TYPE_CHECKING:
    from kintsugi.packs.model import SitePack

__all__ = ["PaginationDiscovery"]

_DEFAULT_LINK_SELECTOR = "article.product_pod h3 a"
# Harte Sicherheitsschranke, falls ein Pager nie 404t und nie leer wird.
_HARD_MAX_PAGES = 5000


@register("pagination")
class PaginationDiscovery:
    """Laeuft ``url_template`` mit ``{n}`` ab, bis 404 oder eine leere Seite."""

    def discover(self, pack: SitePack, ctx: DiscoveryContext) -> Iterator[str]:
        disc = pack.discovery
        template = disc.url_template
        if not template:
            raise ValueError("pagination braucht discovery.url_template")
        pattern = re.compile(disc.url_pattern) if disc.url_pattern else None
        if disc.emit == "pages":
            yield from self._pages(pack, ctx, template, pattern)
            return
        selector = disc.link_selector or _DEFAULT_LINK_SELECTOR
        max_pages = disc.page_stop or _HARD_MAX_PAGES

        seen: set[str] = set()
        yielded = 0
        n = disc.page_start
        pages_walked = 0

        while pages_walked < max_pages:
            index_url = template.replace("{n}", str(n))
            try:
                result = ctx.fetcher.fetch(index_url)
            except RobotsDenied:
                # robots verbietet die Index-Seite -> nichts zu entdecken.
                ctx.counters.skip_robots()
                return
            ctx.counters.record_http(result.http_status, fetch_ms=float(result.elapsed_ms))

            # 404 oder irgendein Nicht-2xx beendet den Lauf (Terminator).
            if not (200 <= result.http_status < 300):
                return

            new_on_page = 0
            tree = LexborHTMLParser(result.text)
            for node in tree.css(selector):
                href = node.attributes.get("href")
                if not href:
                    continue
                # Relative hrefs erst aufloesen, dann gegen url_pattern filtern.
                absolute = urljoin(index_url, href)
                if pattern is not None and not pattern.search(absolute):
                    continue
                if absolute in seen:
                    continue
                seen.add(absolute)
                if yielded >= disc.max_urls_per_run:
                    return
                yield absolute
                yielded += 1
                new_on_page += 1
                ctx.counters.urls_discovered += 1

            # Seite ohne neue URLs: ein Pager, der auf die letzte Seite klemmt,
            # statt zu 404en — sonst liefe der Walk endlos.
            if new_on_page == 0:
                return
            n += 1
            pages_walked += 1

    def _pages(
        self,
        pack: SitePack,
        ctx: DiscoveryContext,
        template: str,
        pattern: re.Pattern[str] | None,
    ) -> Iterator[str]:
        """``emit: pages`` — die Seiten-URLs selbst, inklusive ``page_stop``."""
        disc = pack.discovery
        if disc.page_stop is None:  # pragma: no cover - das Pack-Modell verlangt es
            raise ValueError("discovery.emit 'pages' braucht page_stop")
        yielded = 0
        for n in range(disc.page_start, disc.page_stop + 1):
            url = template.replace("{n}", str(n))
            if pattern is not None and not pattern.search(url):
                continue
            if yielded >= disc.max_urls_per_run:
                return
            yield url
            yielded += 1
            ctx.counters.urls_discovered += 1
