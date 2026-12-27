"""Baseline-Stichprobe: die Records des juengsten erfolgreichen Laufs als polars-Frame.

docs/08-roadmap.md, Phase 1, Bullet 7 („Baseline-Profil je Quelle") und
docs/02-site-packs.md §Feldsemantik: ``min_fill_rate`` „wird beim Anlegen aus einem
Baseline-Lauf abgeleitet, nicht geraten". Dieses Modul liefert den Baseline-Lauf als
Daten: ``load_sample`` liest die Records aus PostgreSQL (SQLAlchemy Core auf dem
synchronen psycopg3-Treiber, ADR-008), ``observe`` rechnet die Beobachtungen aus dem
Frame, ``write_thresholds`` schreibt sie nach
``baselines/<domain>/<entity>/thresholds.json``.

**Der Weg zu ``thresholds.json`` importiert nichts aus dem Profiling-Extra.**
ydata-profiling zieht rund 50 Pakete (pandas, matplotlib, scipy, numba) und lebt
deshalb in ``[project.optional-dependencies] profiling``. Nur ``write_profile_html``
fasst es an, und nur innerhalb der Funktion: ein Import auf Modulebene machte jede
CI-Installation (``uv sync --frozen``, ohne Extra) zum Importfehler.

**Welche Records gehoeren zum Lauf?** Der Silver-Bestand ist SCD Typ 2: ein Lauf
schreibt nur geaenderte Zeilen neu und bestaetigt die uebrigen ueber
``last_seen_run_id``. Zum Lauf gehoert deshalb, was er geschrieben hat (der Snapshot
der Zeile stammt aus dem Lauf) oder bestaetigt hat (``last_seen_run_id``). Ein
spaeterer Lauf ueberschreibt die Bestaetigung; fuer diesen Fall zaehlt zusaetzlich
jede Zeile, die vor dem Lauf bestand, seit seinem Beginn gesehen wurde und bei seinem
Ende noch galt. So bleibt die Stichprobe vollstaendig, auch wenn nach dem juengsten
erfolgreichen Lauf noch ein degradierter gelaufen ist.

**Nenner der Fill-Rate** ist ``rows_considered`` des Laufs, nicht die Zahl der
Records: dieselbe Regel wie in ``compute_profile``. Ein Schwellwert, der gegen einen
anderen Nenner abgeleitet waere als der, gegen den er spaeter geprueft wird, loeste
beim ersten Lauf aus oder nie.
"""

from __future__ import annotations

import importlib.util
import json
import statistics
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

import polars as pl
from sqlalchemy import and_, or_, select

from kintsugi.packs.model import SitePack
from kintsugi.storage.tables import record, run, site_pack, snapshot

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from sqlalchemy import Connection

__all__ = [
    "PROFILING_HINT",
    "BaselineError",
    "BaselineSample",
    "NoSuccessfulRunError",
    "ProfilingUnavailableError",
    "collect",
    "frame_from_payloads",
    "load_sample",
    "observe",
    "profiling_available",
    "render",
    "thresholds_path",
    "write_profile_html",
    "write_thresholds",
]

# Der Befehl, der das Extra nachzieht. Steht in jeder Meldung, die sein Fehlen nennt.
PROFILING_HINT = "uv sync --extra profiling"

# Dasselbe Fenster und dieselben Trigger wie der 14-Tage-Median in quality/history.py:
# canary laeuft auf einem Bruchteil der URLs, replay ist kein Produktionslauf.
WINDOW = timedelta(days=14)
QUALIFYING_TRIGGERS = ("schedule", "manual")

_NUMERIC_TYPES = frozenset({"decimal", "integer"})
_FLOAT_DIGITS = 6


class BaselineError(Exception):
    """Die Baseline liess sich nicht bilden — die Meldung nennt den Grund."""


class NoSuccessfulRunError(BaselineError):
    """Fuer (domain, entity) gibt es keinen abgeschlossenen Lauf mit ``status = ok``."""


class ProfilingUnavailableError(BaselineError):
    """``profile.html`` verlangt das Profiling-Extra, und es ist nicht installiert."""


@dataclass(frozen=True)
class BaselineSample:
    """Die Records eines Laufs plus die Lauf-Zahlen, die im Frame nicht stehen."""

    domain: str
    entity: str
    # Die Pack-Version, die den Lauf gefahren hat — nicht zwingend die auf der Platte.
    pack: SitePack
    # run_ids[0] lieferte die Records; alle zusammen tragen den Zeilen-Median.
    run_ids: tuple[UUID, ...]
    # Zeilen je Lauf (rows_valid + rows_unchanged), in der Reihenfolge von run_ids.
    run_rows: tuple[int, ...]
    # Eine Spalte je schema.fields-Feld, eine Zeile je Record; fehlende Werte sind null.
    frame: pl.DataFrame
    rows_considered: int
    # Duplikate stehen nie im Bestand (das erste Vorkommen gewinnt), die Rate kommt
    # deshalb aus den Lauf-Metriken und nicht aus dem Frame.
    duplicate_rate: float


