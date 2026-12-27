"""N01-N03: die Negativ-Assets und ihre Registry-Eintraege (I1.6.5).

Die Fehlalarmrate ist die Zahl, auf die es ankommt: nichts von dem, was hier liegt,
darf Heilung ausloesen. N01 und N02 werden an der **Signatur des Koerpers** erkannt
— beide kommen mit HTTP 200 —, N03 ist gar kein Bruch.
"""

from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path

import pytest
from kintsugi.classify.enums import HarnessOutcome, IncidentKind, PrecheckVerdict
from kintsugi.classify.precheck import PRECHECK_VERDICT_TO_INCIDENT
from kintsugi.fetch.block_detect import (
    block_signatures,
    detect_block,
    detect_soft_404,
    soft_404_signatures,
)
from kintsugi.harness.catalog import evaluate
from kintsugi.harness.fixture_model import FixtureMeta
from kintsugi.harness.fixtures_cli import verify_index
from kintsugi.harness.mutations import registry
from kintsugi.harness.mutations.negative import (
    NEGATIVE_IDS,
    ab_variant,
    negative_asset,
    negative_root,
    positional_selectors,
)
from kintsugi.harness.pages import PACK_DIRS, Page
from kintsugi.harness.simulate import observe
from selectolax.lexbor import LexborHTMLParser
from tests import generate_negative_assets
from tests.mutations.conftest import SEED, SOURCE_KEYS, baseline_for

FIXTURES = Path("fixtures")
MIN_BYTES = 2048
ASSETS = [(key, asset_id) for key in SOURCE_KEYS for asset_id in NEGATIVE_IDS]
ASSET_IDS = [f"{asset_id}-{key}" for key, asset_id in ASSETS]
WALLS = [(key, asset_id) for key, asset_id in ASSETS if asset_id in ("N01", "N02")]
WALL_IDS = [f"{asset_id}-{key}" for key, asset_id in WALLS]

_EXPECTED_VERDICT = {
    "N01": PrecheckVerdict.blocked,
    "N02": PrecheckVerdict.soft_404,
    "N03": PrecheckVerdict.ok,
}


def _asset(key: str, asset_id: str) -> tuple[str, FixtureMeta]:
    body, meta = negative_asset(baseline_for(key).pack, asset_id)
    return body.decode("utf-8"), meta


def _matches(entry, html: str, *, block: bool) -> bool:
    """Trifft diese eine Signatur aus der Signaturliste des Detektors den Koerper?"""
    if block:
        hit = detect_block(html, {}, [entry])
    else:
        hit = detect_soft_404(html, 200, "https://example.test/", [entry])
    # detect_block prueft zusaetzlich Strukturelles (Text-Floor); nur die Signatur zaehlt.
    return hit is not None and hit.id == entry.id


# --- AC1: neun Assets, jedes mit meta.json und http_status 200 ------------------------


def test_es_gibt_genau_neun_assets():
    found = sorted(
        path.relative_to(FIXTURES).as_posix()
        for path in FIXTURES.glob("*/negative/*")
        if path.is_dir()
    )
    expected = sorted(
        f"{domain}/negative/{asset_id}"
        for domain, _ in PACK_DIRS.values()
        for asset_id in NEGATIVE_IDS
    )
    assert found == expected
    assert len(found) == 9


@pytest.mark.parametrize(("key", "asset_id"), ASSETS, ids=ASSET_IDS)
def test_asset_traegt_meta_mit_status_200_und_erwartetem_verdikt(key, asset_id):
    root = negative_root(baseline_for(key).pack)
    raw = json.loads((root / asset_id / "meta.json").read_text(encoding="utf-8"))
    assert raw["http_status"] == 200
    html, meta = _asset(key, asset_id)
    assert meta.http_status == 200
    assert meta.synthetic is True
    assert meta.byte_size == len(html.encode("utf-8"))
    assert meta.expected_precheck_verdict == _EXPECTED_VERDICT[asset_id].value


