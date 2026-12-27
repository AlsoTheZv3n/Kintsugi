"""M12: die handgeschriebenen Redesign-Templates und ihr Registry-Eintrag (I1.6.3b).

Ein Redesign wird an der **Wertgleichheit** gemessen, nicht am Ueberleben eines
Selektors: jede Seite traegt die Werte ihrer Golden-Fixture unter voellig anderem
Markup. Diese Tests halten fest, dass die Templates wirklich anders sind (keine
gemeinsame Klasse, kein gemeinsamer Attributname, kein Selektor des Packs trifft) und
wirklich vollstaendig (head, Navigation, Fusszeile) — ein Stummel machte den
Phase-4-Test der LLM-Stufe hohl.
"""

from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path

import pytest
from kintsugi.classify.enums import HarnessOutcome
from kintsugi.harness.catalog import evaluate
from kintsugi.harness.expected_model import ExpectedFixture
from kintsugi.harness.fixture_model import FixtureMeta
from kintsugi.harness.fixtures_cli import verify_index
from kintsugi.harness.mutations import registry
from kintsugi.harness.mutations.carriers import locators, resolve
from kintsugi.harness.mutations.redesign import redesign_root, templates
from kintsugi.harness.pages import PACK_DIRS, Page
from kintsugi.harness.simulate import observe
from kintsugi.packs.model import CssSource
from selectolax.lexbor import LexborHTMLParser
from tests import generate_redesign_templates
from tests.mutations.conftest import SEED, SOURCE_KEYS, baseline_for

FIXTURES = Path("fixtures")
MIN_BYTES = 2048


def _template_dirs() -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    for key in SOURCE_KEYS:
        root = redesign_root(baseline_for(key).pack)
        out.extend((key, path) for path in sorted(root.iterdir()) if path.is_dir())
    return out


TEMPLATES = _template_dirs()
TEMPLATE_IDS = [f"{key}-{path.name}" for key, path in TEMPLATES]


def _html(path: Path) -> str:
    return gzip.decompress((path / "page.html.gz").read_bytes()).decode("utf-8")


def _golden_html(key: str, label: str) -> str:
    domain, entity = PACK_DIRS[key]
    golden = FIXTURES / domain / entity / "golden" / label / "page.html.gz"
    return gzip.decompress(golden.read_bytes()).decode("utf-8")


def _markup_names(html: str) -> tuple[set[str], set[str]]:
    """(Klassennamen, Attributnamen) eines HTML-Dokuments."""
    classes: set[str] = set()
    attributes: set[str] = set()
    for node in LexborHTMLParser(html).css("*"):
        for name, value in node.attributes.items():
            attributes.add(name)
            if name == "class" and value:
                classes.update(value.split())
    return classes, attributes


def _json_keys(value: object, out: set[str]) -> set[str]:
    if isinstance(value, dict):
        for key, child in value.items():
            out.add(str(key))
            _json_keys(child, out)
    elif isinstance(value, list):
        for child in value:
            _json_keys(child, out)
    return out


# --- AC1: genau drei Verzeichnisse, je mit Template und expected.json ---------------


def test_genau_drei_redesign_verzeichnisse_je_quelle_eines():
    found = sorted(path.relative_to(FIXTURES).as_posix() for path in FIXTURES.glob("*/*/redesign"))
    expected = sorted(f"{domain}/{entity}/redesign" for domain, entity in PACK_DIRS.values())
    assert found == expected
    assert len(found) == 3
    assert {key for key, _ in TEMPLATES} == set(SOURCE_KEYS)  # jede Quelle hat >= 1 Template


@pytest.mark.parametrize(("key", "path"), TEMPLATES, ids=TEMPLATE_IDS)
def test_template_traegt_seite_soll_und_meta(key, path):
    assert (path / "page.html.gz").is_file()
    expected = ExpectedFixture.model_validate_json((path / "expected.json").read_text("utf-8"))
    assert expected.expected_row_count >= 1
    meta = FixtureMeta.model_validate_json((path / "meta.json").read_text("utf-8"))
    assert meta.synthetic is True
    assert meta.http_status == 200
    assert meta.byte_size == len(_html(path).encode("utf-8"))
    # Dasselbe Soll wie die Golden-Fixture, deren Werte das Template traegt.
    domain, entity = PACK_DIRS[key]
    golden = FIXTURES / domain / entity / "golden" / path.name / "expected.json"
    assert (path / "expected.json").read_bytes() == golden.read_bytes()


def test_templates_haengen_im_checksummen_manifest():
    assert verify_index(FIXTURES) == []
    index = json.loads((FIXTURES / "index.json").read_text("utf-8"))
    for _, path in TEMPLATES:
        assert path.relative_to(FIXTURES).as_posix() in index["golden"]


# --- AC2: kein Lokator trifft, jeder Sollwert steht als Text da ----------------------


