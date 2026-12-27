"""Die Ableitungsregeln der Baseline und ihre Herkunftsangaben (I1.7.2).

Kein Netz, keine Datenbank. Die Stichproben stammen aus ``tests/quality/samples.py``:
synthetische books-Records fuer die Regeln, die Soll-Zeilen der Goldens fuer alles,
was ueber alle drei Packs gelten muss.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import platform
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import polars as pl
import pytest
from kintsugi.cli import app
from kintsugi.packs.loader import load_pack
from kintsugi.quality import baseline
from tests.quality.samples import (
    FIXTURES,
    PACKS,
    PROJECT_ROOT,
    SOURCES,
    books_payloads,
    golden_payloads,
    golden_sample,
    make_sample,
)
from typer.testing import CliRunner

runner = CliRunner()
NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
RECORD_KEYS = {"value", "rule", "observed", "sample_size"}
COMMITTED = sorted((PROJECT_ROOT / "baselines").glob("*/*/thresholds.json"))


def _books_pack():
    return load_pack("books.toscrape.com", "book", root=PACKS)


def _derive(sample, fixtures: Path = FIXTURES, now: datetime = NOW) -> dict:
    return baseline.derive(sample, fixtures_root=fixtures, now=now)


def _books_document(rows: int = 1000) -> dict:
    return _derive(make_sample(_books_pack(), books_payloads(rows)))


# --------------------------------------------------------------------------
# min_fill_rate
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("observed", "required", "expected"),
    [
        (1.0, True, 0.98),
        (0.55, True, 0.53),
        (0.51, True, 0.5),  # die Formel ergaebe 0.49: hier greift die Untergrenze
        (0.5, True, 0.5),
        (0.30, False, 0.28),
        (0.01, False, 0.0),  # die Formel ergaebe -0.01
        (0.0, False, 0.0),
    ],
)
def test_min_fill_rate_regel(observed: float, required: bool, expected: float):
    assert baseline.min_fill_rate_rule(observed, required=required) == expected


def test_pflichtfeld_bei_0_55_ergibt_0_53_die_untergrenze_greift_erst_unter_0_52():
    """Abweichung vom Wortlaut von #119, bewusst und hier festgehalten.

    Das Akzeptanzkriterium nennt „0.55 ergibt 0.5 (nicht 0.53)". Nach der Regel
    desselben Issues — ``round(observed - 0.02, 2)``, Untergrenze 0.5 — ist 0.53
    richtig: 0.53 liegt nicht unter der Untergrenze, sie hat nichts zu heben. Die
    Untergrenze wirkt erst, wo die Formel unter 0.5 faellt (beobachtet 0.51 -> 0.49
    -> 0.5). Eine Regel, die 0.55 auf 0.5 senkt, waere eine andere als die
    beschriebene.
    """
    assert baseline.min_fill_rate_rule(0.55, required=True) == 0.53
    assert baseline.min_fill_rate_rule(0.51, required=True) == 0.5


@pytest.mark.parametrize("required", [True, False])
def test_min_fill_rate_liegt_nie_ueber_der_beobachtung(required: bool):
    start = 50 if required else 0  # darunter ist ein Pflichtfeld ein Widerspruch
    for hundredths in range(start, 101):
        observed = hundredths / 100
        assert baseline.min_fill_rate_rule(observed, required=required) <= observed


def test_pflichtfeld_unter_der_haelfte_ist_ein_widerspruch_kein_schwellwert():
    """Beobachtet 0.4, Untergrenze 0.5: der Schwellwert loeste sofort aus."""
    payloads = books_payloads(100)
    for payload in payloads[40:]:
        del payload["title"]
    with pytest.raises(baseline.ContradictionError) as raised:
        _derive(make_sample(_books_pack(), payloads))
    assert [item.field for item in raised.value.contradictions] == ["title"]


# --------------------------------------------------------------------------
# sane_range
# --------------------------------------------------------------------------


def test_sane_range_weitet_den_kern_um_die_halbe_breite_und_rundet_nach_aussen():
    assert baseline.sane_range_rule(10.0, 20.0, integer=False, non_negative=False) == (5.0, 25.0)
    # 10.001 - 5.0015 = 4.9995 -> nach unten 4.99; 20.004 + 5.0015 = 25.0055 -> nach oben 25.01
    low, high = baseline.sane_range_rule(10.001, 20.004, integer=False, non_negative=False)
    assert (low, high) == (4.99, 25.01)


def test_sane_range_ganzzahlfeld_rundet_auf_ganze_zahlen():
    assert baseline.sane_range_rule(1.4, 20.6, integer=True, non_negative=False) == (-9.0, 31.0)


def test_sane_range_klemmt_bei_null_wenn_der_deklarierte_bereich_nicht_negativ_ist():
    assert baseline.sane_range_rule(10.0, 60.0, integer=False, non_negative=True) == (0.0, 85.0)
    assert baseline.sane_range_rule(10.0, 60.0, integer=False, non_negative=False)[0] == -15.0


def test_sane_range_rundet_gleitkomma_rauschen_nicht_nach_aussen():
    """0.1 + 0.2 ist 0.30000000000000004; das darf nicht 0.31 werden."""
    low, high = baseline.sane_range_rule(0.1 + 0.2, 0.1 + 0.2, integer=False, non_negative=True)
    assert (low, high) == (0.3, 0.3)


def test_sane_range_im_dokument_traegt_die_quantile_und_den_feldtyp():
    fields = _books_document()["fields"]
    price = fields["price"]["sane_range"]
    assert price["observed"].keys() == {"p01", "p99"}
    assert price["value"][0] == 0.0  # deklariert [0.01, 10000]: nicht unter null
    assert price["value"][1] >= price["observed"]["p99"]
    availability = fields["availability"]["sane_range"]["value"]
    assert all(isinstance(bound, int) for bound in availability)


def test_ohne_beobachtete_werte_bleibt_der_deklarierte_bereich_unangetastet():
    payloads = books_payloads(100)
    for payload in payloads:
        del payload["availability"]
    fields = _derive(make_sample(_books_pack(), payloads))["fields"]
    assert set(fields["availability"]) == {"min_fill_rate"}
    assert fields["availability"]["min_fill_rate"]["value"] == 0.0


# --------------------------------------------------------------------------
# enum
# --------------------------------------------------------------------------


def test_enum_wird_nie_verengt_f3():
    """books beobachtet nur GBP; die deklarierte Liste bleibt vollstaendig."""
    assert baseline.enum_rule(["GBP", "CHF", "EUR", "USD"], ["GBP"]) == ["GBP", "CHF", "EUR", "USD"]
    currency = _books_document()["fields"]["currency"]["enum"]
    assert currency["observed"] == ["GBP"]
    assert currency["value"] == ["GBP", "CHF", "EUR", "USD"]


def test_enum_nimmt_neu_beobachtete_werte_auf_ohne_die_reihenfolge_zu_aendern():
    assert baseline.enum_rule(["GBP", "CHF"], ["SEK", "GBP", "JPY"]) == ["GBP", "CHF", "JPY", "SEK"]


# --------------------------------------------------------------------------
# quality.*
# --------------------------------------------------------------------------


def test_min_rows_per_run_books_liegt_zwischen_200_und_max_urls_per_run():
    """F1: 50 Seiten x 20 Produkte. Der Boden bleibt weit ueber der Phase-0-DoD von 200."""
    pack = _books_pack()
    record = _books_document(1000)["quality"]["min_rows_per_run"]
    assert record["observed"] == 1000
    assert record["value"] == 700  # floor(1000 * (1 - 0.30))
    assert 200 <= record["value"] <= pack.discovery.max_urls_per_run


def test_min_rows_per_run_wird_nicht_bei_der_url_zahl_gedeckelt():
    """#146: 87 Filme aus 6 Seeds. Der Boden ist 60, nicht ``max_urls_per_run`` = 20."""
    pack = load_pack("scrapethissite.com", "oscar_film", root=PACKS)
    assert pack.discovery.max_urls_per_run == 20
    payloads = [
        {"film_id": f"{index:016x}", "title": f"Film {index}", "year": 2010 + index % 6}
        for index in range(87)
    ]
    record = _derive(make_sample(pack, payloads))["quality"]["min_rows_per_run"]
    assert record["observed"] == 87
    assert record["value"] == 60  # floor(87 * (1 - 0.30))
    assert record["rule"] == baseline.RULE_MIN_ROWS
    assert "max_urls" not in record["rule"]