def test_assets_haengen_im_checksummen_manifest():
    assert verify_index(FIXTURES) == []
    index = json.loads((FIXTURES / "index.json").read_text("utf-8"))
    for key, asset_id in ASSETS:
        root = negative_root(baseline_for(key).pack)
        assert (root / asset_id).relative_to(FIXTURES).as_posix() in index["golden"]


def test_unbekanntes_verdikt_im_meta_laedt_nicht():
    _, meta = _asset("books", "N01")
    data = meta.model_dump(mode="json")
    data["expected_precheck_verdict"] = "vielleicht"
    with pytest.raises(ValueError, match="Verdikt"):
        FixtureMeta.model_validate(data)


# --- AC2: jedes N01/N02-Asset trifft mindestens eine Signatur des Detektors ------------


@pytest.mark.parametrize(("key", "asset_id"), WALLS, ids=WALL_IDS)
def test_asset_trifft_eine_signatur_aus_der_liste_des_detektors(key, asset_id):
    """Die Marker kommen aus dem Code (``signatures.yaml``), nicht als Literale aus dem Test."""
    html, _ = _asset(key, asset_id)
    markers = block_signatures() if asset_id == "N01" else soft_404_signatures()
    assert markers, "die Signaturliste des Detektors ist leer"
    hits = [entry.id for entry in markers if _matches(entry, html, block=asset_id == "N01")]
    assert hits, f"{asset_id}/{key} trifft keine einzige Signatur des Detektors"


def test_die_drei_quellen_decken_verschiedene_signaturen_ab():
    """Je Quelle eine andere Erscheinungsform — sonst pruefte der Bestand dreimal dasselbe."""
    for asset_id, detect in (
        ("N01", lambda html: detect_block(html, {})),
        ("N02", lambda html: detect_soft_404(html, 200, "https://example.test/")),
    ):
        ids = {detect(_asset(key, asset_id)[0]).id for key in SOURCE_KEYS}
        assert len(ids) == 3


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n02_ist_keine_blockade_und_n01_kein_soft_404_verdikt(key):
    # Die Reihenfolge der Vorpruefung: blocked vor soft_404. Ein N02, das auch als
    # Blockade erkannt wuerde, bekaeme das falsche Verdikt.
    assert detect_block(_asset(key, "N02")[0], {}) is None
    assert detect_block(_asset(key, "N01")[0], {}) is not None


# --- AC3: vollstaendige Seiten --------------------------------------------------------


@pytest.mark.parametrize(("key", "asset_id"), WALLS, ids=WALL_IDS)
def test_wand_ist_eine_vollstaendige_seite(key, asset_id):
    html, _ = _asset(key, asset_id)
    assert len(html.encode("utf-8")) >= MIN_BYTES
    tree = LexborHTMLParser(html)
    assert tree.css_first("head > title") is not None
    assert tree.css_first("nav") is not None
    assert tree.css_first("footer") is not None
    assert tree.css("script"), "kein Inline-Skript — zu duenn fuer den Phase-4-Test"


@pytest.mark.parametrize(("key", "asset_id"), WALLS, ids=WALL_IDS)
def test_wand_traegt_keinen_inhalt_der_quelle(key, asset_id):
    base = baseline_for(key)
    html, meta = _asset(key, asset_id)
    page = Page(url=meta.url, body=html.encode("utf-8"), content_type=meta.content_type)
    observation = observe(base.pack, [page])
    assert observation.records == ()


# --- AC4/AC5: N03 ist dieselbe Seite in anderer Reihenfolge ---------------------------


def _records(pack, pages) -> list[dict[str, object]]:
    return list(observe(pack, pages).records)


