"""Die Katalog-Suite im selben Prozess noch einmal laufen lassen (I1.6.7, I1.6.8).

Zwei Testdateien brauchen das: die Meta-Tests (zaehlen, was gesammelt wurde, und
pruefen, dass die Suite unter einem gestubbten ``classify`` scheitert) und die Tests
des Berichts (lesen, was der Terminal-Hook ausgibt und schreibt).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest
from kintsugi.harness.report import set_report_dir

SUITE = Path(__file__).with_name("test_catalog.py")


@dataclass
class SuiteRun:
    """Was ein Lauf von ``test_catalog.py`` gesammelt und gemeldet hat."""

    exit_code: int = -1
    node_ids: list[str] = field(default_factory=list)
    outcomes: dict[str, str] = field(default_factory=dict)  # Fall-id -> passed|failed|...
    errors: list[str] = field(default_factory=list)
    report_dir: Path | None = None  # None: der innere Lauf schreibt keinen Bericht

    def count(self, outcome: str) -> int:
        return sum(1 for value in self.outcomes.values() if value == outcome)

    # --- pytest-Hooks ---------------------------------------------------------------

    def pytest_configure(self, config: pytest.Config) -> None:
        # Ein Lauf im Lauf schreibt keinen Bericht: unter gestubbtem classify stuende
        # in reports/ sonst eine Bewertung, die nie gemessen wurde.
        set_report_dir(config, self.report_dir)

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


def run_suite(*extra: str, report_dir: Path | None = None) -> SuiteRun:
    """Laesst die 66 Faelle im selben Prozess laufen (``extra``: weitere pytest-Argumente)."""
    recorder = SuiteRun(report_dir=report_dir)
    recorder.exit_code = int(
        pytest.main(
            [str(SUITE), "-q", "-p", "no:cacheprovider", "--no-header", "-o", "addopts=", *extra],
            plugins=[recorder],
        )
    )
    return recorder