def test_min_rows_per_run_liegt_nie_ueber_dem_median():
    for median in (0, 1, 3, 87, 100, 1000, 12345):
        assert baseline.min_rows_rule(median, row_count_deviation=0.30) <= median
    assert baseline.min_rows_rule(100, row_count_deviation=0.0) == 100
    assert baseline.min_rows_rule(100, row_count_deviation=1.5) == 0  # nie negativ


def test_min_rows_per_run_nimmt_den_median_ueber_die_laeufe():
    ids = tuple(UUID(int=index) for index in (1, 2, 3))
    sample = make_sample(_books_pack(), books_payloads(100), run_ids=ids, run_rows=(100, 900, 1000))
    record = _derive(sample)["quality"]["min_rows_per_run"]
    assert record["observed"] == 900
    assert record["sample_size"] == 3
    assert record["value"] == 630


@pytest.mark.parametrize(
    ("observed", "expected"),
    [(0.0, 0.01), (0.004, 0.01), (0.0123, 0.025), (0.02, 0.04), (0.6, 1.0)],
)
def test_max_duplicate_rate_regel(observed: float, expected: float):
    assert baseline.max_duplicate_rate_rule(observed) == expected


# --------------------------------------------------------------------------
# Jede Zahl ist ein Record
# --------------------------------------------------------------------------