def _num(value: float) -> float:
    """Feste Float-Darstellung: sechs Nachkommastellen, plattformstabil."""
    return round(float(value), _FLOAT_DIGITS)


def _polars_type(field_type: str) -> pl.DataType:
    if field_type == "decimal":
        return pl.Float64()
    if field_type == "integer":
        return pl.Int64()
    if field_type == "boolean":
        return pl.Boolean()
    return pl.String()


def _coerce(value: object, field_type: str) -> object:
    """Payload-Wert in den Spaltentyp. Der Bestand haelt Decimal als String (jsonb)."""
    if value is None or value == "":
        return None
    if field_type == "decimal":
        return float(str(value))
    if field_type == "integer":
        return int(str(value))
    if field_type == "boolean":
        return bool(value)
    return str(value)


def frame_from_payloads(pack: SitePack, payloads: Sequence[Mapping[str, object]]) -> pl.DataFrame:
    """Baut den Frame aus Record-Payloads: eine Spalte je deklariertem Feld.

    Die Spalten stammen aus ``schema.fields``, nicht aus den Payloads: ein Feld, das
    in keinem Record vorkommt, ist eine Spalte voller null (Fill-Rate 0) und keine
    fehlende Spalte.
    """
    columns: dict[str, pl.Series] = {}
    for name, fschema in pack.schema_.fields.items():
        try:
            values = [_coerce(payload.get(name), fschema.type) for payload in payloads]
        except ValueError as exc:
            raise BaselineError(f"Feld {name!r}: Wert passt nicht zum Typ {fschema.type}") from exc
        columns[name] = pl.Series(name, values, dtype=_polars_type(fschema.type))
    return pl.DataFrame(columns)


def _run_rows(metrics: Mapping[str, Any]) -> int:
    counters = metrics.get("counters") or {}
    return int(counters.get("rows_valid", 0)) + int(counters.get("rows_unchanged", 0))


def _resolve_entity(conn: Connection, domain: str, entity: str | None) -> str:
    if entity is not None:
        return entity
    entities = sorted(
        conn.execute(
            select(site_pack.c.entity).where(site_pack.c.domain == domain).distinct()
        ).scalars()
    )
    if not entities:
        raise NoSuccessfulRunError(f"kein Site-Pack fuer {domain} in der Datenbank")
    if len(entities) > 1:
        raise BaselineError(
            f"{domain} hat mehrere Entitaeten ({', '.join(entities)}); --entity angeben"
        )
    return str(entities[0])


def load_sample(conn: Connection, domain: str, entity: str | None = None) -> BaselineSample:
    """Die Stichprobe des juengsten erfolgreichen Laufs von (domain, entity)."""
    entity = _resolve_entity(conn, domain, entity)
    runs = (
        select(run.c.id, run.c.started_at, run.c.finished_at, run.c.metrics, site_pack.c.spec)
        .select_from(run.join(site_pack, site_pack.c.id == run.c.site_pack_id))
        .where(
            site_pack.c.domain == domain,
            site_pack.c.entity == entity,
            run.c.status == "ok",
            run.c.trigger.in_(QUALIFYING_TRIGGERS),
        )
        .order_by(run.c.started_at.desc())
    )
    latest = conn.execute(runs.limit(1)).first()
    if latest is None:
        raise NoSuccessfulRunError(
            f"kein erfolgreicher Lauf fuer {domain}/{entity}: erst `kintsugi run {domain}`"
        )
    window = conn.execute(runs.where(run.c.started_at >= latest.started_at - WINDOW)).all()

    written_or_confirmed = or_(
        snapshot.c.run_id == latest.id,
        record.c.last_seen_run_id == latest.id,
        # Bestaetigung von einem spaeteren Lauf ueberschrieben: die Zeile bestand vor
        # diesem Lauf, wurde seit seinem Beginn gesehen und galt bei seinem Ende noch.
        and_(
            record.c.valid_from < latest.started_at,
            record.c.last_seen_at >= latest.started_at,
            or_(record.c.valid_to.is_(None), record.c.valid_to >= latest.finished_at),
        ),
    )
    payloads = conn.execute(
        select(record.c.payload)
        .select_from(
            record.join(snapshot, snapshot.c.id == record.c.snapshot_id).join(
                site_pack, site_pack.c.id == record.c.site_pack_id
            )
        )
        .where(
            record.c.entity == entity,
            site_pack.c.domain == domain,
            written_or_confirmed,
        )
        .order_by(record.c.natural_key, record.c.valid_from)
    ).scalars()

    pack = SitePack.model_validate(latest.spec)
    frame = frame_from_payloads(pack, list(payloads))
    metrics: Mapping[str, Any] = latest.metrics or {}
    quality = metrics.get("quality") or {}
    return BaselineSample(
        domain=domain,
        entity=entity,
        pack=pack,
        run_ids=tuple(row.id for row in window),
        run_rows=tuple(_run_rows(row.metrics or {}) for row in window),
        frame=frame,
        rows_considered=int(quality.get("rows_considered", frame.height)),
        duplicate_rate=float(quality.get("duplicate_rate", 0.0)),
    )


