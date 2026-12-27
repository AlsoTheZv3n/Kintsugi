"""Die Seiten eines Harness-Laufs: der Golden-Bestand als Fetch-Ausgaenge (E1.6).

docs/07-test-targets.md §Umsetzung. Der Mutations-Harness bricht **gespeicherte**
Seiten, nie eine lebende Quelle. Dieses Modul liefert dafuer die Form, in der ein
Lauf seine Seiten sieht — URL, Status, Header, Rohkoerper —, und laedt je Phase-1-
Quelle den **Basislauf**: die ``baseline``-gelabelten Golden-Fixtures samt ihrem
``expected.json``.

Nur die ``baseline``-Fixtures bilden den Basislauf, nicht die Randklassen: eine
``edge:zero_results``- oder ``edge:missing_optional``-Seite ist Replay-Material,
kein Abbild eines gesunden Produktionslaufs. Mit ihnen im Nenner laege schon der
unmutierte Lauf unter ``min_fill_rate`` und jede Mutation saehe aus wie ein Bruch.

Dekomprimiert und geparst wird jede Fixture genau einmal je ``BaselineRun``
(``parse_count`` — derselbe Zaehler wie beim Replay-Corpus); mutierte Dokumente
sind neue Dokumente und entstehen erst bei der Mutation.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from kintsugi.harness.replay import Corpus
from kintsugi.harness.sources import PHASE1_SOURCES
from kintsugi.packs.loader import load_pack

if TYPE_CHECKING:
    from collections.abc import Mapping

    from selectolax.lexbor import LexborHTMLParser

    from kintsugi.harness.expected_model import ExpectedFixture
    from kintsugi.packs.model import SitePack

__all__ = [
    "PACK_DIRS",
    "BaselineRun",
    "GoldenPage",
    "Page",
    "is_json",
    "load_baseline",
    "load_site",
]

# Quellen-Key -> (Pack-Verzeichnis, Entitaet). Das Pack-Verzeichnis ist die
# ``domain`` des Packs und weicht bei scrapethissite vom Host der Eintritts-URL ab
# (``scrapethissite.com`` gegen ``www.scrapethissite.com``).
PACK_DIRS: dict[str, tuple[str, str]] = {
    "books": ("books.toscrape.com", "book"),
    "quotes_js": ("quotes.toscrape.com", "quote"),
    "scrapethissite_ajax": ("scrapethissite.com", "oscar_film"),
}


def is_json(content_type: str | None) -> bool:
    """True fuer eine JSON-Antwort (der Koerper ist dann kein Dokument)."""
    if not content_type:
        return False
    kind = content_type.split(";", 1)[0].strip().lower()
    return kind.endswith("+json") or kind in ("application/json", "text/json")


@dataclass(frozen=True)
class Page:
    """Ein Fetch-Ausgang, wie ihn der Runner sieht. ``http_status=None`` heisst:
    es kam gar keine HTTP-Antwort (Timeout, Verbindungsfehler)."""

    url: str
    body: bytes
    content_type: str | None = "text/html"
    http_status: int | None = 200
    headers: Mapping[str, str] = field(default_factory=dict)
    label: str = ""

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def with_body(self, body: bytes, *, content_type: str | None = None) -> Page:
        """Dieselbe Seite mit anderem Koerper (und optional anderem Content-Type)."""
        return Page(
            url=self.url,
            body=body,
            content_type=self.content_type if content_type is None else content_type,
            http_status=self.http_status,
            headers=self.headers,
            label=self.label,
        )


@dataclass(frozen=True)
class GoldenPage:
    """Eine Basisseite mit ihrem Soll (``expected.json``)."""

    page: Page
    expected: ExpectedFixture


@dataclass(frozen=True)
class BaselineRun:
    """Der unmutierte Basislauf einer Quelle: Pack plus Basisseiten."""

    source_key: str
    pack: SitePack
    golden: tuple[GoldenPage, ...]
    parse_count: int
    trees: Mapping[str, LexborHTMLParser] = field(default_factory=dict, repr=False)

    @property
    def pages(self) -> tuple[Page, ...]:
        return tuple(item.page for item in self.golden)


def load_baseline(
    source_key: str,
    *,
    fixtures_root: Path = Path("fixtures"),
    packs_root: Path = Path("packs"),
) -> BaselineRun:
    """Laedt Pack und ``baseline``-Fixtures einer Phase-1-Quelle (ein Parse je Fixture)."""
    if source_key not in PHASE1_SOURCES:
        raise KeyError(f"unbekannter Quellen-Key: {source_key!r}")
    domain, entity = PACK_DIRS[source_key]
    pack = load_pack(domain, entity, root=packs_root)
    corpus = Corpus(fixtures_root, domain, entity)
    golden: list[GoldenPage] = []
    trees: dict[str, LexborHTMLParser] = {}
    for fixture in corpus.fixtures():
        if fixture.label != "baseline":
            continue
        name = fixture.directory.name
        trees[name] = corpus.tree(fixture)
        page = Page(
            url=fixture.url,
            body=corpus.body(fixture),
            content_type=fixture.content_type,
            label=name,
        )
        golden.append(GoldenPage(page=page, expected=fixture.expected))
    if not golden:
        raise ValueError(f"{source_key}: keine baseline-Fixtures unter {fixtures_root}")
    return BaselineRun(
        source_key=source_key,
        pack=pack,
        golden=tuple(golden),
        parse_count=corpus.parse_count,
        trees=trees,
    )


def load_site(source_key: str, *, fixtures_root: Path = Path("fixtures")) -> dict[str, Page]:
    """Was die Quelle offline unter welcher URL ausliefert (fuer die Discovery, M10).

    books traegt dafuer einen eigenen Corpus mit Index- **und** Detailseiten
    (``corpus/manifest.json``, derselbe Bestand wie der lokale Fixture-Server der
    Phase-0-DoD) — die Paginierung laeuft ueber die Index-Seiten. Bei quotes und
    scrapethissite sind die Listen-/Seed-URLs selbst die Datenseiten; dort ist die
    „Site" der Basislauf, nach URL geschluesselt.
    """
    if source_key not in PHASE1_SOURCES:
        raise KeyError(f"unbekannter Quellen-Key: {source_key!r}")
    domain, entity = PACK_DIRS[source_key]
    corpus = fixtures_root / domain / entity / "corpus"
    manifest_path = corpus / "manifest.json"
    if manifest_path.exists():
        origin = PHASE1_SOURCES[source_key].entry_url.rstrip("/")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        return {
            origin + path: Page(
                url=origin + path,
                body=gzip.decompress((corpus / entry["blob"]).read_bytes()),
                content_type=entry.get("content_type", "text/html"),
                http_status=entry.get("http_status", 200),
            )
            for path, entry in manifest.items()
        }
    base = load_baseline(source_key, fixtures_root=fixtures_root)
    return {page.url: page for page in base.pages}