def _documents() -> list[tuple[str, dict]]:
    """Die committeten Dateien plus eine frische Ableitung je Pack.

    Solange keine Baseline committet ist, pruefte ein Test nur ueber die Dateien
    nichts; die Ableitungen aus den Goldens halten ihn in jedem Zustand scharf.
    """
    documents = [
        (path.relative_to(PROJECT_ROOT).as_posix(), json.loads(path.read_text("utf-8")))
        for path in COMMITTED
    ]
    documents += [
        (f"abgeleitet:{domain}/{entity}", _derive(golden_sample(domain, entity)))
        for domain, entity in SOURCES
    ]
    return documents


DOCUMENTS = _documents()
DOCUMENT_IDS = [label for label, _ in DOCUMENTS]


def _thresholds(document: dict) -> list[tuple[str, dict]]:
    leaves = [
        (f"fields.{name}.{key}", record)
        for name, entry in document["fields"].items()
        for key, record in entry.items()
    ]
    leaves += [(f"quality.{key}", record) for key, record in document["quality"].items()]
    return leaves


@pytest.mark.parametrize(("label", "document"), DOCUMENTS, ids=DOCUMENT_IDS)
def test_jeder_schwellwert_traegt_value_rule_observed_sample_size(label: str, document: dict):
    leaves = _thresholds(document)
    assert leaves, f"{label}: keine Schwellwerte"
    for path, record in leaves:
        assert set(record) == RECORD_KEYS, f"{label} {path}"
        missing = [key for key in RECORD_KEYS if record[key] is None]
        assert not missing, f"{label} {path}: {missing} ist null"
        assert isinstance(record["rule"], str)
        assert record["rule"]
        assert isinstance(record["sample_size"], int)


def _floats(node: object) -> list[float]:
    if isinstance(node, float):
        return [node]
    if isinstance(node, dict):
        return [hit for value in node.values() for hit in _floats(value)]
    if isinstance(node, list):
        return [hit for value in node for hit in _floats(value)]
    return []


