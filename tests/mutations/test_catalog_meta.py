"""Meta-Tests ueber die Katalog-Suite: was die 66 Faelle wert sind (I1.6.7).

Eine Suite, die eine Konstante erfuellt, beweist nichts; eine, die still Faelle
ueberspringt, ebenso wenig. Diese Datei laesst ``test_catalog.py`` deshalb **im
selben Prozess** noch einmal laufen und prueft die Suite selbst: Zahl und Form der
gesammelten ids, null Skips, und dass sie scheitert, sobald ``classify`` nichts mehr
entscheidet.
"""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import psycopg
import pytest
from kintsugi.classify.enums import HarnessOutcome
from kintsugi.classify.outcome import Classification
from kintsugi.harness.mutations import VALID_IDS, registry
from kintsugi.harness.pages import load_baseline
from sqlalchemy import create_engine
from tests.mutations.conftest import (
    MATRIX_PATH,
    SOCKET_GUARD_MESSAGE,
    SOURCE_KEYS,
    baseline_for,
    load_matrix,
)

SUITE = Path(__file__).with_name("test_catalog.py")
CASE_ID = re.compile(r"^(M(0[1-9]|1[0-6])|N0[1-6])-(books|quotes_js|scrapethissite_ajax)$")
MATRIX_KEYS = {
    "mutation",
    "source",
    "applicable",
    "outcome",
    "signal_kinds",
    "affected_fields",
    "severity",
    "status",
}


@dataclass
class SuiteRun:
    """Was ein Lauf von ``test_catalog.py`` gesammelt und gemeldet hat."""

    exit_code: int = -1
    node_ids: list[str] = field(default_factory=list)
    outcomes: dict[str, str] = field(default_factory=dict)  # Fall-id -> passed|failed|...
    errors: list[str] = field(default_factory=list)

    def count(self, outcome: str) -> int:
        return sum(1 for value in self.outcomes.values() if value == outcome)

    # --- pytest-Hooks ---------------------------------------------------------------

    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        self.node_ids = [item.nodeid for item in items]

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        case_id = report.nodeid.rsplit("[", 1)[-1].rstrip("]")
        if report.when == "call":
            wasxfail = hasattr(report, "wasxfail")
            self.outcomes[case_id] = "xfailed" if wasxfail else report.outcome
        elif report.skipped:
            self.outcomes[case_id] = "skipped"
        elif report.failed:
            self.errors.append(report.nodeid)  # Fehler in Setup oder Teardown


def run_suite() -> SuiteRun:
    """Laesst die 66 Faelle im selben Prozess laufen."""
    recorder = SuiteRun()
    recorder.exit_code = int(
        pytest.main(
            [str(SUITE), "-q", "-p", "no:cacheprovider", "--no-header", "-o", "addopts="],
            plugins=[recorder],
        )
    )
    return recorder


@pytest.fixture(scope="module")
def suite() -> SuiteRun:
    return run_suite()


def _case_ids(run: SuiteRun) -> list[str]:
    return [node_id.rsplit("[", 1)[-1].rstrip("]") for node_id in run.node_ids]


# --- AC1/AC2: 66 Faelle, null Skips, slash-freie ids ----------------------------------


def test_suite_sammelt_genau_66_und_ueberspringt_nichts(suite):
    assert len(suite.node_ids) == 66
    assert suite.count("passed") == 66
    assert suite.count("skipped") == 0
    assert suite.count("xfailed") == 0
    assert suite.count("failed") == 0
    assert suite.errors == []
    assert suite.exit_code == 0


def test_jede_gesammelte_id_hat_die_form_katalog_id_quelle(suite):
    ids = _case_ids(suite)
    assert all(CASE_ID.fullmatch(case_id) for case_id in ids), ids
    assert all("/" not in node_id.rsplit("[", 1)[-1] for node_id in suite.node_ids)
    assert len(set(ids)) == 66
    assert set(ids) == {f"{mid}-{key}" for mid in VALID_IDS for key in SOURCE_KEYS}


def test_webscraper_io_ist_keine_quelle(suite):
    # F4: robots.txt verbietet /test-sites/e-commerce/ — die Quelle ist bewusst nicht dabei.
    assert not any("webscraper" in node_id for node_id in suite.node_ids)
    assert not any("webscraper" in key for key in SOURCE_KEYS)


# --- AC3: der Riegel ist aktiv --------------------------------------------------------


def test_ausgehender_http_aufruf_scheitert_am_riegel():
    with pytest.raises(RuntimeError, match=SOCKET_GUARD_MESSAGE):
        httpx.get("http://93.184.216.34/", timeout=1.0)
    with pytest.raises(RuntimeError, match=SOCKET_GUARD_MESSAGE):
        urllib.request.urlopen("http://93.184.216.34/", timeout=1.0)


