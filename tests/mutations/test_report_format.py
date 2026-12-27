"""Die Bewertungstabelle: drei Raten, 66 Zeilen, zwei Dateien (I1.6.8).

Keine Zahl im Bericht ist getippt: die Nenner kommen aus der Registry, das Markdown
aus dem JSON. Diese Datei prueft genau das — und dass ein abweichender Fall den
Build scheitern laesst.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.classify.outcome import Classification
from kintsugi.cli import app
from kintsugi.harness import mutations as mutations_mod
from kintsugi.harness.catalog import evaluate
from kintsugi.harness.mutations import ALL_SOURCES, MutationKind, mutation, registry
from kintsugi.harness.report import (
    HarnessReport,
    build_report,
    render_markdown,
    render_terminal,
    write_reports,
)
from kintsugi.heal_protocol import HealerCapabilities
from tests.mutations.conftest import SEED, SOURCE_KEYS, baseline_for
from tests.mutations.suite_runner import run_suite
from tests.unit.test_docs_links import BANNED
from typer.testing import CliRunner

PROJECT_ROOT = Path(__file__).resolve().parents[2]
README = PROJECT_ROOT / "README.md"

RATE_LINES = {
    "Heilungsrate": re.compile(
        r"^Heilungsrate\s+0/12\s+echte Brüche automatisch behoben\s+\(M01-M12\)$"
    ),
    "Eskalationsrate": re.compile(
        r"^Eskalationsrate\s+4/4\s+fachliche Änderungen erkannt\s+\(M13-M16\)$"
    ),
    "Fehlalarmrate": re.compile(
        r"^Fehlalarmrate\s+0/6\s+Negativfälle fälschlich behandelt\s+\(N01-N06\)$"
    ),
}
MATRIX_LINE = re.compile(r"^(M\d\d|N\d\d)\s+(books|quotes_js|scrapethissite_ajax)\s+\S+")


@pytest.fixture(scope="module")
def cases():
    return [
        evaluate(entry, baseline_for(key), seed=SEED)
        for entry in registry.all()
        for key in SOURCE_KEYS
        if key in entry.applies_to
    ]


@pytest.fixture(scope="module")
def report(cases) -> HarnessReport:
    return build_report(cases)


def _rate_lines(lines: list[str]) -> dict[str, str]:
    return {name: line for line in lines for name in RATE_LINES if line.startswith(name)}


# --- AC1: Terminal-Zusammenfassung und beide Dateien ----------------------------------


def test_lauf_der_suite_gibt_raten_und_matrix_aus_und_schreibt_beide_berichte(tmp_path, capsys):
    run = run_suite(report_dir=tmp_path)
    out = capsys.readouterr().out
    assert run.count("passed") == 66
    assert "Bewertungstabelle (Mutations-Harness)" in out

    lines = out.splitlines()
    found = _rate_lines(lines)
    assert set(found) == set(RATE_LINES)
    for name, pattern in RATE_LINES.items():
        assert pattern.fullmatch(found[name]), found[name]
    assert len([line for line in lines if MATRIX_LINE.match(line)]) == 66

    assert (tmp_path / "harness.json").is_file()
    assert (tmp_path / "harness.md").is_file()
    written = HarnessReport.model_validate_json((tmp_path / "harness.json").read_text("utf-8"))
    assert len(written.matrix) == 66


def test_teil_lauf_schreibt_keinen_bericht(tmp_path, capsys):
    run = run_suite("-k", "M03", report_dir=tmp_path)
    out = capsys.readouterr().out
    assert run.count("passed") == 3
    assert "3 von 66 Fällen gelaufen" in out
    assert not _rate_lines(out.splitlines())  # aus drei Faellen entsteht keine Rate
    assert list(tmp_path.iterdir()) == []


def test_ohne_katalog_im_lauf_bleibt_die_zusammenfassung_stumm(tmp_path, capsys):
    run = run_suite("--deselect", "tests/mutations/test_catalog.py", report_dir=tmp_path)
    assert run.outcomes == {}
    assert "Bewertungstabelle" not in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


# --- AC2: das JSON und sein Modell ----------------------------------------------------


def test_json_validiert_gegen_das_modell_mit_den_vereinbarten_schluesseln(report, tmp_path):
    json_path, _ = write_reports(report, tmp_path)
    document = json.loads(json_path.read_text(encoding="utf-8"))
    assert HarnessReport.model_validate(document) == report
    assert set(document) == {
        "healing_rate",
        "escalation_rate",
        "false_alarm_rate",
        "matrix",
        "known_gaps",
    }
    for key in ("healing_rate", "escalation_rate", "false_alarm_rate"):
        assert set(document[key]) == {"n", "of"}
    assert len(document["matrix"]) == 66
    for row in document["matrix"]:
        assert {"source", "mutation_id", "outcome", "reason"} <= set(row)
    assert {(row["mutation_id"], row["source"]) for row in document["matrix"]} == {
        (entry.id, key) for entry in registry.all() for key in entry.applies_to
    }


def test_modell_lehnt_unbekannte_schluessel_ab(report):
    document = report.model_dump(mode="json")
    document["heilungsrate_von_hand"] = "11/12"
    with pytest.raises(ValueError, match="heilungsrate_von_hand"):
        HarnessReport.model_validate(document)


# --- AC3: die Nenner kommen aus der Registry ------------------------------------------


def test_nenner_zwoelf_vier_sechs(report):
    assert (report.healing_rate.of, report.escalation_rate.of, report.false_alarm_rate.of) == (
        12,
        4,
        6,
    )


def test_ein_voruebergehendes_m17_aendert_den_nenner_ohne_dateiaenderung(cases, monkeypatch):
    assert build_report(cases).healing_rate.of == 12
    monkeypatch.setattr(mutations_mod, "VALID_IDS", (*mutations_mod.VALID_IDS, "M17"))
    monkeypatch.setitem(mutations_mod._REGISTRY, "M17", None)  # wird beim Abbau entfernt
    del mutations_mod._REGISTRY["M17"]

    @mutation(
        id="M17",
        kind=MutationKind.DocumentMutation,
        expect_without_healer=HarnessOutcome.escalated,
        expect_with_healer=HarnessOutcome.auto_healed,
        applies_to=ALL_SOURCES,
        expected_signals=(IncidentKind.fill_rate_drop,),
    )
    def _m17(pack, page, seed):
        return page

    grown = build_report(cases)
    assert grown.healing_rate.of == 13
    assert (grown.escalation_rate.of, grown.false_alarm_rate.of) == (4, 6)
    assert grown.healing_rate.n == 0  # ein Bruch ohne ausgewerteten Fall zaehlt nicht als geheilt


def test_nach_dem_test_ist_die_registry_wieder_bei_zweiundzwanzig():
    assert "M17" not in registry.ids()
    assert len(registry.ids()) == 22


# --- AC4: der eine known_gap ----------------------------------------------------------


def test_known_gaps_ist_genau_m12_mit_begruendung(report):
    assert [gap.id for gap in report.known_gaps] == ["M12"]
    assert report.known_gaps[0].rationale.strip()
    assert report.known_gaps[0].rationale == registry.get("M12").known_gap


def _section(text: str, heading: str) -> str:
    start = text.index(f"\n## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else len(text)]


def test_readme_nennt_den_zugestandenen_fall():
    proving = _section(README.read_text(encoding="utf-8"), "Proving the healer")
    assert "11/12" in proving
    assert "M12" in proving
    assert "known_gap" in proving
    assert "reports/harness.json" in proving
    assert "0/12" in proving  # was der Bericht heute sagt, steht daneben


# --- AC5: das Markdown ist eine Funktion des JSON -------------------------------------


def test_markdown_ist_byte_gleich_render_markdown_des_json(report, tmp_path):
    json_path, markdown_path = write_reports(report, tmp_path)
    with json_path.open(encoding="utf-8") as handle:
        document = json.load(handle)
    assert markdown_path.read_bytes() == render_markdown(document).encode("utf-8")
    assert b"\r" not in markdown_path.read_bytes() + json_path.read_bytes()


def test_jede_zahl_im_markdown_folgt_dem_json(report):
    document = report.model_dump(mode="json")
    document["healing_rate"] = {"n": 11, "of": 12}
    assert "| Heilungsrate | 11/12 |" in render_markdown(document)
    assert "| Heilungsrate | 0/12 |" in render_markdown(report)
    assert len(re.findall(r"^\| [MN]\d\d \|", render_markdown(report), flags=re.MULTILINE)) == 66


def test_bericht_ist_deterministisch(cases, tmp_path):
    first, second = write_reports(build_report(cases), tmp_path / "a")[0], None
    second = write_reports(build_report(list(reversed(cases))), tmp_path / "b")[0]
    assert first.read_bytes() == second.read_bytes()


# --- AC6: der README-Diff bleibt beim known_gap ---------------------------------------


def test_readme_besteht_weiter_die_altlasten_pruefung():
    text = README.read_text(encoding="utf-8")
    assert [needle for needle in BANNED if needle in text] == []


def test_die_notiz_steht_nicht_im_stack_abschnitt():
    """Der Stack-Abschnitt gehoert dem Docs-Epic; dieses Issue hat ihn nicht angefasst."""
    tech = _section(README.read_text(encoding="utf-8"), "Tech")
    for needle in ("known_gap", "harness.json", "M12", "11/12", "no_healer"):
        assert needle not in tech
    assert "Python 3.12" in tech  # der Abschnitt ist der richtige und steht noch da


# --- AC7: eine Abweichung laesst den Build scheitern ----------------------------------


def test_phase_1_erwartung_null_von_zwoelf_alle_no_healer(report):
    assert (report.healing_rate.n, report.escalation_rate.n, report.false_alarm_rate.n) == (0, 4, 0)
    reasons = {row.mutation_id: row.reason for row in report.matrix}
    breaks = [f"M{number:02d}" for number in range(1, 13)]
    assert {reasons[mid] for mid in breaks} == {"no_healer"}
    assert {reasons[f"M{number}"] for number in range(13, 17)} == {"business_change"}
    assert {reasons[f"N{number:02d}"] for number in range(1, 7)} == {"not_a_break"}
    assert report.deviations == ()
    assert all(row.outcome == row.expected for row in report.matrix)


def test_abweichender_fall_traegt_den_grund_deviation(cases):
    index = next(i for i, case in enumerate(cases) if case.mutation_id == "N03")
    treated = [*cases]
    treated[index] = replace(cases[index], outcome=HarnessOutcome.escalated)
    report = build_report(treated)
    assert [(row.mutation_id, row.source) for row in report.deviations] == [("N03", "books")]
    assert report.false_alarm_rate.n == 1  # ein behandelter Negativfall ist ein Fehlalarm


def test_mit_heiler_zaehlt_m12_als_benannte_luecke_nicht_als_abweichung(cases):
    healed = [
        replace(case, outcome=HarnessOutcome.auto_healed) if case.mutation_id < "M12" else case
        for case in cases
    ]
    report = build_report(healed, capabilities=HealerCapabilities.VALUE_ANCHOR)
    assert (report.healing_rate.n, report.healing_rate.of) == (11, 12)  # die README-Zahl
    assert {row.reason for row in report.matrix if row.mutation_id == "M12"} == {"known_gap"}
    assert {row.reason for row in report.matrix if row.mutation_id == "M01"} == {"healed"}
    assert report.deviations == ()
    assert _rate_lines(render_terminal(report))["Heilungsrate"].split()[1] == "11/12"


def test_cli_schreibt_dieselben_berichte_und_endet_mit_null(report, tmp_path):
    result = CliRunner().invoke(app, ["harness", "report", "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert set(_rate_lines(result.output.splitlines())) == set(RATE_LINES)
    reference = write_reports(report, tmp_path / "ref")
    assert (tmp_path / "harness.json").read_bytes() == reference[0].read_bytes()
    assert (tmp_path / "harness.md").read_bytes() == reference[1].read_bytes()


def test_cli_endet_mit_eins_sobald_ein_fall_abweicht(tmp_path, monkeypatch):
    constant = Classification(
        outcome=HarnessOutcome.no_action, signals=(), incident_kinds=(), reason="constant"
    )
    monkeypatch.setattr("kintsugi.harness.simulate.classify", lambda *args, **kwargs: constant)
    result = CliRunner().invoke(app, ["harness", "report", "--out", str(tmp_path)])
    assert result.exit_code == 1
    assert "Abweichung vom deklarierten Outcome" in result.output
    # Der Bericht steht trotzdem da — er ist das, was man dann lesen will.
    written = HarnessReport.model_validate_json((tmp_path / "harness.json").read_text("utf-8"))
    assert len(written.deviations) == 48  # jeder Bruch und jede fachliche Aenderung
    relaxed = CliRunner().invoke(app, ["harness", "report", "--out", str(tmp_path), "--no-check"])
    assert relaxed.exit_code == 0
