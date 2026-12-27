"""Der reine Outcome-Klassifikator (I1.4.3).

docs/08-roadmap.md §Phase 1 DoD („Ohne Heilung ist das erwartete Ergebnis
ueberall ``escalated`` bzw. ``no_action``"), docs/04-self-healing.md §Ausloeser +
§Vorpruefung, docs/06-observability.md §Alarmstufen.

``classify`` ist eine **reine Funktion**: kein Datenbank-Handle, kein Netz, kein
Dateisystem, keine Wanduhr, kein Zufall. Schwellwerte kommen aus ``pack.quality``
und ``pack.schema.fields`` (Daten, nicht Code — dieselbe eine Wahrheit, die auch
``quality.metrics.triggers`` liest), die gemessenen Werte aus dem
Qualitaetsprofil. Zwei Aufrufe mit gleichen Eingaben liefern gleiche Objekte.

Ablauf: erst das Vorpruefungs-Gate (``precheck``). Ein Nicht-``ok``-Verdikt
erzwingt ``no_action`` und unterdrueckt jedes Profil-Signal — nur der passende
Fetch-Incident (blocked/unreachable/rate_limited/healer_exhausted) wird geoeffnet.
Einzige Ausnahme: ein fehlender Natural Key eskaliert bedingungslos. Ist das
Verdikt ``ok``, entscheiden die Profil-Signale: eine reine
Zeilenzahl-Anomalie ist ``info`` und fuehrt zu ``no_action`` (docs/04-Negativfall
N06, „legitime Mengenaenderung"); jedes andere Signal eskaliert. ``auto_healed``
ist unter ``HealerCapabilities.NONE`` strukturell unerreichbar.

**Strukturbelege** (``evidence``). Drei Bruchbilder aus docs/07 sind am Profil
allein nicht zu unterscheiden: ein entferntes Feld (M13) sieht dort aus wie ein
gebrochener Selektor (M01), neuer nicht deklarierter Inhalt (M14) und ein stiller
Formatwechsel (M08) sehen aus wie gar nichts. Wer die Basis kennt — in Phase 1 der
Mutations-Harness ueber die Golden-Fixtures, ab Phase 2 der DOM-Diff —, reicht die
Befunde als fertige ``Signal``-Objekte herein. ``classify`` bleibt rein: es liest
sie, es erzeugt sie nicht. Ein ``field_removed``-Beleg ersetzt das
Fill-Rate-Signal desselben Felds (das entfernte Feld erklaert seinen Einbruch);
unter einem Nicht-``ok``-Verdikt werden Belege wie Profil-Signale unterdrueckt.

**Teilausfall** (``fetch_failures``, docs/04-Negativfall N05). Der Nenner jeder
Fill-Rate ist die Zahl versuchter Seiten, damit ein Teilausfall sichtbar bleibt —
dann sieht er im Profil aber aus wie ein Bruch in *jedem* Feld. Der Unterschied
liegt nicht im Profil, sondern im Fetch: eine Seite, die gar nicht ankam (5xx, keine
Antwort, Soft-404), repariert kein Selektor. Der Aufrufer reicht deshalb die Zahl
dieser Plaetze herein. Erreicht ein Feld ueber die **angekommenen** Plaetze wieder
seine Schwelle, ist sein Einbruch vom Ausfall erklaert: der Incident
(``fill_rate_drop``, warn) bleibt — die Daten sind unvollstaendig —, er eskaliert
aber nicht und loest keine Heilung aus. Ein Feld, das auch auf den angekommenen
Seiten fehlt, eskaliert unveraendert.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

from kintsugi.classify.enums import HarnessOutcome, IncidentKind, PrecheckVerdict
from kintsugi.classify.precheck import PrecheckResult, precheck_gate
from kintsugi.heal_protocol import HealerCapabilities
from kintsugi.quality.metrics import (
    DUPLICATE_RATE,
    ENUM_VIOLATION,
    FILL_RATE_BELOW_DECLARED,
    NATURAL_KEY_MISSING,
    RANGE_VIOLATION,
    ROW_COUNT_ANOMALY,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kintsugi.packs.model import SitePack
    from kintsugi.quality.profile import QualityProfile

__all__ = [
    "INCIDENT_SEVERITY",
    "Classification",
    "Severity",
    "Signal",
    "classify",
    "derive_signals",
    "evidence_signal",
]

Severity = Literal["info", "warn", "critical"]

# Alarmstufe je Incident-Art (docs/06 §Alarmstufen). Severity ist eine reine
# Funktion der Incident-Art, kein Freiheitsgrad des Aufrufers — der Incident-
# Writer (#98) und die Signale hier lesen genau diese eine Tabelle.
INCIDENT_SEVERITY: dict[IncidentKind, Severity] = {
    IncidentKind.fill_rate_drop: "warn",
    IncidentKind.row_count_anomaly: "info",
    IncidentKind.range_violation: "warn",
    IncidentKind.schema_change: "critical",
    IncidentKind.field_removed: "critical",
    IncidentKind.unreachable: "warn",
    IncidentKind.blocked: "warn",
    IncidentKind.rate_limited: "warn",
    IncidentKind.healer_exhausted: "critical",
    IncidentKind.soft_404: "warn",
    IncidentKind.natural_key_broken: "critical",
    IncidentKind.enum_violation: "warn",
    IncidentKind.duplicate_rate_anomaly: "warn",
}

# Trigger-Name -> Incident-Art. Dieselben Namen wie quality.metrics.triggers.
_TRIGGER_TO_INCIDENT: dict[str, IncidentKind] = {
    FILL_RATE_BELOW_DECLARED: IncidentKind.fill_rate_drop,
    ROW_COUNT_ANOMALY: IncidentKind.row_count_anomaly,
    RANGE_VIOLATION: IncidentKind.range_violation,
    ENUM_VIOLATION: IncidentKind.enum_violation,
    NATURAL_KEY_MISSING: IncidentKind.natural_key_broken,
    DUPLICATE_RATE: IncidentKind.duplicate_rate_anomaly,
}

# Arten, die nie automatisch geheilt werden, immer eskalieren (docs/04
# §„Was niemals automatisch geheilt wird").
_ESCALATE_ONLY_KINDS: frozenset[IncidentKind] = frozenset(
    {
        IncidentKind.enum_violation,
        IncidentKind.natural_key_broken,
        IncidentKind.field_removed,
        IncidentKind.schema_change,
    }
)


# Statusvergleich von Fliesskomma-Raten: 14/20 geteilt durch 14/20 ist nicht immer 1.0.
_EPSILON = 1e-9


class Signal(BaseModel):
    """Ein einzelnes Qualitaetssignal mit gemessenem Wert und Schwelle."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    field: str | None
    observed: float
    threshold: float
    severity: Severity
    incident_kind: IncidentKind