def test_auch_eine_datenbankverbindung_scheitert_am_riegel():
    """libpq oeffnet seinen Socket in C — der Riegel greift deshalb auch am Treiber."""
    with pytest.raises(RuntimeError, match=SOCKET_GUARD_MESSAGE):
        psycopg.connect("host=127.0.0.1 port=5432 dbname=kintsugi connect_timeout=1")
    engine = create_engine("postgresql+psycopg://kintsugi:kintsugi@127.0.0.1:5432/kintsugi")
    with pytest.raises(RuntimeError, match=SOCKET_GUARD_MESSAGE):
        engine.connect()


# --- AC4: die Matrix und die Registry -------------------------------------------------


def _disagreements(matrix: dict[str, dict[str, object]]) -> list[str]:
    """Wo die Matrix der Registry widerspricht (leer: beide sind sich einig)."""
    declared = {f"{entry.id}-{key}" for entry in registry.all() for key in entry.applies_to}
    problems = [f"fehlt in der Matrix: {case_id}" for case_id in sorted(declared - set(matrix))]
    problems += [f"nicht deklariert: {case_id}" for case_id in sorted(set(matrix) - declared)]
    for case_id, row in matrix.items():
        if row.get("applicable") is not True:
            problems.append(f"nicht anwendbar markiert: {case_id}")
        if case_id != f"{row.get('mutation')}-{row.get('source')}":
            problems.append(f"id passt nicht zu mutation/source: {case_id}")
    return problems


def test_matrix_hat_66_anwendbare_eintraege_und_deckt_sich_mit_der_registry():
    matrix = load_matrix()
    assert len(matrix) == 66
    assert all(row["applicable"] is True for row in matrix.values())
    assert all(set(row) == MATRIX_KEYS for row in matrix.values())
    assert _disagreements(matrix) == []


def test_abweichung_zwischen_matrix_und_registry_faellt_auf():
    matrix = {case_id: dict(row) for case_id, row in load_matrix().items()}
    del matrix["M03-books"]
    matrix["N06-quotes_js"]["applicable"] = False
    matrix["M17-books"] = {**matrix["M01-books"], "mutation": "M17"}
    assert _disagreements(matrix) == [
        "fehlt in der Matrix: M03-books",
        "nicht deklariert: M17-books",
        "nicht anwendbar markiert: N06-quotes_js",
    ]


def test_matrix_soll_bleibt_innerhalb_der_registry_erwartung():
    """Das Soll der Matrix darf nichts verlangen, was die Registry nicht zulaesst."""
    for case_id, row in load_matrix().items():
        entry = registry.get(str(row["mutation"]))
        assert row["outcome"] == entry.expect_without_healer.value, case_id
        assert row["outcome"] in ("escalated", "no_action"), case_id
        allowed = {kind.value for kind in entry.expected_signals}
        assert set(row["signal_kinds"]) <= allowed, case_id  # type: ignore[call-overload]
        assert row["severity"] in ("info", "warn", "critical", None), case_id
        assert row["status"] in ("ok", "degraded", "failed"), case_id


def test_matrix_ist_gueltiges_json_mit_seed():
    document = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))
    assert document["schema"] == 1
    assert document["seed"] == 1337
    assert list(document["cases"]) == [f"{mid}-{key}" for mid in VALID_IDS for key in SOURCE_KEYS]


# --- AC5: eine Konstante besteht die Suite nicht --------------------------------------


@pytest.mark.parametrize("outcome", [HarnessOutcome.no_action, HarnessOutcome.escalated])
def test_konstantes_classify_laesst_mindestens_zwanzig_faelle_scheitern(monkeypatch, outcome):
    constant = Classification(outcome=outcome, signals=(), incident_kinds=(), reason="constant")
    monkeypatch.setattr("kintsugi.harness.simulate.classify", lambda *args, **kwargs: constant)
    stubbed = run_suite()
    assert len(stubbed.outcomes) == 66
    assert stubbed.count("failed") >= 20
    assert stubbed.exit_code != 0


def test_ohne_stub_besteht_dieselbe_suite(suite):
    """Die Gegenprobe: derselbe In-Prozess-Lauf ist ohne Stub gruen."""
    assert suite.count("failed") == 0


# --- AC7: jede Fixture einmal je Session ----------------------------------------------


def test_jede_fixture_wird_je_session_genau_einmal_geparst(suite, monkeypatch):
    assert suite.count("passed") == 66  # die Suite ist gelaufen, der Bestand geladen
    info = baseline_for.cache_info()
    assert info.misses == len(SOURCE_KEYS)  # ein Laden je Quelle, fuer alle 66 Faelle
    assert info.hits >= 66
    for key in SOURCE_KEYS:
        base = baseline_for(key)
        assert base.parse_count == len(base.golden)
        assert base is baseline_for(key)

    # Ein zweiter Lauf der Suite laedt nichts nach.
    calls: list[str] = []
    monkeypatch.setattr(
        "tests.mutations.conftest.load_baseline",
        lambda key: calls.append(key) or load_baseline(key),
    )
    assert run_suite().count("passed") == 66
    assert calls == []