@pytest.mark.parametrize(("key", "path"), TEMPLATES, ids=TEMPLATE_IDS)
def test_kein_feld_selektor_des_packs_trifft_einen_knoten(key, path):
    pack = baseline_for(key).pack
    html = _html(path)
    tree = LexborHTMLParser(html)
    for source in pack.extract.sources:
        if not isinstance(source, CssSource):
            continue
        if source.row_selector is not None:
            assert tree.css(source.row_selector) == []
        for name, spec in source.fields.items():
            assert tree.css(spec.selector) == [], f"{name}: {spec.selector} trifft noch"
    # Die Lokatoren der ersten Quelle (Selektor oder jsonpath) liefern nichts mehr.
    page = Page(url="https://example.test/", body=html.encode("utf-8"), label=path.name)
    for name in locators(pack):
        assert resolve(pack, page, name) == []
    observation = observe(pack, [page])
    assert observation.records == ()
    assert observation.block_hit is None  # eine echte Seite, keine Blockade


@pytest.mark.parametrize(("key", "path"), TEMPLATES, ids=TEMPLATE_IDS)
def test_jeder_sollwert_steht_als_text_im_template(key, path):
    pack = baseline_for(key).pack
    html = _html(path)
    expected = ExpectedFixture.model_validate_json((path / "expected.json").read_text("utf-8"))
    checked = 0
    for row in expected.expected_rows():
        for name, field in row.items():
            if field.value is None:
                continue
            if pack.schema_.fields[name].derived_from is not None and name in (
                pack.schema_.natural_key
            ):
                continue  # ein abgeleiteter Hash-Schluessel steht auf keiner Seite
            text = json.dumps(field.value) if isinstance(field.value, bool) else str(field.value)
            assert text in html, f"{name}={field.value!r} fehlt im Template"
            checked += 1
    assert checked >= 3


# --- AC3: vollstaendige Seiten ------------------------------------------------------


@pytest.mark.parametrize(("key", "path"), TEMPLATES, ids=TEMPLATE_IDS)
def test_template_ist_eine_vollstaendige_seite(key, path):
    html = _html(path)
    assert len(html.encode("utf-8")) >= MIN_BYTES
    tree = LexborHTMLParser(html)
    assert tree.css_first("head > title") is not None
    assert tree.css_first("nav") is not None
    assert tree.css_first("footer") is not None
    assert len(tree.css("nav a")) >= 3  # eine echte Navigation, kein leeres Element


# --- AC4: Registry ------------------------------------------------------------------


def test_registry_m12_erwartungen_und_einziger_known_gap():
    entry = registry.get("M12")
    assert entry.expect_without_healer is HarnessOutcome.escalated
    assert entry.expect_with_healer is HarnessOutcome.auto_healed
    assert entry.known_gap
    assert "Phase 4" in entry.known_gap
    flagged = [m.id for m in registry.all() if m.known_gap is not None]
    assert flagged == ["M12"]


# --- AC5: kein Klassen- und kein Attributname des Originals taucht wieder auf --------


@pytest.mark.parametrize(("key", "path"), TEMPLATES, ids=TEMPLATE_IDS)
def test_keine_klasse_und_kein_attributname_des_originals(key, path):
    golden = _golden_html(key, path.name)
    template_classes, template_attributes = _markup_names(_html(path))
    try:  # scrapethissite: das Original ist JSON — seine „Attributnamen" sind die Schluessel
        golden_classes: set[str] = set()
        golden_attributes = _json_keys(json.loads(golden), set())
    except json.JSONDecodeError:
        golden_classes, golden_attributes = _markup_names(golden)
    assert golden_attributes, "das Original traegt keine Namen — der Vergleich waere hohl"
    assert template_classes & golden_classes == set()
    assert template_attributes & golden_attributes == set()
    assert template_classes == set()  # die Templates kommen ganz ohne class aus


# --- der Fall selbst ----------------------------------------------------------------


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_m12_fall_eskaliert_ohne_heiler(key):
    case = evaluate(registry.get("M12"), baseline_for(key), seed=SEED)
    assert case.applicable is True
    assert case.reference_clean is True
    assert case.outcome is HarnessOutcome.escalated
    assert set(case.incident_kinds) <= set(registry.get("M12").expected_signals)
    # Nur die Seiten mit Template liegen im Fall.
    assert len(case.assessment.observation.outcomes) == len(templates(baseline_for(key).pack))


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_seiten_ohne_template_liegen_nicht_im_fall(key):
    base = baseline_for(key)
    scoped = [registry.get("M12").fn(base.pack, page, SEED).in_scope for page in base.pages]
    assert scoped.count(True) == len(templates(base.pack))
    assert scoped.count(False) == len(base.pages) - len(templates(base.pack))


def test_committete_templates_sind_das_ergebnis_des_generators(tmp_path):
    """Der Generator traegt die Markup-Quelltexte; was unter fixtures/ liegt, ist sein Ergebnis.

    Er laeuft hier gegen eine Kopie in ``tmp_path`` — der committete Baum wird von
    keinem Test angefasst.
    """
    for domain, entity in PACK_DIRS.values():
        source = FIXTURES / domain / entity / "golden" / "baseline-01"
        shutil.copytree(source, tmp_path / domain / entity / "golden" / "baseline-01")
    built = generate_redesign_templates.build(tmp_path)
    assert len(built) == 3
    for directory in built:
        committed = FIXTURES / directory.relative_to(tmp_path)
        for name in ("page.html.gz", "expected.json", "meta.json"):
            assert (directory / name).read_bytes() == (committed / name).read_bytes(), name
