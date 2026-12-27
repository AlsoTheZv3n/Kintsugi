"""Lokaler Fixture-Server fuer den offline books-Corpus (I0.9.9).

docs/07 warnt: 0.5 rps ueber ~1050 URLs sind ~35 Minuten und die Sandbox-Seiten
verschwinden. Die DoD laeuft deshalb gegen diesen Server. Er

- bindet ``127.0.0.1`` auf einem ephemeren Port (0),
- spielt die aufgenommenen ``ETag``/``Last-Modified`` zurueck und beantwortet
  ``If-None-Match`` mit einem koerperlosen ``304``,
- sendet ``Content-Type: text/html`` **ohne** charset-Parameter, genau wie die
  echte Seite — ein erfundenes ``charset=utf-8`` machte den Charset-Test hohl,
- liefert **404** fuer ``/robots.txt``, ``/sitemap.xml`` und jeden Pfad ausserhalb
  des Manifests (u. a. ``/catalogue/page-13.html``) und uebt so die
  robots-404-allow-all-Regel und den Paginierungs-Terminator offline (F1).
"""

from __future__ import annotations

import gzip
import json
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlsplit

CORPUS = Path(__file__).resolve().parents[1] / "fixtures" / "books.toscrape.com" / "book" / "corpus"

# 404 auch fuer diese Pfade — F1 (robots/sitemap fehlen live) explizit geuebt.
_ALWAYS_404 = frozenset({"/robots.txt", "/sitemap.xml"})


def _load_manifest() -> dict[str, dict[str, Any]]:
    return json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))


class _Handler(BaseHTTPRequestHandler):
    manifest: ClassVar[dict[str, dict[str, Any]]] = {}

    def log_message(self, *args: object) -> None:
        """Kein stderr-Rauschen in der Testausgabe."""

    def _entry(self) -> dict[str, Any] | None:
        path = self.path.split("?", 1)[0]
        if path in _ALWAYS_404:
            return None
        return self.manifest.get(path)

    def do_GET(self) -> None:
        entry = self._entry()
        if entry is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        etag = entry.get("etag")
        if etag and self.headers.get("If-None-Match") == etag:
            # Bedingte Anfrage, unveraendert: koerperlos, aber Validatoren zurueck.
            self.send_response(304)
            self.send_header("ETag", etag)
            if entry.get("last_modified"):
                self.send_header("Last-Modified", entry["last_modified"])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        body = gzip.decompress((CORPUS / entry["blob"]).read_bytes())
        self.send_response(entry.get("http_status", 200))
        # Content-Type woertlich, ohne charset — wie die echte Seite.
        self.send_header("Content-Type", entry.get("content_type", "text/html"))
        if etag:
            self.send_header("ETag", etag)
        if entry.get("last_modified"):
            self.send_header("Last-Modified", entry["last_modified"])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FixtureServer:
    """Startet den Corpus-Server in einem Thread und liefert die Basis-URL."""

    def __init__(self) -> None:
        handler = type("BooksHandler", (_Handler,), {"manifest": _load_manifest()})
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        host, port = self._server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> FixtureServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


# --- Mehrzeilen-Quellen: quotes und scrapethissite (#129) ----------------------------


@dataclass
class Route:
    """Was der Server unter einem Pfad (samt Query) antwortet."""

    body: bytes
    content_type: str = "text/html"
    status: int = 200


class SiteServer:
    """Ein Server ueber eine Routentabelle — fuer die Quellen ohne eigenen Corpus.

    Die Tabelle ist nach **Pfad samt Query** geschluesselt: scrapethissite liefert
    unter demselben Pfad die Huelle (``?year=2015``) und die AJAX-Antwort
    (``?ajax=true&year=2015``). Was fehlt, ist ein 404 — auch ``/robots.txt``, also
    „alles erlaubt". ``routes`` darf zwischen zwei Laeufen geaendert werden (eine Seite
    faellt aus, eine Antwort aendert sich); ``requests`` haelt jede Anfrage mit ihren
    Headern fest.
    """

    def __init__(self, routes: dict[str, Route]) -> None:
        self.routes = dict(routes)
        self.requests: list[tuple[str, dict[str, str]]] = []
        owner = self

        class _SiteHandler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                """Kein stderr-Rauschen in der Testausgabe."""

            def do_GET(self) -> None:
                headers = {name.lower(): value for name, value in self.headers.items()}
                owner.requests.append((self.path, headers))
                route = owner.routes.get(self.path)
                body = b"" if route is None else route.body
                self.send_response(404 if route is None else route.status)
                if route is not None:
                    self.send_header("Content-Type", route.content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _SiteHandler)
        host, port = self._server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def hits(self, path: str) -> int:
        """Wie oft genau dieser Pfad (samt Query) angefragt wurde."""
        return sum(1 for requested, _ in self.requests if requested == path)

    def __enter__(self) -> SiteServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


def _path_of(url: str) -> str:
    parts = urlsplit(url)
    return parts.path + (f"?{parts.query}" if parts.query else "")


def quotes_routes() -> dict[str, Route]:
    """Die ``/js/page/{n}/``-Seiten aus dem Golden-Bestand (je Seite mehrere Zitate)."""
    from kintsugi.harness.pages import load_baseline

    return {
        _path_of(page.url): Route(page.body, page.content_type or "text/html")
        for page in load_baseline("quotes_js").pages
    }


# Die Seite, die den AJAX-Endpunkt nachlaedt: Kopf, Navigation, Jahresauswahl und eine
# Tabelle mit **leerem** Rumpf — die Filme stehen nicht im Markup.
_AJAX_SHELL = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Oscar Winning Films: AJAX and Javascript | Scrape This Site</title>
</head>
<body>
<nav id="site-nav"><a href="/">Scrape This Site</a> <a href="/pages/">Sandbox</a>
<a href="/lessons/">Lessons</a> <a href="/faq/">FAQ</a></nav>
<div class="container">
<h1>Oscar Winning Films: AJAX and Javascript</h1>
<p class="lead">Click through a bunch of great films. Learn how content is added to the page
asynchronously with Javascript and how you can scrape it. The table below stays empty until
the browser has asked the server for the films of the selected year.</p>
<p>Choose a Year to View Films</p>
<div class="year-links">{years}</div>
<table class="table" id="oscars">
<thead><tr><th>Title</th><th>Nominations</th><th>Awards</th><th>Best Picture</th></tr></thead>
<tbody id="table-body"></tbody>
</table>
</div>
<footer><p>Lessons and Videos &copy; Hartley Brody 2023</p></footer>
<script>var year = "{year}"; /* laedt ?ajax=true&year=... nach */</script>
</body>
</html>
"""


def scrapethissite_routes() -> dict[str, Route]:
    """Je Jahr die Huelle (HTML) und die AJAX-Antwort (JSON) aus dem Golden-Bestand."""
    from kintsugi.harness.pages import load_baseline

    pages = load_baseline("scrapethissite_ajax").pages
    years = [urlsplit(page.url).query.split("=", 1)[1] for page in pages]
    links = " ".join(f'<a href="?year={year}" class="year-link">{year}</a>' for year in years)
    routes: dict[str, Route] = {}
    for page, year in zip(pages, years, strict=True):
        path = urlsplit(page.url).path
        shell = _AJAX_SHELL.format(years=links, year=year).encode("utf-8")
        routes[f"{path}?year={year}"] = Route(shell)
        routes[f"{path}?ajax=true&year={year}"] = Route(page.body, "application/json")
    return routes