RULES = {
    baseline.RULE_MIN_FILL_RATE_REQUIRED,
    baseline.RULE_MIN_FILL_RATE_OPTIONAL,
    baseline.RULE_SANE_RANGE,
    baseline.RULE_SANE_RANGE_CLAMPED,
    baseline.RULE_ENUM,
    baseline.RULE_MIN_ROWS,
    baseline.RULE_MAX_DUPLICATE_RATE,
}


@pytest.mark.parametrize(("label", "document"), DOCUMENTS, ids=DOCUMENT_IDS)
def test_jede_regel_im_dokument_ist_eine_die_der_code_kennt(label: str, document: dict):
    """Auch fuer die committeten Dateien: aendert sich eine Regel, muss neu abgeleitet werden.

    Sonst stuende in ``thresholds.json`` eine Begruendung, nach der niemand mehr rechnet.
    """
    for path, record in _thresholds(document):
        assert record["rule"] in RULES, f"{label} {path}: {record['rule']!r}"


def _numbers(node: object, path: str = "") -> list[str]:
    if isinstance(node, bool):
        return []
    if isinstance(node, (int, float)):
        return [path]
    if isinstance(node, dict):
        if set(node) == RECORD_KEYS:
            return []
        return [hit for key, value in node.items() for hit in _numbers(value, f"{path}.{key}")]
    if isinstance(node, list):
        return [
            hit for index, value in enumerate(node) for hit in _numbers(value, f"{path}[{index}]")
        ]
    return []


@pytest.mark.parametrize(("label", "document"), DOCUMENTS, ids=DOCUMENT_IDS)
def test_keine_zahl_steht_ausserhalb_eines_records(label: str, document: dict):
    loose = _numbers({"fields": document["fields"], "quality": document["quality"]})
    assert loose == [], f"{label}: nackte Zahlen unter {loose}"


def test_abgeleitet_wird_nur_was_das_pack_deklariert():
    for domain, entity in SOURCES:
        pack = load_pack(domain, entity, root=PACKS)
        fields = _derive(golden_sample(domain, entity))["fields"]
        assert set(fields) == set(pack.schema_.fields)
        identifiers = baseline.key_components(pack)
        for name, fschema in pack.schema_.fields.items():
            derivable = fschema.sane_range is not None and name not in identifiers
            assert ("sane_range" in fields[name]) == derivable, name
            assert ("enum" in fields[name]) == (fschema.enum is not None), name


# --------------------------------------------------------------------------
# Schluesselbestandteile: Bezeichner, keine Messgroessen (#143)
# --------------------------------------------------------------------------


def test_schluesselbestandteile_folgen_derived_from():
    def components(domain: str, entity: str) -> frozenset[str]:
        return baseline.key_components(load_pack(domain, entity, root=PACKS))

    assert components("books.toscrape.com", "book") == {"upc"}
    assert components("quotes.toscrape.com", "quote") == {"quote_id", "author_slug", "text"}
    assert components("scrapethissite.com", "oscar_film") == {"film_id", "title", "year"}


def _seeded_films_sample():
    """Was ein echter Lauf zeigt: nur Filme der sechs Seed-Jahre des Packs."""
    pack = load_pack("scrapethissite.com", "oscar_film", root=PACKS)
    seeded = {int(seed.rsplit("=", 1)[1]) for seed in pack.discovery.seeds}
    assert seeded == set(range(2010, 2016))
    payloads = [
        payload
        for payload in golden_payloads("scrapethissite.com", "oscar_film")
        if payload["year"] in seeded
    ]
    assert payloads
    return make_sample(pack, payloads)


