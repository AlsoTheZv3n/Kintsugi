"""M01-M09 am geparsten Dokument, je Quelle, ohne einen uebersprungenen Fall (I1.6.2).

Neun Mutationen mal drei Quellen sind 27 Faelle. Zwei der drei Quellen tragen ihre
Daten nicht im Markup (F4/F5), der Lokator ist dort ein jsonpath statt eines
Selektors — die Aussage je Fall bleibt dieselbe: **der unveraenderte Lokator des
Packs liefert den Wert nicht mehr, obwohl der Wert noch im Dokument steht.**

Wo die Aussage „Lokator trifft nichts mehr" der Mutation nach nicht gelten kann,
steht die praezisere daneben: M04 (Geschwistertausch) laesst den Lokator den Wert
des Nachbarn liefern, M08 (Formatwechsel) den umformatierten Wert.
"""

from __future__ import annotations

import re

import pytest
from kintsugi.classify.enums import IncidentKind
from kintsugi.extract.entity import extract_entities
from kintsugi.harness.mutations import MutationKind, MutationResult, registry
from kintsugi.harness.mutations import carriers as carriers_mod
from kintsugi.harness.mutations import document as document_mod
from kintsugi.harness.mutations.carriers import DomDoc, carrier_of, locators, open_doc, resolve
from kintsugi.harness.mutations.document import M08_DATE, M08_DECIMAL, M08_TEXT, m08_variant
from kintsugi.harness.replay import _FixtureFetcher
from selectolax.lexbor import LexborHTMLParser
from tests.mutations.conftest import SEED, SOURCE_KEYS, baseline_for

IDS = [f"M{i:02d}" for i in range(1, 10)]
CASES = [(mid, key) for mid in IDS for key in SOURCE_KEYS]
CASE_IDS = [f"{mid}-{key}" for mid, key in CASES]

# Der Lokator trifft danach gar nichts mehr (bzw. nur noch Leeres).
_LOCATOR_EMPTY = {"M01", "M02", "M03", "M05", "M06", "M07", "M09"}
_HASH_RE = re.compile(r"^css-[0-9a-f]{6}$")


def _apply(mid: str, key: str, page_index: int = 0) -> MutationResult:
    base = baseline_for(key)
    result = registry.get(mid).fn(base.pack, base.pages[page_index], SEED)
    assert isinstance(result, MutationResult)
    return result


def _entities(pack, page):
    tree = LexborHTMLParser(page.text)
    fetcher = _FixtureFetcher(page.body, page.content_type)
    found = extract_entities(pack, tree, fetcher=fetcher, page_url=page.url)
    return [values for values, _ in found]


def test_es_sind_genau_siebenundzwanzig_faelle():
    assert len(CASES) == 27
    assert {mid for mid, _ in CASES} == set(IDS)
    for mid in IDS:
        entry = registry.get(mid)
        assert entry.kind is MutationKind.DocumentMutation
        assert entry.applies_to == frozenset(SOURCE_KEYS)


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_jeder_fall_ist_anwendbar_und_benennt_feld_und_signal(mid, key):
    result = _apply(mid, key)
    assert result.applicable is True  # kein Skip-/Nicht-anwendbar-Marker
    assert result.target is not None
    assert result.affected_fields, "kein betroffenes Feld gemeldet"
    assert result.target.field in result.affected_fields
    assert result.expected_signals, "keine erwartete Signalart gemeldet"
    assert set(result.expected_signals) <= set(registry.get(mid).expected_signals)
    assert all(isinstance(kind, IncidentKind) for kind in result.expected_signals)
    assert result.page.body != result.baseline.body, "die Mutation hat nichts veraendert"


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_lokator_des_packs_liefert_den_wert_nicht_mehr(mid, key):
    result = _apply(mid, key)
    field = result.target.field
    before = resolve(result.pack, result.baseline, field)
    after = resolve(result.pack, result.page, field)
    assert before, "die Vorbedingung liefert den Wert nicht — der Fall waere hohl"
    assert after != before
    if mid == "M05" and carrier_of(result.pack) == "json":
        # JSON kennt keine Tags: der Knoten wechselt den Typ, der Lokator trifft
        # statt des Skalars eine Liste — kein einziger Originalwert mehr.
        assert after == [[value] for value in before]
    elif mid in _LOCATOR_EMPTY:
        assert after == []  # der Lokator trifft 0 Knoten (M09: nur noch Leeres)


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_der_wert_steht_weiterhin_im_dokument(mid, key):
    result = _apply(mid, key)
    field = result.target.field
    text = result.page.text
    for value in resolve(result.pack, result.baseline, field):
        raw = str(value)
        if mid == "M06":  # aufgespalten: beide Teile stehen einzeln da
            head, tail = document_mod._split_text(raw) if isinstance(value, str) else (raw, "")
            assert head in text
            assert tail in text
        elif mid == "M08":  # umformatiert: der neue Wert steht da, der alte am Lokator nicht
            assert value not in resolve(result.pack, result.page, field)
        elif mid == "M09" and isinstance(open_doc(result.pack, result.baseline), DomDoc):
            number = document_mod._NUMBER_RE.search(raw)
            assert (number.group() if number else raw) in text
        else:
            assert raw in text


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_vorbedingung_laesst_die_extraktion_unveraendert(mid, key):
    """``(pack, baseline)`` nach der Vorbedingung extrahiert dasselbe wie das Original.

    Eine Vorbedingung darf ein Feld **hinzufuegen** (M08-Datum), aber keinen Wert
    eines ausgelieferten Felds anfassen.
    """
    base = baseline_for(key)
    result = _apply(mid, key)
    original = _entities(base.pack, base.pages[0])
    prepared = _entities(result.pack, result.baseline)
    assert len(prepared) == len(original)
    for before, after in zip(original, prepared, strict=True):
        assert {name: after.get(name) for name in before} == before


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_mutation_bricht_die_extraktion_des_zielfelds(mid, key):
    """Nach dem Bruch weicht das Zielfeld in der Extraktion vom Original ab."""
    base = baseline_for(key)
    result = _apply(mid, key)
    field = result.target.field
    original = [row.get(field) for row in _entities(base.pack, base.pages[0])]
    broken = [row.get(field) for row in _entities(result.pack, result.page)]
    assert broken != original


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_mutation_ist_deterministisch_und_auf_jeder_basisseite_anwendbar(mid, key):
    base = baseline_for(key)
    entry = registry.get(mid)
    packs = set()
    for page in base.pages:
        first = entry.fn(base.pack, page, SEED)
        second = entry.fn(base.pack, page, SEED)
        assert first.page.body == second.page.body
        assert first.applicable
        packs.add(first.pack.model_dump_json())
    assert len(packs) == 1  # das Fall-Pack haengt nie von der einzelnen Seite ab


