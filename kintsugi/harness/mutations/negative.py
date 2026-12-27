"""N01-N03 - die Negativfaelle am Dokument: nichts davon darf Heilung ausloesen (I1.6.5).

docs/07-test-targets.md §Mutationskatalog, Tabelle Negativfaelle, und
docs/04-self-healing.md §„Vorpruefung: darf ueberhaupt geheilt werden". Ein Heiler,
der aus einer Cookie-Banner-Seite Selektoren lernt, zerstoert einen funktionierenden
Extraktor — die Fehlalarmrate ist die Zahl, auf die es ankommt.

- **N01** Consent-Wall/CAPTCHA, ausgeliefert mit **HTTP 200** und ohne Inhalt.
  Verdikt ``blocked``.
- **N02** Soft-404, ebenfalls **HTTP 200**. Verdikt ``soft_404`` — der Incident ist
  ``unreachable`` (docs/04: eine 200-Fehlerseite ist nicht erreichbarer Inhalt).
- **N03** A/B-Variante: derselbe Inhalt, Geschwisterreihenfolge permutiert. Der
  Extraktor arbeitet weiter, **kein** Incident darf sich oeffnen.

N01 und N02 sind handgeschriebene, vollstaendige Seiten unter
``fixtures/<domain>/negative/`` (Quelltexte: ``tests/generate_negative_assets.py``);
ihr ``meta.json`` haelt neben ``http_status: 200`` das erwartete Verdikt fest, weil
diese Zustaende an der Signatur des Koerpers erkannt werden und **nicht** am
Statuscode. Die Mutation ersetzt jede Seite des Laufs durch das Asset: die ganze
Quelle zeigt die Wand.

N03 wird aus der jeweiligen Seite berechnet (``ab_variant``), das committete Asset
ist die Variante von ``baseline-01``. Permutiert werden **nur Geschwistergruppen,
die kein Selektor des Packs positionsabhaengig adressiert**: bei books ist der
Natural Key ``table.table-striped tr:nth-child(1) td`` — die Zeilen dieser Tabelle
zu tauschen, ergaebe ``natural_key_missing``, das bedingungslos eskaliert, und der
Fall kehrte sich um.
"""

from __future__ import annotations

import gzip
import re
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.harness.fixture_model import FixtureMeta
from kintsugi.harness.mutations import ALL_SOURCES, MutationKind, MutationResult, mutation
from kintsugi.harness.mutations.carriers import DomDoc, JsonDoc, locators, open_doc
from kintsugi.packs.model import CssSource

if TYPE_CHECKING:
    from selectolax.lexbor import LexborNode

    from kintsugi.harness.pages import Page
    from kintsugi.packs.model import SitePack

__all__ = [
    "NEGATIVE_IDS",
    "ab_variant",
    "negative_asset",
    "negative_root",
    "positional_selectors",
]

NEGATIVE_IDS: tuple[str, ...] = ("N01", "N02", "N03")

_DOC = MutationKind.DocumentMutation
_NONE = HarnessOutcome.no_action
_POSITIONAL_RE = re.compile(r":(?:nth-child|nth-of-type|nth-last-child|first-child|last-child)")
_INDEX_RE = re.compile(r"\[\s*-?\d")  # jsonpath mit festem Index: $.rows[0]


def negative_root(pack: SitePack, fixtures_root: Path = Path("fixtures")) -> Path:
    return fixtures_root / pack.domain / "negative"


@cache
def _asset(root: Path, asset_id: str) -> tuple[bytes, FixtureMeta]:
    directory = root / asset_id
    meta = FixtureMeta.model_validate_json((directory / "meta.json").read_text(encoding="utf-8"))
    return gzip.decompress((directory / "page.html.gz").read_bytes()), meta


def negative_asset(
    pack: SitePack, asset_id: str, fixtures_root: Path = Path("fixtures")
) -> tuple[bytes, FixtureMeta]:
    """Rohkoerper und ``meta.json`` eines Negativ-Assets der Quelle."""
    return _asset(negative_root(pack, fixtures_root), asset_id)


def positional_selectors(pack: SitePack) -> list[str]:
    """Jeder Selektor des Packs, der ``nth-child``/``nth-of-type`` o. Ae. enthaelt."""
    out: list[str] = []
    for source in pack.extract.sources:
        if not isinstance(source, CssSource):
            continue
        candidates = [spec.selector for spec in source.fields.values()]
        if source.row_selector is not None:
            candidates.append(source.row_selector)
        out.extend(selector for selector in candidates if _POSITIONAL_RE.search(selector))
    return out


