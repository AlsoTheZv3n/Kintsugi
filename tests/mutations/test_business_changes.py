"""M13-M16: fachliche Aenderungen eskalieren — ohne und mit Heiler (I1.6.4).

docs/04-self-healing.md §„Was niemals automatisch geheilt wird". Ein entferntes
Feld, ein neues Pflichtfeld, ein nicht mehr extrahierbarer Natural Key und ein Wert
ausserhalb der Enum-Deklaration sind Schemaentscheidungen, keine Reparaturen: beide
Erwartungsspalten stehen auf ``escalated``, und die Tests fahren beide.
"""

from __future__ import annotations

import pytest
from kintsugi.classify.enums import (
    ESCALATE_ON_TO_INCIDENT_KIND,
    HarnessOutcome,
    IncidentKind,
)
from kintsugi.classify.outcome import INCIDENT_SEVERITY
from kintsugi.harness.catalog import evaluate
from kintsugi.harness.evidence import FIELD_REMOVED, UNDECLARED_CONTENT
from kintsugi.harness.mutations import carriers as carriers_mod
from kintsugi.harness.mutations import document as document_mod
from kintsugi.harness.mutations import registry
from kintsugi.harness.mutations.carriers import key_fields, locators, resolve
from kintsugi.harness.mutations.document import M14_FIELD, M16_FIELD
from kintsugi.heal_protocol import HealerCapabilities
from tests.mutations.conftest import SEED, SOURCE_KEYS, baseline_for

IDS = ["M13", "M14", "M15", "M16"]
CASES = [(mid, key) for mid in IDS for key in SOURCE_KEYS]
CASE_IDS = [f"{mid}-{key}" for mid, key in CASES]

_EVERY_HEALER = (
    HealerCapabilities.VALUE_ANCHOR | HealerCapabilities.DOM_DIFF | HealerCapabilities.LLM
)
_PRIMARY = {
    "M13": IncidentKind.field_removed,
    "M14": IncidentKind.schema_change,
    "M15": IncidentKind.natural_key_broken,
    "M16": IncidentKind.enum_violation,
}


def _case(mid: str, key: str, capabilities: HealerCapabilities = HealerCapabilities.NONE):
    return evaluate(registry.get(mid), baseline_for(key), seed=SEED, capabilities=capabilities)


def test_es_sind_genau_zwoelf_faelle():
    assert len(CASES) == 12


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_fall_eskaliert_ohne_heiler_mit_der_erwarteten_incident_art(mid, key):
    case = _case(mid, key)
    assert case.applicable is True
    assert case.reference_clean is True
    assert case.outcome is HarnessOutcome.escalated
    assert _PRIMARY[mid] in case.incident_kinds
    assert set(case.incident_kinds) <= set(registry.get(mid).expected_signals)
    assert case.heal_attempts == 0


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_fall_eskaliert_auch_mit_jedem_heiler(mid, key):
    """Die zweite Erwartungsspalte: kein Heiler darf hier ``auto_healed`` erreichen."""
    case = _case(mid, key, _EVERY_HEALER)
    assert case.outcome is HarnessOutcome.escalated


@pytest.mark.parametrize("mid", IDS)
def test_registry_beide_spalten_escalated(mid):
    entry = registry.get(mid)
    assert entry.expect_without_healer is HarnessOutcome.escalated
    assert entry.expect_with_healer is HarnessOutcome.escalated
    assert entry.applies_to == frozenset(SOURCE_KEYS)


# --- M13: Feld entfernt ------------------------------------------------------------


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_m13_feld_ist_weg_und_incident_ist_field_removed(key):
    base = baseline_for(key)
    case = _case("M13", key)
    (field,) = case.affected_fields
    assert field not in key_fields(base.pack)
    assert [(s.id, s.field) for s in case.signals] == [(FIELD_REMOVED, field)]
    assert case.incident_kinds == (IncidentKind.field_removed,)
    assert case.severity == "critical"
    for outcome in case.assessment.observation.outcomes:
        assert resolve(base.pack, outcome.page, field) == []
        assert all(values.get(field) is None for values in outcome.entities)
    # Die Entitaeten selbst sind noch da — es fehlt ein Feld, nicht die Seite.
    assert len(case.assessment.observation.records) == len(case.reference.observation.records)


def test_m13_books_entfernt_das_availability_element():
    case = _case("M13", "books")
    assert case.affected_fields == ("availability",)
    for outcome in case.assessment.observation.outcomes:
        assert "p.availability" not in outcome.page.text
        assert "available)" not in outcome.page.text  # der Knoten ist weg, nicht verschoben


# --- M14: neues Pflichtfeld --------------------------------------------------------


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_m14_neuer_block_auf_jeder_seite_und_schema_change(key):
    case = _case("M14", key)
    assert case.affected_fields == (M14_FIELD,)
    assert [s.id for s in case.signals] == [UNDECLARED_CONTENT]
    assert case.incident_kinds == (IncidentKind.schema_change,)
    assert case.severity == "critical"
    assert M14_FIELD in (case.signals[0].field or "")
    assert M14_FIELD not in baseline_for(key).pack.schema_.fields  # nicht deklariert
    for outcome in case.assessment.observation.outcomes:
        assert M14_FIELD in outcome.page.text
    # Kein Selektor bricht, kein Feld leidet: Profil und Werte sind unveraendert.
    reference, mutated = case.reference.observation, case.assessment.observation
    assert mutated.profile.fill_rate == reference.profile.fill_rate
    assert mutated.records == reference.records


