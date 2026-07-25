"""Pandera-Validierung, die nie in den Runner wirft: SchemaErrors -> QualitySignal (I1.2.3).

docs/04-self-healing.md §Ausloeser (Signaltabelle) und docs/03-data-model.md
§Incidents (``incident_kind``). Der Generator aus I1.2.1 baut das pandera-Schema;
hier wird **``lazy=True``** validiert, ``SchemaErrors`` gefangen und jeder
Fehlerfall auf ein ``QualitySignal`` abgebildet. ``validate`` wirft **nichts** —
Validierung darf den Lauf nie reissen (docs/06 §Betriebsziele).

Der ``reason`` stammt aus dem ``incident_kind``-Enum (docs/03) und wird ueber den
**stabilen Check-Namen** (I1.2.2) bestimmt. pandera nennt die Frame-Checks bei
ihrem Namen (``min_rows_per_run``), die Spalten-Checks aber ueber ihre Repr
(``isin([...])``, ``str_matches(...)``, ``dtype('Float64')``, ``not_nullable``);
``_canonical`` normalisiert beides auf einen stabilen Namen. Ein Check ohne
Mapping-Eintrag ist ein Testfehler (Vollstaendigkeitstest), kein stiller Durchlass.

pandera.polars kann beim Zusammenfuehren gemischt getypter failure_cases (bool vs
string) selbst werfen — ein bekanntes Limit (siehe ``pandera_gen``). Auch das faengt
``validate`` breit ab und liefert ein einzelnes ``schema_change``-Signal statt zu
werfen (docs/06: „stille Datenfehler, die die API erreichen: 0").
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandera.polars as pa
from pydantic import BaseModel, ConfigDict, Field

from kintsugi.classify.enums import IncidentKind
from kintsugi.classify.outcome import INCIDENT_SEVERITY
from kintsugi.quality.pandera_gen import schema_from_sitepack

if TYPE_CHECKING:
    import polars as pl

    from kintsugi.packs.model import SitePack

__all__ = ["CHECK_TO_REASON", "QualitySignal", "emittable_check_names", "validate"]


# Stabiler Check-Name -> incident_kind. F3/AC: der enum-Check (``isin``) faellt auf
# ``range_violation`` (ein Wert ausserhalb der erlaubten Menge ist eine Bereichs-
# verletzung), nicht auf das feinere ``enum_violation`` — so verlangt es das Issue.
CHECK_TO_REASON: dict[str, IncidentKind] = {
    "not_nullable": IncidentKind.fill_rate_drop,  # Null in einem Pflichtfeld
    "dtype": IncidentKind.schema_change,  # falscher Spaltentyp
    "enum": IncidentKind.range_violation,  # Wert ausserhalb der Enum-Menge
    "pattern": IncidentKind.schema_change,  # Wert passt nicht zum Muster
    "min_rows_per_run": IncidentKind.row_count_anomaly,
    "max_duplicate_rate": IncidentKind.row_count_anomaly,
    "max_range_violation_rate": IncidentKind.range_violation,
    "row_count_deviation": IncidentKind.row_count_anomaly,
}


class QualitySignal(BaseModel):
    """Ein aus einem pandera-Fehlerfall abgeleitetes Qualitaetssignal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str | None
    reason: str  # incident_kind-Wert
    severity: str  # info | warn | critical (reine Funktion des reason)
    observed: int  # Zahl der Fehlerfaelle dieser Gruppe
    threshold: str  # der verletzte Check (Name bzw. Repr)
    examples: list[str] = Field(default_factory=list)  # bis zu drei Beispielwerte


def _canonical(check: str) -> str:
    """Normalisiert den pandera-Check-String auf einen stabilen Namen."""
    if check.startswith("isin("):
        return "enum"
    if check.startswith("str_matches("):
        return "pattern"
    if check.startswith("dtype("):
        return "dtype"
    return check  # ``not_nullable`` und die Frame-Check-Namen tragen sich selbst


def _reason_for(check: str) -> IncidentKind:
    # Kein KeyError zur Laufzeit: ein unbekannter Check faellt auf schema_change,
    # der Vollstaendigkeitstest (I1.2.3) verhindert, dass ein Generator-Check
    # ungemappt bleibt.
    return CHECK_TO_REASON.get(_canonical(check), IncidentKind.schema_change)


def emittable_check_names(schema: pa.DataFrameSchema) -> set[str]:
    """Jeder Check-Name, den der Generator fuer dieses Schema emittieren kann.

    dtype ist implizit je Spalte, not_nullable je nicht-nullbarer Spalte; die
    benannten Spalten-Checks (enum/pattern) und die Frame-Checks tragen ihren Namen.
    """
    names: set[str] = {"dtype"}
    for column in schema.columns.values():
        if not column.nullable:
            names.add("not_nullable")
        for check in column.checks or []:
            if check.name:
                names.add(check.name)
    for check in schema.checks:
        if check.name:
            names.add(check.name)
    return names


def _signals_from(failure_cases: pl.DataFrame) -> list[QualitySignal]:
    """Gruppiert failure_cases nach (Spalte, Check) — je Gruppe ein Signal."""
    columns = failure_cases["column"].to_list()
    checks = failure_cases["check"].to_list()
    cases = failure_cases["failure_case"].to_list()

    grouped: dict[tuple[str | None, str], list[object]] = {}
    for column, check, case in zip(columns, checks, cases, strict=True):
        grouped.setdefault((column, check), []).append(case)

    signals: list[QualitySignal] = []
    for (column, check), values in grouped.items():
        reason = _reason_for(check)
        signals.append(
            QualitySignal(
                field=column,
                reason=reason.value,
                severity=INCIDENT_SEVERITY[reason],
                observed=len(values),
                threshold=check,
                examples=[str(value) for value in values[:3]],
            )
        )
    return signals


def validate(frame: pl.DataFrame, pack: SitePack) -> list[QualitySignal]:
    """Validiert ``frame`` gegen das Pack-Schema und liefert Signale — wirft nie."""
    schema = schema_from_sitepack(pack)
    try:
        schema.validate(frame, lazy=True)
    except pa.errors.SchemaErrors as exc:
        return _signals_from(exc.failure_cases)
    except Exception:
        # pandera.polars-Concat-Limit bei gemischt getypten failure_cases: nie in
        # den Runner werfen, ein Sammel-schema_change-Signal statt eines Absturzes.
        return [
            QualitySignal(
                field=None,
                reason=IncidentKind.schema_change.value,
                severity=INCIDENT_SEVERITY[IncidentKind.schema_change],
                observed=0,
                threshold="schema_validation_error",
                examples=[],
            )
        ]
    return []
