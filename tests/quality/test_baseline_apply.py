"""kintsugi baseline apply: Trockenlauf als Standard, Round-Trip beim Schreiben (I1.7.3).

Kein Netz, keine Datenbank. Gearbeitet wird auf Kopien der drei Packs im Stand vor
der Baseline (``tests/packs_provisional``); die Schwellwerte dazu stammen aus den
Golden-Sollzeilen (``samples.golden_sample``). Die Packs unter ``packs/`` selbst fasst
kein Test an; fuer sie gilt der Abschnitt am Ende: sie tragen genau das, was ``apply``
aus den committeten ``thresholds.json`` schreibt.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from kintsugi import config
from kintsugi.cli import app
from kintsugi.packs.loader import load_pack
from kintsugi.packs.model import SitePack
from kintsugi.packs.validate import validate_pack
from kintsugi.quality import baseline, baseline_apply
from pydantic import ValidationError
from tests.corpus_packs import PROVISIONAL_PACKS
from tests.quality.samples import FIXTURES, PACKS, PROJECT_ROOT, SOURCES, golden_sample
from typer.testing import CliRunner

runner = CliRunner()
NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
BOOKS = ("books.toscrape.com", "book")
ALLOWED_FIELD_KEYS = {"min_fill_rate", "sane_range", "enum"}
ALLOWED_QUALITY_KEYS = {"min_rows_per_run", "max_duplicate_rate", "thresholds_source"}


@pytest.fixture(autouse=True)
def _nicht_in_ci(monkeypatch):
    """GitHub Actions setzt ``CI=true``; ohne das hier lehnte dort jeder --write-Test ab."""
    monkeypatch.delenv("CI", raising=False)


@pytest.fixture(scope="module")
def derived() -> list[dict]:
    """Je Quelle eine Baseline aus den Golden-Sollzeilen — einmal je Modul abgeleitet."""
    return [
        baseline.derive(golden_sample(domain, entity), fixtures_root=FIXTURES, now=NOW)
        for domain, entity in SOURCES
    ]


@pytest.fixture
def work(tmp_path, derived) -> Path:
    """Kopie der provisorischen Packs plus die abgeleitete Baseline je Quelle."""
    shutil.copytree(PROVISIONAL_PACKS, tmp_path / "packs")
    for document in derived:
        baseline.write_thresholds(document, tmp_path / "baselines")
    return tmp_path


def _pack_file(work: Path, domain: str, entity: str) -> Path:
    return work / "packs" / domain / f"{entity}.yaml"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _invoke(work: Path, domain: str, entity: str, *extra: str):
    return runner.invoke(
        app,
        [
            "baseline",
            "apply",
            domain,
            "--entity",
            entity,
            "--packs",
            str(work / "packs"),
            "--baselines",
            str(work / "baselines"),
            *extra,
        ],
    )


def _plan(work: Path, domain: str, entity: str) -> baseline_apply.ApplyResult:
    return baseline_apply.plan(
        domain, entity, packs_root=work / "packs", baselines_root=work / "baselines"
    )


def _write(work: Path, domain: str, entity: str) -> baseline_apply.ApplyResult:
    return baseline_apply.apply(
        domain, entity, packs_root=work / "packs", baselines_root=work / "baselines", write=True
    )


# --------------------------------------------------------------------------
# Trockenlauf
# --------------------------------------------------------------------------


def test_ohne_write_gibt_es_einen_unified_diff_und_die_datei_bleibt_byte_gleich(work):
    path = _pack_file(work, *BOOKS)
    before = _sha256(path)
    result = _invoke(work, *BOOKS)
    assert result.exit_code == 0, result.output
    assert "--- a/packs/books.toscrape.com/book.yaml" in result.output
    assert "+++ b/packs/books.toscrape.com/book.yaml" in result.output
    assert "-  thresholds_source: provisional" in result.output
    assert "+  thresholds_source: baseline" in result.output
    assert "Trockenlauf" in result.output
    assert _sha256(path) == before


def test_trockenlauf_gegen_die_echten_packs_laesst_den_arbeitsbaum_sauber(work):
    """Wie ``git diff --exit-code packs/``: die ausgelieferte Datei ist danach unveraendert."""
    shipped = PACKS / "books.toscrape.com" / "book.yaml"
    before = _sha256(shipped)
    result = runner.invoke(
        app,
        ["baseline", "apply", "books.toscrape.com", "--baselines", str(work / "baselines")],
    )
    assert result.exit_code == 0, result.output
    assert "+++ b/packs/books.toscrape.com/book.yaml" in result.output
    assert _sha256(shipped) == before


def test_entity_wird_aus_dem_packs_verzeichnis_aufgeloest(work):
    assert baseline_apply.resolve_entity(work / "packs", "books.toscrape.com", None) == "book"
    shutil.copy(_pack_file(work, *BOOKS), work / "packs" / "books.toscrape.com" / "author.yaml")
    with pytest.raises(baseline_apply.ApplyError, match="--entity"):
        baseline_apply.resolve_entity(work / "packs", "books.toscrape.com", None)
    with pytest.raises(baseline_apply.ApplyError, match="kein Site-Pack"):
        baseline_apply.resolve_entity(work / "packs", "nosuch.example", None)


# --------------------------------------------------------------------------
# --write
# --------------------------------------------------------------------------


def test_nach_write_tragen_alle_drei_packs_baseline_und_keines_provisional(work):
    for domain, entity in SOURCES:
        result = _invoke(work, domain, entity, "--write")
        assert result.exit_code == 0, result.output
    for domain, entity in SOURCES:
        pack = load_pack(domain, entity, root=work / "packs")
        assert pack.quality.thresholds_source == "baseline"
        assert pack.baseline is not None
        assert [str(run_id) for run_id in pack.baseline.source_run_ids]
        assert pack.baseline.derived_at == NOW
        assert "provisional" not in _pack_file(work, domain, entity).read_text("utf-8")


def test_alle_drei_packs_bestehen_danach_die_statische_pruefung_ohne_findings(work):
    """Einschliesslich der Pflichtfeld-Regel (>= 0.5) und der ADR-013-Quellenregel."""
    for domain, entity in SOURCES:
        _write(work, domain, entity)
        pack = load_pack(domain, entity, root=work / "packs")
        assert validate_pack(pack) == []
        for name, field in pack.schema_.fields.items():
            if field.required:
                assert field.min_fill_rate >= 0.5, name


def test_write_uebernimmt_genau_die_werte_aus_thresholds_json(work):
    _write(work, *BOOKS)
    pack = load_pack(*BOOKS, root=work / "packs")
    thresholds = json.loads(
        (work / "baselines" / "books.toscrape.com" / "book" / "thresholds.json").read_text("utf-8")
    )
    for name, entry in thresholds["fields"].items():
        field = pack.schema_.fields[name]
        assert field.min_fill_rate == entry["min_fill_rate"]["value"]
        if "sane_range" in entry:
            assert list(field.sane_range) == entry["sane_range"]["value"]
        if "enum" in entry:
            assert field.enum == entry["enum"]["value"]
    assert pack.quality.min_rows_per_run == thresholds["quality"]["min_rows_per_run"]["value"]
    assert pack.quality.max_duplicate_rate == thresholds["quality"]["max_duplicate_rate"]["value"]


def test_bereich_eines_schluesselbestandteils_bleibt_der_deklarierte(work):
    """#143: ``year`` geht in ``film_id`` ein; sein Bereich kommt nicht aus der Baseline."""
    result = _write(work, "scrapethissite.com", "oscar_film")
    assert "schema.fields.year.sane_range" not in result.changed_thresholds
    assert "schema.fields.awards.sane_range" in result.changed_thresholds
    text = _pack_file(work, "scrapethissite.com", "oscar_film").read_text("utf-8")
    assert "sane_range: [1927, 2100]" in text