def _key(record: dict[str, object]) -> str:
    return json.dumps(record, sort_keys=True, default=str)


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n03_asset_ist_die_variante_von_baseline_01(key):
    base = baseline_for(key)
    first = next(page for page in base.pages if page.label == "baseline-01")
    body, meta = negative_asset(base.pack, "N03")
    assert body == ab_variant(base.pack, first).body
    assert body != first.body  # wirklich permutiert, nicht bloss kopiert
    assert meta.content_type == first.content_type


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n03_datensaetze_sind_feld_fuer_feld_gleich_und_kein_incident(key):
    base = baseline_for(key)
    variants = [ab_variant(base.pack, page) for page in base.pages]
    before = sorted(_records(base.pack, base.pages), key=_key)
    after = sorted(_records(base.pack, variants), key=_key)
    assert after == before  # reihenfolge-unabhaengig, Feld fuer Feld
    assert len(after) > 0

    case = evaluate(registry.get("N03"), base, seed=SEED)
    assert case.outcome is HarnessOutcome.no_action
    assert case.signals == ()  # 0 Incidents
    assert case.incident_kinds == ()
    assert case.status == "ok"


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n03_permutiert_keine_positionsabhaengig_adressierte_gruppe(key):
    base = baseline_for(key)
    selectors = positional_selectors(base.pack)
    if key == "books":  # der Natural Key haengt an tr:nth-child(1) td
        assert any("nth-child" in selector for selector in selectors)
    for page in base.pages:
        before = LexborHTMLParser(page.text)
        after = LexborHTMLParser(ab_variant(base.pack, page).text)
        for selector in selectors:
            assert [node.html for node in after.css(selector)] == [
                node.html for node in before.css(selector)
            ], f"{selector} trifft nach N03 einen anderen Knoten"


def test_n03_books_tauscht_wirklich_geschwister():
    base = baseline_for("books")
    page = base.pages[0]
    order = lambda html: [  # noqa: E731
        node.tag for node in LexborHTMLParser(html).css("div.product_main > *")
    ]
    assert order(ab_variant(base.pack, page).text) == list(reversed(order(page.text)))
    table = lambda html: LexborHTMLParser(html).css_first("table.table-striped").html  # noqa: E731
    assert table(ab_variant(base.pack, page).text) == table(page.text)


# --- AC6: Registry --------------------------------------------------------------------


@pytest.mark.parametrize("mid", NEGATIVE_IDS)
def test_registry_no_action_in_beiden_spalten(mid):
    entry = registry.get(mid)
    assert entry.expect_without_healer is HarnessOutcome.no_action
    assert entry.expect_with_healer is HarnessOutcome.no_action
    assert entry.applies_to == frozenset(SOURCE_KEYS)


@pytest.mark.parametrize(("key", "asset_id"), ASSETS, ids=ASSET_IDS)
def test_fall_liefert_no_action_und_das_erwartete_verdikt(key, asset_id):
    case = evaluate(registry.get(asset_id), baseline_for(key), seed=SEED)
    verdict = _EXPECTED_VERDICT[asset_id]
    assert case.applicable is True
    assert case.reference_clean is True
    assert case.outcome is HarnessOutcome.no_action
    assert case.assessment.observation.precheck.verdict is verdict
    assert case.heal_attempts == 0
    assert set(case.incident_kinds) == set(registry.get(asset_id).expected_signals)
    if verdict is not PrecheckVerdict.ok:
        assert case.incident_kinds == (PRECHECK_VERDICT_TO_INCIDENT[verdict],)
        assert case.assessment.observation.records == ()
        assert case.status == "degraded"  # nie failed
    assert case.detail["expected_precheck_verdict"] == verdict.value


def test_n02_incident_ist_unreachable():
    # docs/04: eine 200-Fehlerseite ist effektiv nicht erreichbarer Inhalt.
    assert registry.get("N02").expected_signals == (IncidentKind.unreachable,)
    assert registry.get("N01").expected_signals == (IncidentKind.blocked,)
    assert registry.get("N03").expected_signals == ()


def test_committete_assets_sind_das_ergebnis_des_generators(tmp_path):
    for domain, entity in PACK_DIRS.values():
        source = FIXTURES / domain / entity / "golden" / "baseline-01"
        shutil.copytree(source, tmp_path / domain / entity / "golden" / "baseline-01")
    built = generate_negative_assets.build(tmp_path)
    assert len(built) == 9
    for directory in built:
        committed = FIXTURES / directory.relative_to(tmp_path)
        for name in ("page.html.gz", "meta.json"):
            assert (directory / name).read_bytes() == (committed / name).read_bytes(), name
        assert gzip.decompress((directory / "page.html.gz").read_bytes())
