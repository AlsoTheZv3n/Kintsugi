"""DiscoveryMutation M10: greift an der URL-Schicht an, nicht am Dokument (I1.6.3).

docs/07-test-targets.md §Mutationskatalog (M10) und docs/01-architecture.md
§Discovery („Getrennt vom Fetch, weil sich Paginierungsschemata unabhaengig vom
Seitenlayout aendern"). M10 stellt das Paginierungsschema der Quelle auf eine
Cursor-Form um (``?cursor=<opak>``). Kein Selektor bricht dabei und kein Feld fehlt
— die Aufzaehlung liefert schlicht keine URL mehr, und das Zeilenzahl-Signal feuert.

Eine „Site" ist hier eine Abbildung URL -> Seite: was die Quelle offline unter
welcher Adresse ausliefert (``pages.load_site``). ``discover_offline`` faehrt die
**echte** Strategie des Packs (``pagination``, ``seed_list``) gegen diese Abbildung
und behaelt, was dabei tatsaechlich eine Seite liefert. Die drei Phase-1-Quellen
decken drei Formen ab:

- **books** — ``pagination`` ueber Index-Seiten, die auf Detailseiten verlinken
  (F1: keine sitemap.xml, 20 Links je Seite, die Seite nach der letzten 404). M10
  schreibt die Produktlinks der Index-Seiten auf die Cursor-Form um;
  ``discovery.url_pattern`` trifft danach nichts mehr.
- **quotes** — ``pagination``, aber die Listen-Seiten **sind** die Datenseiten
  (kein ``link_selector``, kein ``url_pattern``). M10 zieht die Seiten von
  ``/js/page/{n}/`` nach ``?cursor=…`` um; die alten Adressen antworten 404.
- **scrapethissite** — ``seed_list``. Die Seeds stehen fest im Pack; M10 nimmt den
  ``year``-Parameter aus dem Schema, die Seeds laufen ins Leere.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from selectolax.lexbor import LexborHTMLParser

from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.discovery import DiscoveryContext, get_strategy
from kintsugi.fetch.base import FetchOutcome, FetchResult
from kintsugi.harness.mutations import ALL_SOURCES, MutationKind, mutation
from kintsugi.quality.counters import RunCounters

if TYPE_CHECKING:
    from collections.abc import Mapping

    from kintsugi.harness.pages import Page
    from kintsugi.packs.model import SitePack

__all__ = ["SiteFetcher", "discover_offline", "listing_urls", "m10_change_pagination"]

_DEFAULT_LINK_SELECTOR = "article.product_pod h3 a"
_RUN_ID = UUID(int=0)  # die Discovery braucht eine Lauf-id; der Harness hat keinen Lauf


class SiteFetcher:
    """Fetcher ueber eine Site-Abbildung: was fehlt, ist ein echter HTTP 404."""

    def __init__(self, site: Mapping[str, Page]) -> None:
        self._site = site
        self.requested: list[str] = []

    def fetch(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> FetchResult:
        self.requested.append(url)
        page = self._site.get(url)
        status = 404 if page is None or page.http_status is None else page.http_status
        return FetchResult(
            url=url,
            final_url=url,
            http_status=status,
            headers={} if page is None else dict(page.headers),
            body=b"" if page is None else page.body,
            content_type=None if page is None else page.content_type,
            encoding="utf-8",
            elapsed_ms=0,
            fetcher="harness",
            from_cache=False,
            outcome=FetchOutcome.ok if status == 200 else FetchOutcome.not_found,
        )


def _links_to_details(pack: SitePack) -> bool:
    """True, wenn die Paginierung Index-Seiten ablaeuft und deren Links liefert."""
    disc = pack.discovery
    return disc.strategy == "pagination" and bool(disc.link_selector or disc.url_pattern)


def listing_urls(pack: SitePack, site: Mapping[str, Page]) -> list[str]:
    """Die Listen-/Index-URLs, die das Template des Packs auf der Site trifft."""
    disc = pack.discovery
    if disc.strategy != "pagination" or not disc.url_template:
        return []
    out: list[str] = []
    n = disc.page_start
    while disc.page_stop is None or n <= disc.page_stop:
        url = disc.url_template.replace("{n}", str(n))
        page = site.get(url)
        if page is None or page.http_status != 200:
            break
        out.append(url)
        n += 1
    return out


def discover_offline(pack: SitePack, site: Mapping[str, Page]) -> list[str]:
    """Die URLs, die ein Lauf ueber ``site`` entdeckt (in stabiler Reihenfolge).

    Laeuft die registrierte Strategie des Packs mit einem ``SiteFetcher``. Einzige
    Ausnahme: eine Paginierung, deren Listen-Seiten selbst die Datenseiten sind
    (quotes) — ``PaginationDiscovery`` liefert nur die *Links* einer Index-Seite,
    fuer diese Form also nichts. Dort gelten die Listen-Seiten selbst als entdeckt.
    """
    if pack.discovery.strategy == "pagination" and not _links_to_details(pack):
        return listing_urls(pack, site)
    context = DiscoveryContext(fetcher=SiteFetcher(site), run_id=_RUN_ID, counters=RunCounters())
    return list(get_strategy(pack.discovery.strategy).discover(pack, context))


def _cursor(seed: int, *parts: str) -> str:
    return hashlib.sha256(":".join((str(seed), *parts)).encode("utf-8")).hexdigest()[:12]


def _with_cursor(url: str, token: str, *, drop: frozenset[str] = frozenset()) -> str:
    """Dieselbe Adresse in Cursor-Form: ``?cursor=<token>`` statt der Seitenangabe."""
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parts.query) if key not in drop]
    query.append(("cursor", token))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


@mutation(
    id="M10",
    kind=MutationKind.DiscoveryMutation,
    expect_without_healer=HarnessOutcome.escalated,
    expect_with_healer=HarnessOutcome.auto_healed,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.row_count_anomaly, IncidentKind.fill_rate_drop),
)
def m10_change_pagination(pack: SitePack, site: Mapping[str, Page], seed: int) -> dict[str, Page]:
    """M10: Paginierungsschema geaendert (`?page=2` -> `?cursor=abc`)."""
    out: dict[str, Page] = dict(site)
    disc = pack.discovery

    if _links_to_details(pack):
        # Index-Seiten verlinken ihre Produkte in Cursor-Form: das url_pattern des
        # Packs (…/catalogue/<slug>/index.html) trifft keinen einzigen Link mehr.
        selector = disc.link_selector or _DEFAULT_LINK_SELECTOR
        for url in listing_urls(pack, site):
            tree = LexborHTMLParser(site[url].text)
            for node in tree.css(selector):
                href = node.attributes.get("href") or ""
                node.attrs["href"] = "?cursor=" + _cursor(seed, url, href)
            out[url] = site[url].with_body((tree.html or "").encode("utf-8"))
        return out

    if disc.strategy == "pagination":
        # Die Listen-Seiten ziehen um: unter /page/{n}/ antwortet nichts mehr.
        base_url = (disc.url_template or "").split("{n}", 1)[0]
        for url in listing_urls(pack, site):
            page = out.pop(url)
            out[_with_cursor(base_url, _cursor(seed, url))] = page
        return out

    # seed_list: die Seeds des Packs adressieren die Seiten ueber einen Parameter,
    # den das neue Schema nicht mehr kennt.
    for url in disc.seeds:
        if url not in out:
            continue
        page = out.pop(url)
        keys = frozenset(key for key, _ in parse_qsl(urlsplit(url).query))
        out[_with_cursor(url, _cursor(seed, url), drop=keys)] = page
    return out