def _strip_allowed(document: dict) -> dict:
    """Das Pack ohne alles, was ``apply`` aendern darf."""
    document = json.loads(json.dumps(document, default=str))
    document.pop("version")
    document.pop("baseline", None)
    for field in document["schema"]["fields"].values():
        for key in ALLOWED_FIELD_KEYS:
            field.pop(key, None)
    for key in ALLOWED_QUALITY_KEYS:
        document["quality"].pop(key, None)
    return document


@pytest.mark.parametrize(("domain", "entity"), SOURCES)
def test_nichts_ausserhalb_der_schwellwerte_wird_angefasst(work, domain: str, entity: str):
    path = _pack_file(work, domain, entity)
    before = yaml.safe_load(path.read_text("utf-8"))
    _write(work, domain, entity)
    after = yaml.safe_load(path.read_text("utf-8"))
    assert _strip_allowed(after) == _strip_allowed(before)
    assert after["version"] == before["version"] + 1


@pytest.mark.parametrize(("domain", "entity"), SOURCES)
def test_kommentare_anchor_hints_und_schluesselreihenfolge_ueberleben(
    work, domain: str, entity: str
):
    path = _pack_file(work, domain, entity)
    before_text = path.read_text("utf-8")
    _write(work, domain, entity)
    after_text = path.read_text("utf-8")

    def comments(text: str) -> list[str]:
        return [line.split("#", 1)[1] for line in text.splitlines() if "#" in line]

    def hints(text: str) -> list[str]:
        return [line for line in text.splitlines() if "anchor_hint:" in line]

    assert comments(after_text) == comments(before_text)
    assert hints(before_text), "kein anchor_hint im Pack — der Test prueft dann nichts"
    assert hints(after_text) == hints(before_text)

    before, after = yaml.safe_load(before_text), yaml.safe_load(after_text)
    top = list(before)
    top.insert(top.index("quality") + 1, "baseline")  # der eine neue Block, hinter quality
    assert list(after) == top
    assert list(after["schema"]["fields"]) == list(before["schema"]["fields"])
    for name, field in before["schema"]["fields"].items():
        assert list(after["schema"]["fields"][name]) == list(field), name
    assert list(after["quality"]) == list(before["quality"])
    assert b"\r\n" not in path.read_bytes()