class Classification(BaseModel):
    """Ergebnis des Klassifikators."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: HarnessOutcome
    signals: tuple[Signal, ...]
    incident_kinds: tuple[IncidentKind, ...]
    reason: str


def _signal(id_: str, field: str | None, observed: float, threshold: float) -> Signal:
    kind = _TRIGGER_TO_INCIDENT[id_]
    return Signal(
        id=id_,
        field=field,
        observed=observed,
        threshold=threshold,
        severity=INCIDENT_SEVERITY[kind],
        incident_kind=kind,
    )


def evidence_signal(
    id_: str, field: str | None, observed: float, threshold: float, kind: IncidentKind
) -> Signal:
    """Ein Strukturbeleg als ``Signal``; die Alarmstufe folgt allein aus der Art."""
    return Signal(
        id=id_,
        field=field,
        observed=observed,
        threshold=threshold,
        severity=INCIDENT_SEVERITY[kind],
        incident_kind=kind,
    )


def _with_evidence(signals: list[Signal], evidence: Sequence[Signal]) -> list[Signal]:
    """Mischt Strukturbelege unter die Profil-Signale.

    Ein ``field_removed``-Beleg verdraengt die Fill-Rate-Signale desselben Felds;
    ein Beleg, der ein Profil-Signal nur wiederholt (gleiche id, gleiches Feld),
    faellt weg.
    """
    removed = {s.field for s in evidence if s.incident_kind is IncidentKind.field_removed}
    out = [
        s
        for s in signals
        if not (s.incident_kind is IncidentKind.fill_rate_drop and s.field in removed)
    ]
    seen = {(s.id, s.field) for s in out}
    for sig in evidence:
        if sig.incident_kind is IncidentKind.fill_rate_drop and sig.field in removed:
            continue
        if (sig.id, sig.field) not in seen:
            seen.add((sig.id, sig.field))
            out.append(sig)
    return out


def derive_signals(profile: QualityProfile, pack: SitePack) -> list[Signal]:
    """Die Profil-Signale (schwellwertbasiert, historie-frei).

    Deckt jeden Signal-Typ ausser ``fill_rate_drop_vs_median`` ab: dieser
    Median-Detektor braucht die Historie, die der reine Klassifikator bewusst
    nicht bekommt. Sein Incident (``fill_rate_drop``) faellt ohnehin mit dem
    deklarativen Detektor zusammen.
    """
    out: list[Signal] = []
    schema = pack.schema_
    quality = pack.quality

    # Eine Fill-Rate gibt es nur ueber versuchte Zeilen. Ein Lauf, der gar nichts
    # betrachtet hat (Discovery leer), traegt 0.0 als Konvention, nicht als Messwert
    # — „0 von 0" ist kein Einbruch eines Felds.
    if profile.rows_considered > 0:
        for name, fschema in schema.fields.items():
            rate = profile.fill_rate.get(name)
            if rate is not None and rate < fschema.min_fill_rate:
                out.append(_signal(FILL_RATE_BELOW_DECLARED, name, rate, fschema.min_fill_rate))

    dev = profile.row_count.deviation
    if dev is not None and abs(dev) > quality.row_count_deviation:
        out.append(_signal(ROW_COUNT_ANOMALY, None, abs(dev), quality.row_count_deviation))

    for name, violation in profile.range_violations.items():
        if violation.rate > quality.max_range_violation_rate:
            out.append(
                _signal(RANGE_VIOLATION, name, violation.rate, quality.max_range_violation_rate)
            )

    # Unbedingte, escalate-only Signale (docs/04): Enum-Verletzung > 0, Natural Key.
    for name, count in profile.enum_violations.items():
        out.append(_signal(ENUM_VIOLATION, name, float(count), 0.0))
    if profile.natural_key_missing > 0:
        out.append(_signal(NATURAL_KEY_MISSING, None, float(profile.natural_key_missing), 0.0))

    if profile.duplicate_rate > quality.max_duplicate_rate:
        out.append(
            _signal(DUPLICATE_RATE, None, profile.duplicate_rate, quality.max_duplicate_rate)
        )

    return out


def _outage_share(profile: QualityProfile, pack: SitePack, fetch_failures: int) -> float:
    """Anteil des Fill-Rate-Nenners, den ausgefallene Abrufe belegen (0.0: kein Teilausfall).

    Der Nenner selbst steht nicht im Profil (betrachtete minus versionsbewusst
    unveraenderte Zeilen), laesst sich aber exakt zurueckrechnen: jeder geschriebene
    Record traegt seinen Natural Key — ohne Schluessel wird die Zeile verworfen —,
    also ist ``fill_rate[key] = rows_written / Nenner``. Ein Lauf ganz ohne Records
    ist kein *Teil*ausfall und bekommt keinen Abschlag.
    """
    if fetch_failures <= 0 or profile.rows_written <= 0:
        return 0.0
    key_rate = min(
        (profile.fill_rate.get(name, 0.0) for name in pack.schema_.natural_key), default=0.0
    )
    if key_rate <= 0.0:
        return 0.0
    share = fetch_failures * key_rate / profile.rows_written
    return share if share < 1.0 else 0.0


def _explained_by_outage(signal: Signal, share: float) -> bool:
    """Erreicht das Feld ueber die angekommenen Plaetze wieder seine Schwelle?"""
    if share <= 0.0 or signal.incident_kind is not IncidentKind.fill_rate_drop:
        return False
    return signal.observed / (1.0 - share) >= signal.threshold - _EPSILON


def _dedup_kinds(signals: tuple[Signal, ...]) -> tuple[IncidentKind, ...]:
    seen: dict[IncidentKind, None] = {}
    for sig in signals:
        seen.setdefault(sig.incident_kind, None)
    return tuple(seen)


def _verdict_signal(verdict: PrecheckVerdict, kind: IncidentKind) -> Signal:
    return Signal(
        id=verdict.value,
        field=None,
        observed=1.0,
        threshold=0.0,
        severity=INCIDENT_SEVERITY[kind],
        incident_kind=kind,
    )


def classify(
    profile: QualityProfile,
    precheck: PrecheckResult,
    pack: SitePack,
    capabilities: HealerCapabilities,
    *,
    evidence: Sequence[Signal] = (),
    fetch_failures: int = 0,
) -> Classification:
    """Der Outcome: ``no_action`` | ``escalated`` | ``auto_healed`` (Phase 1: nie).

    ``fetch_failures`` ist die Zahl versuchter Plaetze, die keinen extrahierbaren
    Koerper geliefert haben (der ``partial_failures``-Zaehler des Runners).
    """
    signals = _with_evidence(derive_signals(profile, pack), evidence)
    nkey_signals = tuple(s for s in signals if s.incident_kind is IncidentKind.natural_key_broken)

    gate = precheck_gate(precheck, natural_key_missing=bool(nkey_signals))
    if gate is not None:
        out_signals: list[Signal] = []
        for kind in gate.incident_kinds:
            if kind is IncidentKind.natural_key_broken:
                out_signals.extend(nkey_signals)
            else:
                out_signals.append(_verdict_signal(precheck.verdict, kind))
        reason = (
            f"precheck {precheck.verdict.value}; natural key missing -> escalate"
            if gate.outcome is HarnessOutcome.escalated
            else f"precheck {precheck.verdict.value} -> no_action"
        )
        return Classification(
            outcome=gate.outcome,
            signals=tuple(out_signals),
            incident_kinds=gate.incident_kinds,
            reason=reason,
        )

    # Verdikt ok: die Profil-Signale entscheiden.
    signals_t = tuple(signals)
    if not signals_t:
        return Classification(
            outcome=HarnessOutcome.no_action,
            signals=(),
            incident_kinds=(),
            reason="clean run, no signals",
        )

    # Info-only ist allein die Median-Abweichung (N06). Ein Strukturbeleg derselben
    # Incident-Art — etwa eine Discovery, die gar keine URL mehr liefert (M10) — ist
    # keine legitime Mengenaenderung und eskaliert.
    # Ebenso wenig eskaliert ein Fill-Rate-Einbruch, den ausgefallene Abrufe
    # erklaeren (N05): der Incident wird geoeffnet, geheilt wird nichts.
    share = _outage_share(profile, pack, fetch_failures)
    explained = tuple(s for s in signals_t if _explained_by_outage(s, share))
    escalating = tuple(s for s in signals_t if s.id != ROW_COUNT_ANOMALY and s not in explained)
    incident_kinds = _dedup_kinds(signals_t)

    if not escalating:
        reason = (
            f"fill-rate shortfall explained by {fetch_failures} failed fetch(es) -> no_action"
            if explained
            else "row_count_anomaly only (info) -> no_action"  # docs/04 N06
        )
        return Classification(
            outcome=HarnessOutcome.no_action,
            signals=signals_t,
            incident_kinds=incident_kinds,
            reason=reason,
        )

    can_heal = capabilities is not HealerCapabilities.NONE
    all_healable = all(s.incident_kind not in _ESCALATE_ONLY_KINDS for s in escalating)
    outcome = (
        HarnessOutcome.auto_healed if (can_heal and all_healable) else HarnessOutcome.escalated
    )
    return Classification(
        outcome=outcome,
        signals=signals_t,
        incident_kinds=incident_kinds,
        reason=f"{len(escalating)} escalating signal(s) -> {outcome.value}",
    )
