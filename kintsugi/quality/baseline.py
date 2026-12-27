"""Baseline-Stichprobe: die Records des juengsten erfolgreichen Laufs als polars-Frame.

docs/08-roadmap.md, Phase 1, Bullet 7 („Baseline-Profil je Quelle") und
docs/02-site-packs.md §Feldsemantik: ``min_fill_rate`` „wird beim Anlegen aus einem
Baseline-Lauf abgeleitet, nicht geraten". Dieses Modul liefert den Baseline-Lauf als
Daten: ``load_sample`` liest die Records aus PostgreSQL (SQLAlchemy Core auf dem
synchronen psycopg3-Treiber, ADR-008), ``observe`` rechnet die Beobachtungen aus dem
Frame, ``derive`` macht daraus Schwellwerte, ``write_thresholds`` schreibt sie nach
``baselines/<domain>/<entity>/thresholds.json``.

**Jede Zahl traegt ihre Herkunft** (I1.7.2). Ein Schwellwert ist ein Record
``{value, rule, observed, sample_size}``: was gilt, nach welcher Regel, aus welcher
Beobachtung, ueber wie viele Werte. Die fuenf Regeln stehen als reine Funktionen in
diesem Modul (``min_fill_rate_rule`` bis ``max_duplicate_rate_rule``). Abgeleitet
wird nur, was das Pack schon deklariert: eine Baseline ersetzt geschaetzte Zahlen,
sie erfindet keine neuen Constraints. Ein Feld ohne ``sane_range`` bekommt keine,
ein Feld ohne ``enum`` auch nicht.

**Schluesselbestandteile bekommen keine abgeleitete ``sane_range``.** Ein Feld, das
in den Natural Key eingeht (direkt oder als Quelle eines abgeleiteten Schluessels),
ist ein Bezeichner und keine Messgroesse: neue Entitaeten bringen neue Werte, und
welche Werte die Stichprobe zeigt, bestimmt die Discovery, nicht die Quelle. Bei
scrapethissite ist das ``year``: sechs Seeds, 2010 bis 2015, also beobachtet der Lauf
genau diese sechs Jahre. Ein daraus abgeleiteter Bereich meldete jeden Film eines
siebten Seeds als Bereichsverletzung. Der deklarierte Bereich bleibt deshalb stehen;
``provenance.skipped`` nennt das Feld und den Grund.

**Die Goldens haben das letzte Wort.** Liegt ein Sollwert einer Golden-Fixture
ausserhalb eines abgeleiteten Bereichs oder Enums, bricht ``derive`` mit
``ContradictionError`` ab und nennt jedes betroffene Feld; geschrieben wird dann
nichts. Dasselbe gilt fuer ein Pflichtfeld, das seltener als in der Haelfte der
Zeilen gefuellt ist: die Untergrenze 0.5 laege ueber der Beobachtung, der Schwellwert
loeste beim naechsten Lauf aus.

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

import hashlib
import importlib.metadata
import importlib.util
import json
import math
import platform
import statistics
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

import polars as pl
from sqlalchemy import and_, or_, select

from kintsugi import __version__
from kintsugi.harness.expected_model import ExpectedFixture
from kintsugi.packs.model import SitePack
from kintsugi.storage.tables import record, run, site_pack, snapshot

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from sqlalchemy import Connection

__all__ = [
    "PROFILING_HINT",
    "BaselineError",
    "BaselineSample",
    "Contradiction",
    "ContradictionError",
    "NoSuccessfulRunError",
    "ProfilingUnavailableError",
    "collect",
    "derive",
    "enum_rule",
    "fixture_corpus_hash",
    "frame_from_payloads",
    "key_components",
    "load_sample",
    "max_duplicate_rate_rule",
    "min_fill_rate_rule",
    "min_rows_rule",
    "observe",
    "profiling_available",
    "render",
    "sane_range_rule",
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
class Contradiction:
    """Ein abgeleiteter Wert, der einem Golden-Sollwert oder sich selbst widerspricht."""

    field: str
    message: str


class ContradictionError(BaselineError):
    """Die Ableitung widerspricht den Goldens. Traegt jedes betroffene Feld."""

    def __init__(self, contradictions: Sequence[Contradiction]) -> None:
        self.contradictions = tuple(contradictions)
        lines = [f"{item.field}: {item.message}" for item in self.contradictions]
        super().__init__("Ableitung widerspricht den Golden-Fixtures:\n" + "\n".join(lines))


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


# --------------------------------------------------------------------------
# Die fuenf Ableitungsregeln. Rein, ohne Frame: jede ist einzeln pruefbar.
# --------------------------------------------------------------------------

FILL_RATE_MARGIN = 0.02
REQUIRED_FILL_RATE_FLOOR = 0.5  # docs/02: ein Pflichtfeld darf nicht unter 0.5 liegen
RANGE_SPREAD_FACTOR = 0.5
DUPLICATE_RATE_FLOOR = 0.01

RULE_MIN_FILL_RATE_REQUIRED = "round(observed - 0.02, 2), never above observed, floor 0.5"
RULE_MIN_FILL_RATE_OPTIONAL = "round(observed - 0.02, 2), never above observed, floor 0.0"
RULE_SANE_RANGE = "[p01 - 0.5*(p99-p01), p99 + 0.5*(p99-p01)], rounded outward"
RULE_SANE_RANGE_CLAMPED = RULE_SANE_RANGE + ", clamped at 0"
RULE_ENUM = "union(declared, observed), never a narrowing"
RULE_MIN_ROWS = "floor(median_rows * (1 - row_count_deviation))"
RULE_MAX_DUPLICATE_RATE = "max(2 * observed, 0.01), 3 decimals"

SKIP_KEY_COMPONENT = "natural key component: an identifier, not a measurement"


def min_fill_rate_rule(observed: float, *, required: bool) -> float:
    """``round(observed - 0.02, 2)`` mit Untergrenze 0.5 (Pflichtfeld) bzw. 0.0.

    Die Untergrenze kann ein Pflichtfeld ueber seine Beobachtung heben (beobachtet
    0.4, abgeleitet 0.5). Das ist kein Schwellwert, sondern ein Widerspruch; ihn zu
    melden ist Sache von ``derive``.
    """
    floor = REQUIRED_FILL_RATE_FLOOR if required else 0.0
    return max(round(observed - FILL_RATE_MARGIN, 2), floor)


def _outward(value: float, *, digits: int, up: bool) -> float:
    """Rundet vom Bereich weg. Vorher auf 9 Stellen, damit 84.50000000000001 nicht 84.51 wird."""
    scale = float(10**digits)
    scaled = round(value * scale, 9 - digits)
    return (math.ceil(scaled) if up else math.floor(scaled)) / scale


def sane_range_rule(
    p01: float, p99: float, *, integer: bool, non_negative: bool
) -> tuple[float, float]:
    """Der 1-%-bis-99-%-Kern, je Seite um seine halbe Breite geweitet, nach aussen gerundet.

    Ganzzahlfelder runden auf ganze Zahlen, Dezimalfelder auf zwei Stellen. Ein Feld,
    dessen deklarierter Bereich nicht unter null beginnt, bekommt auch abgeleitet
    keine negative Untergrenze.
    """
    spread = p99 - p01
    digits = 0 if integer else 2
    low = _outward(p01 - RANGE_SPREAD_FACTOR * spread, digits=digits, up=False)
    high = _outward(p99 + RANGE_SPREAD_FACTOR * spread, digits=digits, up=True)
    if non_negative:
        low = max(low, 0.0)
    return (low, high)


def enum_rule(declared: Sequence[str], observed: Sequence[str]) -> list[str]:
    """Deklariert plus neu beobachtet. Die deklarierte Reihenfolge bleibt, Neues folgt sortiert.

    Nie eine Verengung (F3): books beobachtet nur ``GBP``, weil ``currency`` aus dem
    Pfundzeichen stammt. ``[GBP, CHF, EUR, USD]`` auf ``[GBP]`` zu kuerzen machte
    jeden kuenftigen Nicht-GBP-Wert zu einer falschen ``enum_violation`` (M16).
    """
    known = set(declared)
    return [*declared, *sorted(value for value in set(observed) if value not in known)]


def min_rows_rule(median_rows: float, *, row_count_deviation: float) -> int:
    """``floor(median * (1 - deviation))``: der Median der Laeufe, um die Toleranz gesenkt.

    Kein Deckel bei ``discovery.max_urls_per_run`` (#146). Der verglich Zeilen mit
    URLs: bei einer Entitaet je Seite griff er nie, weil der Boden unter dem Median
    liegt und der Median unter der URL-Zahl; bei mehreren Entitaeten je Seite
    drueckte er den Boden weit unter das Beobachtete (scrapethissite: 87 Filme aus
    6 Seeds, Boden 60, gedeckelt auf 20).
    """
    return max(math.floor(round(median_rows * (1 - row_count_deviation), 9)), 0)


def max_duplicate_rate_rule(observed: float) -> float:
    """Das Doppelte der Beobachtung, mindestens 0.01, auf drei Stellen."""
    return min(round(max(2 * observed, DUPLICATE_RATE_FLOOR), 3), 1.0)


def _threshold(value: object, rule: str, observed: object, sample_size: int) -> dict[str, object]:
    return {"value": value, "rule": rule, "observed": observed, "sample_size": sample_size}


def _as_number(value: float, *, integer: bool) -> float | int:
    return int(value) if integer else _num(value)


# --------------------------------------------------------------------------
# Golden-Fixtures: Herkunfts-Hash und Sollwerte fuer die Widerspruchspruefung.
# --------------------------------------------------------------------------


def _golden_dirs(fixtures_root: Path, domain: str, entity: str) -> list[tuple[str, Path]]:
    """``(content_hash, Verzeichnis)`` je Golden-Fixture, in Pfadreihenfolge."""
    golden = fixtures_root / domain / entity / "golden"
    found: list[tuple[str, Path]] = []
    for meta_path in sorted(golden.glob("*/meta.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        # Ohne golden_label ist es ein Fremdformat (CssExtractor-Baseline), dieselbe
        # Abgrenzung wie im Replay-Harness.
        if "golden_label" in meta and (meta_path.parent / "expected.json").is_file():
            found.append((str(meta["content_hash"]), meta_path.parent))
    if not found:
        raise BaselineError(f"keine Golden-Fixtures unter {golden.as_posix()}")
    return found


def fixture_corpus_hash(fixtures_root: Path, domain: str, entity: str) -> str:
    """sha256 ueber die sortierten Inhalts-Hashes der Golden-Fixtures von (domain, entity).

    Haelt fest, gegen welchen Golden-Bestand die Widerspruchspruefung lief: aendert
    sich eine Fixture, passt der Hash in ``thresholds.json`` nicht mehr.
    """
    hashes = sorted(content_hash for content_hash, _ in _golden_dirs(fixtures_root, domain, entity))
    return hashlib.sha256("\n".join(hashes).encode("ascii")).hexdigest()


def _golden_contradictions(
    fields: Mapping[str, Mapping[str, Mapping[str, Any]]],
    fixtures_root: Path,
    domain: str,
    entity: str,
) -> list[Contradiction]:
    out: list[Contradiction] = []
    for _, directory in _golden_dirs(fixtures_root, domain, entity):
        expected = ExpectedFixture.model_validate_json(
            (directory / "expected.json").read_text(encoding="utf-8")
        )
        for row in expected.expected_rows():
            for name, cell in row.items():
                derived = fields.get(name)
                if derived is None or cell.value is None:
                    continue
                if "sane_range" in derived and not isinstance(cell.value, bool):
                    low, high = derived["sane_range"]["value"]
                    try:
                        number = float(str(cell.value))
                    except ValueError:
                        continue
                    if number < low or number > high:
                        out.append(
                            Contradiction(
                                name,
                                f"Golden {directory.name} erwartet {cell.value}, ausserhalb "
                                f"der abgeleiteten sane_range [{low}, {high}]",
                            )
                        )
                if "enum" in derived and str(cell.value) not in derived["enum"]["value"]:
                    out.append(
                        Contradiction(
                            name,
                            f"Golden {directory.name} erwartet {cell.value!r}, nicht im "
                            f"abgeleiteten enum {derived['enum']['value']}",
                        )
                    )
    return out


def key_components(pack: SitePack) -> frozenset[str]:
    """Die Felder, die den Natural Key bilden — direkt oder ueber ``derived_from``.

    ``film_id`` entsteht aus ``[title, year]``: alle drei gehoeren dazu. Verfolgt
    wird die ganze Kette, falls eine Quelle selbst abgeleitet ist.
    """
    fields = pack.schema_.fields
    found: set[str] = set()
    pending = list(pack.schema_.natural_key)
    while pending:
        name = pending.pop()
        if name in found:
            continue
        found.add(name)
        fschema = fields.get(name)
        if fschema is not None and fschema.derived_from is not None:
            source = fschema.derived_from.source
            pending.extend([source] if isinstance(source, str) else source)
    return frozenset(found)


def _tool_versions() -> dict[str, str]:
    return {
        "python": platform.python_version(),
        "kintsugi": __version__,
        "polars": pl.__version__,
        "pandera": importlib.metadata.version("pandera"),
    }


def derive(
    sample: BaselineSample, *, fixtures_root: Path, now: datetime | None = None
) -> dict[str, object]:
    """Das ``thresholds.json``-Dokument: Schwellwerte mit Regel, Beobachtung und Herkunft.

    Wirft ``ContradictionError``, sobald ein abgeleiteter Wert einem Golden-Sollwert
    widerspricht. Bis auf ``provenance.derived_at`` ist das Ergebnis eine reine
    Funktion der Stichprobe und der Fixtures.
    """
    pack = sample.pack
    observation = observe(sample)
    sample_block: Mapping[str, Any] = observation["sample"]  # type: ignore[assignment]
    observed: Mapping[str, Any] = observation["observed"]  # type: ignore[assignment]
    considered = int(sample_block["rows_considered"])
    contradictions: list[Contradiction] = []
    identifiers = key_components(pack)
    skipped: list[dict[str, str]] = []

    fields: dict[str, dict[str, dict[str, object]]] = {}
    for name, fschema in pack.schema_.fields.items():
        seen: Mapping[str, Any] = observed["fields"][name]
        fill_rate = float(seen["fill_rate"])
        min_fill_rate = min_fill_rate_rule(fill_rate, required=fschema.required)
        if min_fill_rate > fill_rate:
            contradictions.append(
                Contradiction(
                    name,
                    f"Pflichtfeld mit beobachteter Fill-Rate {fill_rate} unter der "
                    f"Untergrenze {REQUIRED_FILL_RATE_FLOOR}",
                )
            )
        entry: dict[str, dict[str, object]] = {
            "min_fill_rate": _threshold(
                min_fill_rate,
                RULE_MIN_FILL_RATE_REQUIRED if fschema.required else RULE_MIN_FILL_RATE_OPTIONAL,
                fill_rate,
                considered,
            )
        }
        if fschema.sane_range is not None and name in identifiers:
            skipped.append({"field": name, "threshold": "sane_range", "reason": SKIP_KEY_COMPONENT})
        elif fschema.sane_range is not None and "p01" in seen:
            integer = fschema.type == "integer"
            non_negative = fschema.sane_range[0] >= 0
            low, high = sane_range_rule(
                float(seen["p01"]), float(seen["p99"]), integer=integer, non_negative=non_negative
            )
            entry["sane_range"] = _threshold(
                [_as_number(low, integer=integer), _as_number(high, integer=integer)],
                RULE_SANE_RANGE_CLAMPED if non_negative else RULE_SANE_RANGE,
                {"p01": seen["p01"], "p99": seen["p99"]},
                int(seen["filled"]),
            )
        if fschema.enum is not None:
            entry["enum"] = _threshold(
                enum_rule(fschema.enum, seen["distinct"]),
                RULE_ENUM,
                list(seen["distinct"]),
                int(seen["filled"]),
            )
        fields[name] = entry

    median_rows = float(observed["median_rows"])
    quality = {
        "min_rows_per_run": _threshold(
            min_rows_rule(median_rows, row_count_deviation=pack.quality.row_count_deviation),
            RULE_MIN_ROWS,
            _num(median_rows),
            len(sample.run_rows),
        ),
        "max_duplicate_rate": _threshold(
            max_duplicate_rate_rule(float(observed["duplicate_rate"])),
            RULE_MAX_DUPLICATE_RATE,
            observed["duplicate_rate"],
            considered,
        ),
    }

    contradictions += _golden_contradictions(fields, fixtures_root, sample.domain, sample.entity)
    if contradictions:
        raise ContradictionError(contradictions)

    stamp = (now or datetime.now(UTC)).astimezone(UTC)
    return {
        "domain": sample.domain,
        "entity": sample.entity,
        "fields": fields,
        "quality": quality,
        "provenance": {
            "source_run_ids": [str(run_id) for run_id in sample.run_ids],
            "derived_at": stamp.isoformat(timespec="seconds").replace("+00:00", "Z"),
            "pack_version": pack.version,
            # Was das Pack deklariert, die Baseline aber bewusst nicht ableitet.
            "skipped": skipped,
            "tool_versions": _tool_versions(),
            "fixture_corpus_hash": fixture_corpus_hash(fixtures_root, sample.domain, sample.entity),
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
