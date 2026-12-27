"""classify mit Strukturbelegen: rein, unterdrueckbar, feld-genau (E1.6)."""

from __future__ import annotations

import pytest
from kintsugi.classify.enums import HarnessOutcome, IncidentKind, PrecheckVerdict
from kintsugi.classify.outcome import INCIDENT_SEVERITY, classify, evidence_signal
from kintsugi.classify.precheck import PrecheckResult
from kintsugi.classify.status import final_status
from kintsugi.heal_protocol import HealerCapabilities
from kintsugi.packs.model import SitePack
from kintsugi.quality.profile import QualityProfile, RowCount

_NONE = HealerCapabilities.NONE
_OK = PrecheckResult(verdict=PrecheckVerdict.ok)


def _pack() -> SitePack:
    return SitePack.model_validate(
        {
            "apiVersion": "kintsugi/v1",
            "domain": "example.test",
            "entity": "thing",
            "version": 1,
            "discovery": {"strategy": "pagination", "url_template": "p-{n}.html"},
            "extract": {"sources": [{"kind": "css", "fields": {"upc": {"selector": ".upc"}}}]},
            "schema": {
                "natural_key": ["upc"],
                "fields": {
                    "upc": {"type": "string", "required": True},
                    "stock": {"type": "integer", "required": True, "min_fill_rate": 0.9},
                    "note": {"type": "string"},
                },
            },
            "compliance": {
                "tos_url": "https://example.test/",
                "tos_verdict": "permits",
                "tos_reviewed_at": "2026-07-21",
                "reviewed_by": "human:sven",
                "robots_checked_at": "2026-07-21",
                "public_content": True,
                "personal_data": False,
            },
        }
    )


def _profile(*, fill_rate=None, row_count=None) -> QualityProfile:
    return QualityProfile(
        fill_rate=fill_rate or {"upc": 1.0, "stock": 1.0, "note": 1.0},
        range_violations={},
        row_count=row_count or RowCount(actual=100, median_14d=100, deviation=0.0),
        duplicate_rate=0.0,
        http={str(200): 100},
        fetch_ms_p95=10,
        enum_violations={},
        natural_key_missing=0,
        insufficient_baseline=False,
        rows_considered=100,
        rows_written=100,
    )


def test_ohne_belege_bleibt_classify_wie_zuvor():
    assert classify(_profile(), _OK, _pack(), _NONE) == classify(
        _profile(), _OK, _pack(), _NONE, evidence=()
    )
    assert classify(_profile(), _OK, _pack(), _NONE).outcome is HarnessOutcome.no_action


def test_beleg_eskaliert_einen_sonst_sauberen_lauf():
    drift = evidence_signal("value_drift", "note", 3.0, 0.0, IncidentKind.range_violation)
    result = classify(_profile(), _OK, _pack(), _NONE, evidence=[drift])
    assert result.outcome is HarnessOutcome.escalated
    assert result.incident_kinds == (IncidentKind.range_violation,)
    assert result.signals == (drift,)


def test_field_removed_ersetzt_das_fill_rate_signal_desselben_felds():
    removed = evidence_signal("field_removed", "stock", 0.0, 0.0, IncidentKind.field_removed)
    profile = _profile(fill_rate={"upc": 1.0, "stock": 0.0, "note": 1.0})
    plain = classify(profile, _OK, _pack(), _NONE)
    assert plain.incident_kinds == (IncidentKind.fill_rate_drop,)
    result = classify(profile, _OK, _pack(), _NONE, evidence=[removed])
    assert result.incident_kinds == (IncidentKind.field_removed,)
    assert [(s.id, s.field) for s in result.signals] == [("field_removed", "stock")]
    assert result.outcome is HarnessOutcome.escalated


def test_field_removed_laesst_andere_felder_unberuehrt():
    removed = evidence_signal("field_removed", "note", 0.0, 0.0, IncidentKind.field_removed)
    profile = _profile(fill_rate={"upc": 1.0, "stock": 0.0, "note": 0.0})
    result = classify(profile, _OK, _pack(), _NONE, evidence=[removed])
    assert set(result.incident_kinds) == {IncidentKind.fill_rate_drop, IncidentKind.field_removed}
    assert ("fill_rate_below_declared", "stock") in [(s.id, s.field) for s in result.signals]


def test_field_removed_ist_auch_mit_heiler_nie_heilbar():
    removed = evidence_signal("field_removed", "stock", 0.0, 0.0, IncidentKind.field_removed)
    profile = _profile(fill_rate={"upc": 1.0, "stock": 0.0, "note": 1.0})
    healer = HealerCapabilities.VALUE_ANCHOR
    assert classify(profile, _OK, _pack(), healer).outcome is HarnessOutcome.auto_healed
    result = classify(profile, _OK, _pack(), healer, evidence=[removed])
    assert result.outcome is HarnessOutcome.escalated


@pytest.mark.parametrize(
    "verdict",
    [v for v in PrecheckVerdict if v is not PrecheckVerdict.ok],
    ids=lambda v: v.value,
)
def test_belege_werden_unter_nicht_ok_verdikt_unterdrueckt(verdict):
    drift = evidence_signal("value_drift", "note", 3.0, 0.0, IncidentKind.range_violation)
    result = classify(_profile(), PrecheckResult(verdict=verdict), _pack(), _NONE, evidence=[drift])
    assert result.outcome is HarnessOutcome.no_action
    assert IncidentKind.range_violation not in result.incident_kinds


def test_median_abweichung_bleibt_info_ein_mengenbeleg_eskaliert():
    profile = _profile(row_count=RowCount(actual=40, median_14d=100, deviation=-0.6))
    seasonal = classify(profile, _OK, _pack(), _NONE)
    assert seasonal.outcome is HarnessOutcome.no_action  # N06: legitime Mengenaenderung
    assert seasonal.incident_kinds == (IncidentKind.row_count_anomaly,)

    empty = evidence_signal("discovery_empty", None, 0.0, 20.0, IncidentKind.row_count_anomaly)
    result = classify(_profile(), _OK, _pack(), _NONE, evidence=[empty])
    assert result.outcome is HarnessOutcome.escalated  # M10: gar keine URL mehr
    assert result.incident_kinds == (IncidentKind.row_count_anomaly,)


def test_doppelter_beleg_wird_nicht_doppelt_gemeldet():
    drift = evidence_signal("value_drift", "note", 3.0, 0.0, IncidentKind.range_violation)
    result = classify(_profile(), _OK, _pack(), _NONE, evidence=[drift, drift])
    assert len(result.signals) == 1


def test_alarmstufe_eines_belegs_folgt_allein_der_incident_art():
    for kind, severity in INCIDENT_SEVERITY.items():
        assert evidence_signal("x", None, 1.0, 0.0, kind).severity == severity


def test_final_status_praezedenz():
    base = {"has_error": False, "verdict_non_ok": False, "partial": False, "meets_min": True}
    assert final_status(**base) == "ok"
    assert final_status(**{**base, "meets_min": False}) == "failed"
    # Teilausfall und Nicht-ok-Verdikt dominieren die Zeilenschwelle: degraded, nie failed.
    assert final_status(**{**base, "meets_min": False, "partial": True}) == "degraded"
    assert final_status(**{**base, "meets_min": False, "verdict_non_ok": True}) == "degraded"
    assert final_status(**{**base, "has_error": True, "partial": True}) == "failed"