def test_baseline_ueber_die_seed_jahre_widerspricht_den_goldens_nicht():
    """#143: die Goldens tragen Jahre von 1978 bis 2023, der Lauf sieht nur 2010 bis 2015.

    Ein aus sechs Jahren abgeleiteter Bereich fuer ``year`` waere [2007, 2018] und
    schloesse die meisten Goldens aus. ``year`` geht in ``film_id`` ein und wird
    deshalb gar nicht abgeleitet: es gibt nichts, dem die Goldens widersprechen.
    """
    document = _derive(_seeded_films_sample())
    assert set(document["fields"]["year"]) == {"min_fill_rate"}
    assert document["provenance"]["skipped"] == [
        {"field": "year", "threshold": "sane_range", "reason": baseline.SKIP_KEY_COMPONENT}
    ]
    # Die Messgroessen derselben Quelle werden weiter abgeleitet.
    assert "sane_range" in document["fields"]["awards"]
    assert "sane_range" in document["fields"]["nominations"]


def test_ohne_die_regel_waere_der_bereich_fuer_year_ein_widerspruch():
    """Gegenprobe: die Zahlen, die die Regel verhindert."""
    years = _seeded_films_sample().frame["year"]
    p01 = years.quantile(0.01, interpolation="linear")
    p99 = years.quantile(0.99, interpolation="linear")
    low, high = baseline.sane_range_rule(p01, p99, integer=True, non_negative=True)
    assert (low, high) == (2007, 2018)
    golden_years = {
        payload["year"] for payload in golden_payloads("scrapethissite.com", "oscar_film")
    }
    assert min(golden_years) < low
    assert max(golden_years) > high


def test_packs_ohne_bereich_auf_einem_schluesselfeld_ueberspringen_nichts():
    for domain, entity in (("books.toscrape.com", "book"), ("quotes.toscrape.com", "quote")):
        assert _derive(golden_sample(domain, entity))["provenance"]["skipped"] == []


# --------------------------------------------------------------------------
# Herkunft
# --------------------------------------------------------------------------


def _recomputed_corpus_hash(domain: str, entity: str) -> str:
    """Unabhaengig nachgerechnet: sha256 ueber die sortierten content_hash-Werte."""
    hashes = []
    for meta_path in (FIXTURES / domain / entity / "golden").glob("*/meta.json"):
        meta = json.loads(meta_path.read_text("utf-8"))
        if "golden_label" in meta and (meta_path.parent / "expected.json").is_file():
            hashes.append(meta["content_hash"])
    assert hashes
    return hashlib.sha256("\n".join(sorted(hashes)).encode("ascii")).hexdigest()


@pytest.mark.parametrize(("label", "document"), DOCUMENTS, ids=DOCUMENT_IDS)
def test_herkunft_traegt_fixture_hash_und_lauf_ids(label: str, document: dict):
    provenance = document["provenance"]
    assert provenance["fixture_corpus_hash"] == _recomputed_corpus_hash(
        document["domain"], document["entity"]
    ), f"{label}: die Goldens haben sich seit der Ableitung geaendert"
    run_ids = provenance["source_run_ids"]
    assert isinstance(run_ids, list)
    assert run_ids
    assert all(str(UUID(run_id)) == run_id for run_id in run_ids)
    derived_at = datetime.fromisoformat(provenance["derived_at"].replace("Z", "+00:00"))
    assert provenance["derived_at"].endswith("Z")
    assert derived_at.utcoffset().total_seconds() == 0
    assert set(provenance["tool_versions"]) == {"python", "kintsugi", "polars", "pandera"}


def test_werkzeugversionen_sind_die_installierten():
    versions = _books_document()["provenance"]["tool_versions"]
    assert versions["python"] == platform.python_version()
    assert versions["polars"] == pl.__version__
    assert versions["pandera"] == importlib.metadata.version("pandera")
    assert versions["kintsugi"] == importlib.metadata.version("kintsugi")


# --------------------------------------------------------------------------
# Determinismus
# --------------------------------------------------------------------------


def test_zweimal_ableiten_ist_byte_identisch_bis_auf_derived_at():
    sample = make_sample(_books_pack(), books_payloads(1000))
    first = baseline.render(_derive(sample, now=NOW))
    again = baseline.render(_derive(sample, now=NOW))
    later = baseline.render(_derive(sample, now=datetime(2027, 1, 3, 8, 30, tzinfo=UTC)))
    assert first == again
    differing = [
        (a, b) for a, b in zip(first.splitlines(), later.splitlines(), strict=True) if a != b
    ]
    assert differing == [
        ('    "derived_at": "2026-12-27T12:00:00Z",', '    "derived_at": "2027-01-03T08:30:00Z",')
    ]