def test_zweites_write_ist_ein_no_op_leerer_diff_gleiche_bytes_gleiche_version(work):
    path = _pack_file(work, *BOOKS)
    first = _invoke(work, *BOOKS, "--write")
    assert first.exit_code == 0, first.output
    after_first = path.read_bytes()
    version = load_pack(*BOOKS, root=work / "packs").version
    assert version == 2

    second = _invoke(work, *BOOKS, "--write")
    assert second.exit_code == 0, second.output
    assert "---" not in second.output
    assert "+++" not in second.output
    assert "keine Aenderung" in second.output
    assert path.read_bytes() == after_first
    assert load_pack(*BOOKS, root=work / "packs").version == version

    result = _write(work, *BOOKS)
    assert result.diff == ""
    assert result.changed is False
    assert result.written is False


def test_version_steigt_nur_wenn_sich_ein_schwellwert_aendert(work):
    """Dieselben Zahlen wie im Pack: Herkunft wird nachgetragen, die Version bleibt."""
    pack = load_pack(*BOOKS, root=work / "packs")
    target = work / "baselines" / "books.toscrape.com" / "book" / "thresholds.json"
    thresholds = json.loads(target.read_text("utf-8"))
    for name, entry in thresholds["fields"].items():
        field = pack.schema_.fields[name]
        entry["min_fill_rate"]["value"] = field.min_fill_rate
        if "sane_range" in entry:
            entry["sane_range"]["value"] = list(field.sane_range)
        if "enum" in entry:
            entry["enum"]["value"] = field.enum
    thresholds["quality"]["min_rows_per_run"]["value"] = pack.quality.min_rows_per_run
    thresholds["quality"]["max_duplicate_rate"]["value"] = pack.quality.max_duplicate_rate
    target.write_text(json.dumps(thresholds), encoding="utf-8")

    result = _write(work, *BOOKS)
    assert result.changed_thresholds == ()
    assert result.written is True  # thresholds_source und der baseline-Block sind neu
    after = load_pack(*BOOKS, root=work / "packs")
    assert after.version == pack.version
    assert after.quality.thresholds_source == "baseline"
    # Unveraenderte Werte behalten ihre Schreibweise.
    text = _pack_file(work, *BOOKS).read_text("utf-8")
    assert "row_count_deviation: 0.30" in text
    assert "sane_range: [0.01, 10000]" in text


# --------------------------------------------------------------------------
# Nie in CI
# --------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["1", "true"])
def test_ci_gesetzt_verweigert_write_und_die_datei_bleibt_unveraendert(
    work, monkeypatch, value: str
):
    monkeypatch.setenv("CI", value)
    path = _pack_file(work, *BOOKS)
    before = _sha256(path)
    result = _invoke(work, *BOOKS, "--write")
    assert result.exit_code != 0
    assert "CI" in result.output
    assert _sha256(path) == before


def test_ci_gesetzt_erlaubt_den_trockenlauf(work, monkeypatch):
    monkeypatch.setenv("CI", "1")
    result = _invoke(work, *BOOKS)
    assert result.exit_code == 0, result.output
    assert "+++ b/packs/books.toscrape.com/book.yaml" in result.output


