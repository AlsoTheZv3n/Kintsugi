"""Das Kreuzprodukt: 22 Mutationen x 3 Quellen = 66 Faelle (I1.6.7).

docs/08-roadmap.md §Phase 1 DoD und docs/07-test-targets.md §Umsetzung. Diese Datei
enthaelt **genau** die 66 Faelle und sonst nichts — die Meta-Tests (ids, Riegel,
Matrix, Anti-Stub) stehen in ``test_catalog_meta.py``, damit die Zahl der
gesammelten Tests hier die Zahl der Katalog-Faelle ist.

Jeder Fall prueft mehr als das Outcome-Label: die ausgeloesten **Signalarten**, die
**betroffenen Felder** und die **Alarmstufe**. Das Soll steht in
``applicability_matrix.json``; die Registry haelt dagegen, was ein Fall ueberhaupt
ausloesen *darf*. Ohne Heiler ist das erwartete Ergebnis ueberall ``escalated``
beziehungsweise ``no_action``.

Kein Fall wird uebersprungen: Mutationen stellen ihre Vorbedingung selbst her.

Jeder Fall meldet sein Ergebnis an ``harness/report.py``; nach dem Lauf steht daraus
die Bewertungstabelle im Terminal und in ``reports/harness.{json,md}``.
"""

from __future__ import annotations

import pytest
from kintsugi.classify.enums import HarnessOutcome
from kintsugi.classify.outcome import INCIDENT_SEVERITY
from kintsugi.harness.catalog import CaseResult, evaluate
from kintsugi.harness.mutations import VALID_IDS, registry
from kintsugi.harness.report import record_case
from tests.mutations.conftest import SEED, SOURCE_KEYS, baseline_for, load_matrix

CASES = [(mid, key) for mid in VALID_IDS for key in SOURCE_KEYS]
CASE_IDS = [f"{mid}-{key}" for mid, key in CASES]

_PHASE1_OUTCOMES = (HarnessOutcome.escalated, HarnessOutcome.no_action)


def check_case(case: CaseResult) -> None:
    """Haelt einen ausgewerteten Fall gegen Registry und Matrix."""
    mid, key = case.mutation_id, case.source_key
    entry = registry.get(mid)
    expected = load_matrix()[f"{mid}-{key}"]

    # Der Fall laeuft wirklich (keine Identitaet, keine unerfuellte Vorbedingung),
    # und sein Vergleichslauf ist sauber — sonst mass er seine eigene Vorbedingung.
    assert expected["applicable"] is True
    assert case.applicable is True
    assert case.reference_clean is True

    # Phase-1-DoD: ohne Heiler escalated bzw. no_action, nie auto_healed.
    assert entry.expect_without_healer in _PHASE1_OUTCOMES
    assert case.outcome is entry.expect_without_healer
    assert case.outcome.value == expected["outcome"]
    assert case.heal_attempts == 0

    # Signalarten: genau die des Solls, und keine, die die Registry nicht erlaubt.
    assert sorted(kind.value for kind in case.incident_kinds) == sorted(expected["signal_kinds"])
    assert set(case.incident_kinds) <= set(entry.expected_signals)
    assert bool(case.incident_kinds) is bool(entry.expected_signals)

    # Betroffene Felder.
    assert sorted(case.affected_fields) == sorted(expected["affected_fields"])

    # Alarmstufe: die hoechste der Signale, je Signal eine reine Funktion der Art.
    assert case.severity == expected["severity"]
    for signal in case.signals:
        assert signal.severity == INCIDENT_SEVERITY[signal.incident_kind]

    assert case.status == expected["status"]


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_katalog(mid: str, key: str, request: pytest.FixtureRequest) -> None:
    case = evaluate(registry.get(mid), baseline_for(key), seed=SEED)
    # Erst merken, dann pruefen: auch ein abweichender Fall gehoert in den Bericht.
    record_case(request.config, case)
    check_case(case)