# --- M15: Natural Key nicht mehr extrahierbar ----------------------------------------


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_m15_natural_key_ist_none_und_incident_critical(key):
    base = baseline_for(key)
    case = _case("M15", key)
    key_field = base.pack.schema_.natural_key[0]
    missing = [
        values
        for outcome in case.assessment.observation.outcomes
        for values in outcome.entities
        if values.get(key_field) is None
    ]
    assert len(missing) >= 1  # die Schluessel-Extraktion liefert None
    observation = case.assessment.observation
    assert observation.profile.natural_key_missing == len(missing)
    assert observation.counters.rows_rejected == {"natural_key_missing": len(missing)}
    assert observation.records == ()  # keine Zeile wird unter falschem Schluessel geschrieben

    broken = [s for s in case.signals if s.incident_kind is IncidentKind.natural_key_broken]
    assert len(broken) == 1
    assert broken[0].severity == "critical"
    assert case.severity == "critical"
    assert INCIDENT_SEVERITY[IncidentKind.natural_key_broken] == "critical"


def test_m15_trifft_bei_abgeleitetem_schluessel_dessen_quelle():
    assert _case("M15", "books").affected_fields == ("upc",)
    assert _case("M15", "quotes_js").affected_fields == ("quote_id", "author_slug")
    assert _case("M15", "scrapethissite_ajax").affected_fields == ("film_id", "title")


# --- M16: Enum-Wert ausserhalb der Deklaration ----------------------------------------


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_m16_genau_eine_zeile_verletzt_das_enum_ohne_toleranzband(key):
    case = _case("M16", key)
    (field,) = case.affected_fields
    pack = case.assessment.observation.pack
    declared = pack.schema_.fields[field].enum
    assert declared is not None

    values = [
        row.get(field)
        for outcome in case.assessment.observation.outcomes
        for row in outcome.entities
    ]
    outside = [value for value in values if value is not None and value not in declared]
    assert len(outside) == 1  # genau eine Zeile
    assert len(values) > 20  # … unter vielen: weit unter jedem 5-%-Band

    (signal,) = case.signals
    assert signal.incident_kind is IncidentKind.enum_violation
    assert signal.field == field  # dem Feld zugeschrieben, das die Deklaration traegt
    assert signal.observed == 1.0
    assert signal.threshold == 0.0  # kein Prozent-Schwellwert
    assert case.incident_kinds == (IncidentKind.enum_violation,)
    # Die Zeile bleibt gueltig (Quarantaene-Code, kein Reject) — der Rest des Laufs ist intakt.
    reference = case.reference.observation
    assert len(case.assessment.observation.records) == len(reference.records)
    assert registry.get("M16").scope == "single_row"


def test_m16_books_trifft_das_abgeleitete_feld_currency(monkeypatch):
    base = baseline_for("books")
    assert base.pack.schema_.fields["currency"].enum == ["GBP", "CHF", "EUR", "USD"]
    assert "currency" not in locators(base.pack)  # F3: keine eigene Extraktionsquelle

    looked_up: list[str] = []

    class Spy(dict):
        def __getitem__(self, name):
            looked_up.append(name)
            return super().__getitem__(name)

    real = carriers_mod.locators
    for module in (carriers_mod, document_mod):
        monkeypatch.setattr(module, "locators", lambda pack: Spy(real(pack)))
    result = registry.get("M16").fn(base.pack, base.pages[0], SEED)
    assert result.target.field == "price"  # das Symbol steht im Preisknoten
    assert result.affected_fields == ("currency",)
    assert "currency" not in looked_up
    monkeypatch.undo()

    case = _case("M16", "books")
    outside = [
        row["currency"]
        for outcome in case.assessment.observation.outcomes
        for row in outcome.entities
        if row["currency"] not in ("GBP", "CHF", "EUR", "USD")
    ]
    assert outside == ["JPY"]
    assert case.signals[0].field == "currency"


@pytest.mark.parametrize("key", ["quotes_js", "scrapethissite_ajax"])
def test_m16_stellt_das_enum_feld_her_wo_das_pack_keines_hat(key):
    base = baseline_for(key)
    assert all(schema.enum is None for schema in base.pack.schema_.fields.values())
    case = _case("M16", key)
    assert case.affected_fields == (M16_FIELD,)
    assert case.reference_clean is True  # die Vorbedingung allein verletzt nichts
    assert M16_FIELD not in base.pack.schema_.fields  # das ausgelieferte Pack bleibt, wie es ist


# --- Vokabular: escalate_on -> incident_kind, ohne Kollaps ----------------------------


def test_jedes_escalate_on_token_bildet_auf_den_gleichnamigen_incident_kind_ab():
    tokens: set[str] = set()
    for key in SOURCE_KEYS:
        tokens.update(baseline_for(key).pack.healing.escalate_on)
    assert tokens == {"field_removed", "schema_change", "enum_violation", "natural_key_broken"}
    for token in tokens:
        kind = ESCALATE_ON_TO_INCIDENT_KIND[token]
        assert kind.value == token  # Identitaet …
        assert kind is IncidentKind(token)
    # … und nie ein Kollaps auf schema_change.
    assert ESCALATE_ON_TO_INCIDENT_KIND["enum_violation"] is IncidentKind.enum_violation
    assert ESCALATE_ON_TO_INCIDENT_KIND["natural_key_broken"] is IncidentKind.natural_key_broken
    collapsed = [
        token
        for token, kind in ESCALATE_ON_TO_INCIDENT_KIND.items()
        if kind is IncidentKind.schema_change and token != "schema_change"
    ]
    assert collapsed == []
    assert len(set(ESCALATE_ON_TO_INCIDENT_KIND.values())) == len(ESCALATE_ON_TO_INCIDENT_KIND)