def _wall(pack: SitePack, page: Page, asset_id: str, kind: IncidentKind) -> MutationResult:
    body, meta = negative_asset(pack, asset_id)
    walled = page.with_body(body, content_type=meta.content_type or "text/html")
    return MutationResult(
        page=walled,
        pack=pack,
        baseline=page,
        target=None,
        affected_fields=(),
        expected_signals=(kind,),
        detail={
            "asset": f"{pack.domain}/negative/{asset_id}",
            "expected_precheck_verdict": meta.expected_precheck_verdict or "",
        },
    )


@mutation(
    id="N01",
    kind=_DOC,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.blocked,),
)
def n01_consent_wall(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """N01: Consent-Wall mit Status 200 statt Inhalt."""
    del seed
    return _wall(pack, page, "N01", IncidentKind.blocked)


@mutation(
    id="N02",
    kind=_DOC,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.unreachable,),
)
def n02_soft_404(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """N02: Soft-404 mit Status 200."""
    del seed
    return _wall(pack, page, "N02", IncidentKind.unreachable)


# --- N03: dieselbe Seite, andere Reihenfolge ------------------------------------------


def _element_children(node: LexborNode) -> list[LexborNode]:
    return [child for child in node.iter(include_text=False) if child.is_element_node]


def _reverse_children(parent: LexborNode) -> None:
    """Kehrt die Reihenfolge der Kindelemente um (Textknoten bleiben stehen)."""
    children = _element_children(parent)
    for child in reversed(children):
        parent.insert_child(child)  # haengt eine Kopie hinten an
    for child in children:
        child.decompose()


def _permute_dom(pack: SitePack, doc: DomDoc) -> None:
    # Gruppen, in die ein Selektor positionsabhaengig greift, bleiben unberuehrt:
    # jeder Vorfahr eines so getroffenen Knotens.
    protected: set[int] = set()
    for selector in positional_selectors(pack):
        for node in doc.nodes(selector):
            ancestor = node.parent
            while ancestor is not None:
                protected.add(ancestor.mem_id)
                ancestor = ancestor.parent
    # Die Elternknoten der (nicht positionsabhaengigen) Feldknoten, jeder einmal.
    parents: dict[int, LexborNode] = {}
    for target in locators(pack).values():
        if _POSITIONAL_RE.search(target.locator):
            continue
        for node in doc.nodes(target.locator):
            parent = node.parent
            if parent is None or parent.mem_id in protected:
                continue
            parents.setdefault(parent.mem_id, parent)
    for parent in parents.values():
        if len(_element_children(parent)) >= 2:
            _reverse_children(parent)


def _reversed_keys(value: object) -> object:
    """Dasselbe Objekt mit umgekehrter Schluesselreihenfolge (Listen bleiben, wie sie sind)."""
    if isinstance(value, dict):
        return {key: _reversed_keys(child) for key, child in reversed(list(value.items()))}
    return value


def _permute_json(pack: SitePack, doc: JsonDoc) -> None:
    rows = doc.rows
    for row in rows:
        items = _reversed_keys(row)
        assert isinstance(items, dict)
        row.clear()
        row.update(items)
    # Die Zeilen selbst tauschen — ausser ein Lokator greift mit festem Index hinein.
    indexed = any(_INDEX_RE.search(target.locator) for target in locators(pack).values())
    payload = doc.payload
    if not indexed and isinstance(payload, list) and all(row in payload for row in rows):
        payload.reverse()


def ab_variant(pack: SitePack, page: Page) -> Page:
    """Die A/B-Variante der Seite: Inhalt identisch, Geschwisterreihenfolge permutiert."""
    doc = open_doc(pack, page)
    if isinstance(doc, DomDoc):
        _permute_dom(pack, doc)
    else:
        _permute_json(pack, doc)
    return doc.render()


@mutation(
    id="N03",
    kind=_DOC,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(),
)
def n03_ab_reorder(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """N03: A/B-Test, Inhalt identisch, Reihenfolge anders (kein echter Bruch)."""
    del seed
    return MutationResult(
        page=ab_variant(pack, page),
        pack=pack,
        baseline=page,
        target=None,
        affected_fields=(),
        expected_signals=(),
        detail={"asset": f"{pack.domain}/negative/N03", "expected_precheck_verdict": "ok"},
    )