def test_ci_verweigerung_kommt_vor_jedem_lesen(tmp_path):
    """Kein Pack, keine Baseline — und trotzdem die CI-Meldung, nicht „Datei fehlt"."""
    with pytest.raises(baseline_apply.CiWriteRefusedError):
        baseline_apply.apply(
            *BOOKS, packs_root=tmp_path, baselines_root=tmp_path, write=True, in_ci=True
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, False),
        ("", False),
        ("0", False),
        ("false", False),
        ("False", False),
        ("1", True),
        ("true", True),
        ("woodpecker", True),
    ],
)
def test_running_in_ci_liest_die_variable_ci(monkeypatch, value: str | None, expected: bool):
    if value is None:
        monkeypatch.delenv("CI", raising=False)
    else:
        monkeypatch.setenv("CI", value)
    assert config.running_in_ci() is expected


# --------------------------------------------------------------------------
# Abbrueche: geschrieben wird dann nichts
# --------------------------------------------------------------------------


def test_ohne_thresholds_json_exit_1_mit_dem_befehl_der_sie_erzeugt(work):
    shutil.rmtree(work / "baselines" / "books.toscrape.com")
    result = _invoke(work, *BOOKS, "--write")
    assert result.exit_code == 1
    assert "kintsugi baseline books.toscrape.com" in result.output


def test_thresholds_einer_anderen_quelle_werden_abgelehnt(work):
    source = work / "baselines" / "quotes.toscrape.com" / "quote" / "thresholds.json"
    shutil.copy(source, work / "baselines" / "books.toscrape.com" / "book" / "thresholds.json")
    with pytest.raises(baseline_apply.ApplyError, match=r"gehoert zu quotes\.toscrape\.com/quote"):
        _plan(work, *BOOKS)


def _edit_thresholds(work: Path, mutate) -> None:
    target = work / "baselines" / "books.toscrape.com" / "book" / "thresholds.json"
    thresholds = json.loads(target.read_text("utf-8"))
    mutate(thresholds)
    target.write_text(json.dumps(thresholds), encoding="utf-8")


def test_unbekanntes_feld_in_thresholds_json_wird_abgelehnt(work):
    def mutate(thresholds: dict) -> None:
        thresholds["fields"]["isbn"] = thresholds["fields"]["upc"]

    _edit_thresholds(work, mutate)
    with pytest.raises(baseline_apply.ApplyError, match="isbn"):
        _plan(work, *BOOKS)


def test_ergebnis_das_die_statische_pruefung_nicht_besteht_wird_nicht_geschrieben(work):
    """Ein Pflichtfeld unter 0.5 kaeme nie aus ``derive``; eine handeditierte Datei schon."""

    def mutate(thresholds: dict) -> None:
        thresholds["fields"]["title"]["min_fill_rate"]["value"] = 0.3

    _edit_thresholds(work, mutate)
    path = _pack_file(work, *BOOKS)
    before = _sha256(path)
    result = _invoke(work, *BOOKS, "--write")
    assert result.exit_code == 1
    assert "min_fill_rate_too_low" in result.output
    assert _sha256(path) == before


def test_pack_das_nicht_verlustfrei_zurueckkommt_wird_nicht_angefasst(work):
    """``~`` statt ``null``: der Writer schriebe ``null`` und bewegte eine fremde Zeile."""
    path = _pack_file(work, *BOOKS)
    text = path.read_text("utf-8").replace("webhook_on_change: null", "webhook_on_change: ~")
    path.write_text(text, encoding="utf-8")
    before = _sha256(path)
    result = _invoke(work, *BOOKS, "--write")
    assert result.exit_code == 1
    assert "verlustfrei" in result.output
    assert "webhook_on_change" in result.output
    assert _sha256(path) == before


@pytest.mark.parametrize(("domain", "entity"), SOURCES)
def test_die_ausgelieferten_packs_kommen_byte_gleich_durch_den_writer(domain: str, entity: str):
    """Voraussetzung fuer alles oben: sonst lehnte ``plan`` die echten Packs ab."""
    text = (PACKS / domain / f"{entity}.yaml").read_text("utf-8")
    engine = baseline_apply._round_trip()
    assert baseline_apply._dump(engine.load(text)) == text