# --- M02: Hash-Klasse erst eingebaut, dann rotiert ---------------------------------


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_m02_baut_hash_klasse_ein_und_rotiert_sie(key):
    result = _apply("M02", key)
    before, after = result.detail["hash_before"], result.detail["hash_after"]
    assert _HASH_RE.match(before)
    assert _HASH_RE.match(after)
    assert before != after
    assert before in result.baseline.text  # vor der Mutation eingebaut
    assert before not in result.page.text  # danach rotiert
    assert after in result.page.text
    assert before in result.target.locator  # das Fall-Pack adressiert die Hash-Klasse


# --- M09: Attribut materialisiert, Text geleert -----------------------------------


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_m09_attribut_vorhanden_und_text_leer(key):
    result = _apply("M09", key)
    doc = open_doc(result.pack, result.page)
    attr = result.detail["attribute"]
    target = result.target
    if isinstance(doc, DomDoc):
        nodes = doc.nodes(target.locator)
        assert nodes
        for node in nodes:
            assert node.attributes.get(attr)
            assert node.text(strip=True) == ""
    else:
        matches = list(doc.matches(target))
        assert matches
        for parent, name in matches:
            assert parent[name] is None
            assert parent[f"data-{name}"] is not None


# --- M06/M08: currency ist mitbetroffen, ohne currency-Lokator (F3) ----------------


@pytest.mark.parametrize("mid", ["M06", "M08"])
def test_m06_m08_treffen_currency_ohne_currency_lokator(mid, monkeypatch):
    base = baseline_for("books")
    assert "currency" in base.pack.schema_.fields
    assert "currency" not in locators(base.pack)  # F3: keine eigene Extraktionsquelle

    looked_up: list[str] = []

    class Spy(dict):
        def __getitem__(self, name):
            looked_up.append(name)
            return super().__getitem__(name)

    real = carriers_mod.locators
    for module in (carriers_mod, document_mod):
        monkeypatch.setattr(module, "locators", lambda pack: Spy(real(pack)))

    result = registry.get(mid).fn(base.pack, base.pages[0], SEED)
    assert "currency" in result.affected_fields
    assert result.target.field == "price"
    assert "currency" not in looked_up  # kein Nachschlagen eines currency-Selektors


def test_m08_variante_je_quelle_ist_festgehalten():
    assert registry.get("M08").variants == (M08_DECIMAL, M08_DATE)
    variants = {key: m08_variant(baseline_for(key).pack) for key in SOURCE_KEYS}
    assert variants["books"] == M08_DECIMAL
    assert variants["quotes_js"] == M08_TEXT  # kein Zahlenfeld: Textlayout statt Skip
    for key in SOURCE_KEYS:
        assert _apply("M08", key).detail["variant"] == variants[key]


# --- Traeger und Zielwahl ----------------------------------------------------------


def test_traeger_je_quelle():
    carriers = {key: carrier_of(baseline_for(key).pack) for key in SOURCE_KEYS}
    assert carriers == {"books": "dom", "quotes_js": "json", "scrapethissite_ajax": "json"}


@pytest.mark.parametrize("key", ["quotes_js", "scrapethissite_ajax"])
def test_json_traeger_schreibt_unveraendert_byte_identisch_zurueck(key):
    base = baseline_for(key)
    for page in base.pages:
        assert open_doc(base.pack, page).render().body == page.body


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_zielfeld_meidet_den_natural_key_ausser_m04_im_dom(mid, key):
    base = baseline_for(key)
    result = _apply(mid, key)
    protected = carriers_mod.key_fields(base.pack)
    if mid == "M04" and carrier_of(base.pack) == "dom":
        return  # positionsabhaengig adressiert ist bei books nur der Schluessel
    assert result.target.field not in protected


def test_selektor_zerlegung_spaltet_keine_klammern():
    compounds = document_mod._compounds("table.t tr:nth-child(2n + 1) > td[data-x='a b']")
    assert [c for _, c, _ in compounds] == [
        "table.t",
        "tr:nth-child(2n + 1)",
        "td[data-x='a b']",
    ]
    assert [comb for comb, _, _ in compounds] == [" ", " ", ">"]
    prefix = document_mod._positional_prefix("table.t tr:nth-child(1) td")
    assert prefix == "table.t tr:nth-child(1)"
    assert document_mod._subject_class("div.a > p.price_color") == "price_color"
    assert document_mod._subject_tag("div.a > p.price_color") == "p"