def collect(domain: str, entity: str | None = None) -> BaselineSample:
    """Oeffnet die Datenbank und laedt die Stichprobe (der einzige DB-Teil)."""
    from kintsugi.storage.db import get_engine

    with get_engine().connect() as conn:
        return load_sample(conn, domain, entity)


def _field_observation(
    column: pl.Series, *, denominator: int, numeric: bool, has_enum: bool
) -> dict[str, object]:
    filled = column.len() - column.null_count()
    out: dict[str, object] = {
        "filled": filled,
        "fill_rate": _num(filled / denominator) if denominator else 0.0,
    }
    values = column.drop_nulls()
    if numeric and filled:
        out["min"] = _num(values.min())  # type: ignore[arg-type]
        out["max"] = _num(values.max())  # type: ignore[arg-type]
        for label, quantile in (("p01", 0.01), ("p99", 0.99)):
            point = values.quantile(quantile, interpolation="linear")
            out[label] = _num(point if point is not None else 0.0)
    if has_enum:
        out["distinct"] = sorted(str(value) for value in values.unique().to_list())
    return out


def observe(sample: BaselineSample) -> dict[str, object]:
    """Was die Stichprobe zeigt: reine polars-Rechnung, kein I/O, keine Wanduhr."""
    # Mehr Records als betrachtete Zeilen gibt es nur, wenn die Zuordnung zum Lauf
    # zu grosszuegig war; dann ist die Record-Zahl der ehrlichere Nenner.
    denominator = max(sample.rows_considered, sample.frame.height)
    fields = {
        name: _field_observation(
            sample.frame[name],
            denominator=denominator,
            numeric=fschema.type in _NUMERIC_TYPES,
            has_enum=fschema.enum is not None,
        )
        for name, fschema in sample.pack.schema_.fields.items()
    }
    return {
        "domain": sample.domain,
        "entity": sample.entity,
        "pack_version": sample.pack.version,
        "sample": {
            "run_ids": [str(run_id) for run_id in sample.run_ids],
            "run_rows": list(sample.run_rows),
            "rows": sample.frame.height,
            "rows_considered": denominator,
        },
        "observed": {
            "fields": fields,
            "duplicate_rate": _num(sample.duplicate_rate),
            "median_rows": _num(statistics.median(sample.run_rows)) if sample.run_rows else 0.0,
        },
    }


def render(document: Mapping[str, object]) -> str:
    """Deterministische Serialisierung: sortierte Schluessel, ein Zeilenende am Schluss."""
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def thresholds_path(out: Path, domain: str, entity: str) -> Path:
    return out / domain / entity / "thresholds.json"


def write_thresholds(document: Mapping[str, object], out: Path) -> Path:
    """Schreibt ``<out>/<domain>/<entity>/thresholds.json`` und gibt den Pfad zurueck."""
    path = thresholds_path(out, str(document["domain"]), str(document["entity"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline="\n": auf Windows schriebe der Textmodus sonst CRLF, und die Datei
    # haette je Plattform einen anderen Hash.
    path.write_text(render(document), encoding="utf-8", newline="\n")
    return path


def profiling_available() -> bool:
    """Ob das Extra installiert ist — ohne es zu importieren."""
    return importlib.util.find_spec("ydata_profiling") is not None


def write_profile_html(sample: BaselineSample, path: Path) -> Path:
    """Das ydata-profiling-Profil der Stichprobe. Der einzige Ort mit dem Extra."""
    if not profiling_available():
        raise ProfilingUnavailableError(
            f"profile.html braucht das Profiling-Extra: {PROFILING_HINT}"
        )
    import pandas  # type: ignore[import-untyped,import-not-found,unused-ignore]
    from ydata_profiling import ProfileReport

    # Ueber ein dict statt ``frame.to_pandas()``: das verlangte zusaetzlich pyarrow.
    data = pandas.DataFrame(sample.frame.to_dict(as_series=False))
    report = ProfileReport(
        data, title=f"{sample.domain}/{sample.entity} — Baseline", minimal=True, progress_bar=False
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    report.to_file(path, silent=True)
    return path