def test_der_geschriebene_pack_kommt_selbst_wieder_byte_gleich_zurueck(work):
    _write(work, *BOOKS)
    text = _pack_file(work, *BOOKS).read_text("utf-8")
    assert baseline_apply._dump(baseline_apply._round_trip().load(text)) == text
    assert "\nbaseline:\n" in text
    assert "derived_at: '2026-12-27T12:00:00Z'\n\nhealing:" in text


# --------------------------------------------------------------------------
# Modell: thresholds_source und der Herkunftsblock gehoeren zusammen
# --------------------------------------------------------------------------


def _raw_books() -> dict:
    path = PROVISIONAL_PACKS / "books.toscrape.com" / "book.yaml"
    return yaml.safe_load(path.read_text("utf-8"))


def test_baseline_ohne_herkunftsblock_laedt_nicht():
    raw = _raw_books()
    raw["quality"]["thresholds_source"] = "baseline"
    with pytest.raises(ValidationError, match="baseline-Block"):
        SitePack.model_validate(raw)


def test_herkunftsblock_neben_provisional_laedt_nicht():
    raw = _raw_books()
    raw["baseline"] = {
        "source_run_ids": ["0d9c4f2e-6f0b-4b1e-9d57-3a2b1c4d5e6f"],
        "derived_at": "2026-12-27T12:00:00Z",
    }
    with pytest.raises(ValidationError, match="thresholds_source"):
        SitePack.model_validate(raw)


def test_herkunftsblock_verlangt_mindestens_eine_lauf_id():
    raw = _raw_books()
    raw["quality"]["thresholds_source"] = "baseline"
    raw["baseline"] = {"source_run_ids": [], "derived_at": "2026-12-27T12:00:00Z"}
    with pytest.raises(ValidationError, match="source_run_ids"):
        SitePack.model_validate(raw)


# --------------------------------------------------------------------------
# Die ausgelieferten Packs: Endzustand von I1.7.3
# --------------------------------------------------------------------------

BASELINES = PROJECT_ROOT / "baselines"
SHIPPED = [
    (domain, entity)
    for domain, entity in SOURCES
    if (BASELINES / domain / entity / "thresholds.json").is_file()
]


def test_jede_committete_baseline_gehoert_zu_einem_ausgelieferten_pack():
    committed = {
        (path.parent.parent.name, path.parent.name)
        for path in BASELINES.glob("*/*/thresholds.json")
    }
    assert committed == set(SHIPPED)
    assert SHIPPED, "keine Baseline committet — die Tests unten pruefen dann nichts"


@pytest.mark.parametrize(("domain", "entity"), SHIPPED)
def test_ausgeliefertes_pack_traegt_baseline_und_besteht_die_statische_pruefung(
    domain: str, entity: str
):
    pack = load_pack(domain, entity, root=PACKS)
    assert pack.quality.thresholds_source == "baseline"
    assert "provisional" not in (PACKS / domain / f"{entity}.yaml").read_text("utf-8")
    assert validate_pack(pack) == []


@pytest.mark.parametrize(("domain", "entity"), SHIPPED)
def test_ausgeliefertes_pack_ist_genau_das_was_apply_aus_der_baseline_schreibt(
    domain: str, entity: str
):
    """Pack und ``thresholds.json`` gehoeren zusammen: ein erneutes apply aendert nichts.

    Faengt beides: ein von Hand nachgezogener Schwellwert im Pack und eine neu
    abgeleitete Baseline, die nie uebernommen wurde.
    """
    result = baseline_apply.plan(domain, entity, packs_root=PACKS, baselines_root=BASELINES)
    assert result.diff == ""
    assert result.changed_thresholds == ()

    pack = load_pack(domain, entity, root=PACKS)
    provenance = json.loads((BASELINES / domain / entity / "thresholds.json").read_text("utf-8"))[
        "provenance"
    ]
    assert pack.baseline is not None
    assert [str(run_id) for run_id in pack.baseline.source_run_ids] == provenance["source_run_ids"]
    assert pack.baseline.derived_at == datetime.fromisoformat(
        provenance["derived_at"].replace("Z", "+00:00")
    )


def test_der_provisorische_stand_ist_wirklich_provisorisch():
    """Die Eingabe der Tests oben: ohne sie waere jedes --write dort ein No-op."""
    for domain, entity in SOURCES:
        pack = load_pack(domain, entity, root=PROVISIONAL_PACKS)
        assert pack.quality.thresholds_source == "provisional"
        assert pack.baseline is None
        assert pack.version == 1