def test_schluessel_sind_sortiert_und_floats_fest_formatiert():
    text = baseline.render(_books_document())
    assert json.dumps(json.loads(text), indent=2, sort_keys=True, ensure_ascii=False) + "\n" == text
    # Kein Float mit mehr als sechs Nachkommastellen, keine Exponentialschreibweise.
    floats = _floats(json.loads(text))
    assert floats, "kein Float im Dokument — der Test prueft dann nichts"
    for value in floats:
        assert "e" not in repr(value), value
        assert len(repr(value).split(".")[1]) <= 6, value


# --------------------------------------------------------------------------
# Widerspruch zu den Goldens
# --------------------------------------------------------------------------


def _fixtures_with(tmp_path: Path, **changes: object) -> Path:
    """Kopie der books-Goldens; in ``baseline-01`` sind einzelne Sollwerte ersetzt."""
    root = tmp_path / "fixtures"
    target = root / "books.toscrape.com" / "book"
    shutil.copytree(FIXTURES / "books.toscrape.com" / "book" / "golden", target / "golden")
    expected_path = target / "golden" / "baseline-01" / "expected.json"
    expected = json.loads(expected_path.read_text("utf-8"))
    for name, value in changes.items():
        expected["fields"][name]["value"] = value
    expected_path.write_text(json.dumps(expected, indent=2) + "\n", encoding="utf-8")
    return root


def test_golden_preis_ausserhalb_der_sane_range_bricht_ab_und_nennt_das_feld(tmp_path):
    fixtures = _fixtures_with(tmp_path, price="999.99")
    with pytest.raises(baseline.ContradictionError) as raised:
        _derive(make_sample(_books_pack(), books_payloads(1000)), fixtures=fixtures)
    (only,) = raised.value.contradictions
    assert only.field == "price"
    assert "baseline-01" in only.message
    assert "999.99" in only.message


def test_jedes_widersprechende_feld_wird_genannt(tmp_path):
    fixtures = _fixtures_with(tmp_path, price="999.99", currency="XXX", availability=5000)
    with pytest.raises(baseline.ContradictionError) as raised:
        _derive(make_sample(_books_pack(), books_payloads(1000)), fixtures=fixtures)
    assert {item.field for item in raised.value.contradictions} == {
        "price",
        "currency",
        "availability",
    }


@pytest.mark.parametrize("vorhanden", [False, True], ids=["neu", "bestehend"])
def test_befehl_endet_ungleich_null_und_laesst_thresholds_json_unberuehrt(
    tmp_path, monkeypatch, vorhanden: bool
):
    fixtures = _fixtures_with(tmp_path, price="999.99")
    out = tmp_path / "baselines"
    target = out / "books.toscrape.com" / "book" / "thresholds.json"
    if vorhanden:
        target.parent.mkdir(parents=True)
        target.write_text('{"alt": true}\n', encoding="utf-8")
    before = target.read_bytes() if vorhanden else None

    monkeypatch.setattr(
        baseline,
        "collect",
        lambda domain, entity=None: make_sample(_books_pack(), books_payloads(1000)),
    )
    result = runner.invoke(
        app,
        ["baseline", "books.toscrape.com", "--out", str(out), "--fixtures", str(fixtures)],
    )
    assert result.exit_code == 3, result.output
    assert "price" in result.output
    if vorhanden:
        assert target.read_bytes() == before
    else:
        assert not out.exists()


def test_ohne_golden_fixtures_wird_nichts_abgeleitet(tmp_path):
    with pytest.raises(baseline.BaselineError, match="keine Golden-Fixtures"):
        _derive(make_sample(_books_pack(), books_payloads(10)), fixtures=tmp_path)
