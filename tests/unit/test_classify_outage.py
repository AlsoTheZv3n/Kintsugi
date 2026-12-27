"""classify und der Teilausfall: ein Einbruch, den ausgefallene Abrufe erklaeren (N05)."""

from __future__ import annotations

import pytest
from kintsugi.classify.enums import HarnessOutcome, IncidentKind, PrecheckVerdict
from kintsugi.classify.outcome import classify, evidence_signal
from kintsugi.classify.precheck import PrecheckResult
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
                    "upc": {"type": "string", "required": True, "min_fill_rate": 0.99},
                    "stock": {"type": "integer", "required": True, "min_fill_rate": 0.9},
                    "note": {"type": "string", "min_fill_rate": 0.5},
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


def _profile(*, considered: int, written: int, filled: dict[str, int], failed: int = 0):
    """Ein Profil aus Zaehlern: ``filled`` je Feld ueber ``considered`` Plaetze."""
    http = {"200": considered - failed}
    if failed:
        http["503"] = failed
    return QualityProfile(
        fill_rate={name: count / considered for name, count in filled.items()},
        range_violations={},
        row_count=RowCount(actual=written),
        duplicate_rate=0.0,
        http=http,
        fetch_ms_p95=10,
        enum_violations={},
        natural_key_missing=0,
        insufficient_baseline=True,
        rows_considered=considered,
        rows_written=written,
    )


def _outage():
    # 20 Plaetze, 6 ausgefallen, die 14 angekommenen vollstaendig.
    return _profile(
        considered=20, written=14, filled={"upc": 14, "stock": 14, "note": 14}, failed=6
    )


def test_teilausfall_oeffnet_den_incident_und_eskaliert_nicht():
    result = classify(_outage(), _OK, _pack(), _NONE, fetch_failures=6)
    assert result.outcome is HarnessOutcome.no_action
    assert result.incident_kinds == (IncidentKind.fill_rate_drop,)
    assert {signal.field for signal in result.signals} == {"upc", "stock"}
    assert {signal.severity for signal in result.signals} == {"warn"}
    assert "6 failed fetch(es)" in result.reason


def test_ohne_fetch_befund_ist_dasselbe_profil_ein_bruch():
    result = classify(_outage(), _OK, _pack(), _NONE)
    assert result.outcome is HarnessOutcome.escalated
    assert result.signals == classify(_outage(), _OK, _pack(), _NONE, fetch_failures=6).signals


def test_feld_das_auch_auf_angekommenen_seiten_fehlt_eskaliert():
    # stock fehlt auf der Haelfte der 14 angekommenen Seiten: 7/14 < 0.9.
    profile = _profile(
        considered=20, written=14, filled={"upc": 14, "stock": 7, "note": 14}, failed=6
    )
    result = classify(profile, _OK, _pack(), _NONE, fetch_failures=6)
    assert result.outcome is HarnessOutcome.escalated
    assert "1 escalating" in result.reason  # upc ist erklaert, stock nicht


def test_ausfall_erklaert_nur_so_viel_wie_ausgefallen_ist():
    # 6 Plaetze ohne Zeile, aber nur 2 davon sind ausgefallene Abrufe.
    result = classify(_outage(), _OK, _pack(), _NONE, fetch_failures=2)
    assert result.outcome is HarnessOutcome.escalated


def test_lauf_ganz_ohne_zeilen_ist_kein_teilausfall():
    profile = _profile(
        considered=20, written=0, filled={"upc": 0, "stock": 0, "note": 0}, failed=20
    )
    assert classify(profile, _OK, _pack(), _NONE, fetch_failures=20).outcome is (
        HarnessOutcome.escalated
    )


def test_mehrzeilige_seiten_ein_platz_je_ausgefallener_seite():
    # 14 Seiten zu je 10 Zeilen plus 6 ausgefallene Seiten: 146 Plaetze, 140 Zeilen.
    profile = _profile(
        considered=146, written=140, filled={"upc": 140, "stock": 140, "note": 140}, failed=6
    )
    result = classify(profile, _OK, _pack(), _NONE, fetch_failures=6)
    assert [signal.field for signal in result.signals] == ["upc"]  # 0.959 < 0.99
    assert result.outcome is HarnessOutcome.no_action


def test_unveraenderte_seiten_verschieben_den_nenner_nicht_die_entscheidung():
    """Inkrementeller Lauf: 900 von 1000 Seiten unveraendert, 30 ausgefallen, 70 extrahiert.

    Der Fill-Rate-Nenner ist dann 100, nicht 1000 — er steht nicht im Profil und wird
    aus der Schluessel-Rate zurueckgerechnet.
    """
    profile = QualityProfile(
        fill_rate={"upc": 0.7, "stock": 0.7, "note": 0.7},
        range_violations={},
        row_count=RowCount(actual=70),
        duplicate_rate=0.0,
        http={"200": 70, "304": 900, "503": 30},
        fetch_ms_p95=10,
        enum_violations={},
        natural_key_missing=0,
        insufficient_baseline=True,
        rows_considered=1000,
        rows_written=70,
    )
    assert classify(profile, _OK, _pack(), _NONE, fetch_failures=30).outcome is (
        HarnessOutcome.no_action
    )


def test_andere_signale_eskalieren_trotz_teilausfall():
    drift = evidence_signal("value_drift", "note", 3.0, 0.0, IncidentKind.range_violation)
    result = classify(_outage(), _OK, _pack(), _NONE, evidence=[drift], fetch_failures=6)
    assert result.outcome is HarnessOutcome.escalated
    assert IncidentKind.fill_rate_drop in result.incident_kinds


def test_nicht_ok_verdikt_geht_weiter_vor():
    limited = PrecheckResult(verdict=PrecheckVerdict.rate_limited)
    result = classify(_outage(), limited, _pack(), _NONE, fetch_failures=6)
    assert result.incident_kinds == (IncidentKind.rate_limited,)


@pytest.mark.parametrize("failures", [0, -1])
def test_kein_ausfall_kein_abschlag(failures):
    assert classify(_outage(), _OK, _pack(), _NONE, fetch_failures=failures).outcome is (
        HarnessOutcome.escalated
    )


def test_classify_bleibt_rein():
    args = (_outage(), _OK, _pack(), _NONE)
    assert classify(*args, fetch_failures=6) == classify(*args, fetch_failures=6)
