"""Die Bewertungstabelle des Mutations-Harness (I1.6.8).

docs/07-test-targets.md §Bewertung und docs/08-roadmap.md §Phase 1 DoD („Die
Bewertungstabelle wird ausgegeben"). Drei Raten und die volle Matrix
``Mutation x Quelle``::

    Heilungsrate     n/12  echte Brüche automatisch behoben   (M01-M12)
    Eskalationsrate  n/4   fachliche Änderungen erkannt       (M13-M16)
    Fehlalarmrate    n/6   Negativfälle fälschlich behandelt  (N01-N06)

**Keine Zahl ist getippt.** Die Nenner kommen aus der Registry
(``expect_with_healer`` teilt den Katalog in Brueche, fachliche Aenderungen und
Negativfaelle), die Zaehler aus den ausgewerteten Faellen. Wer den Katalog aendert,
aendert den Bericht — ohne eine Zeile Prosa anzufassen. ``reports/harness.md`` ist
eine reine Funktion von ``reports/harness.json`` (``render_markdown``), also kann
auch dort keine Zahl von Hand stehen.

Die Spalte ``reason`` trennt, was im Outcome gleich aussieht: ``no_healer`` (ein
Bruch, der eskaliert, weil Phase 1 keinen Heiler hat) von ``business_change`` (eine
fachliche Aenderung, die immer eskaliert). In Phase 1 lautet die erwartete Zeile
``Heilungsrate 0/12``, alle zwoelf mit ``no_healer``.

Der eine benannte ``known_gap`` ist **M12** (vollstaendiges Redesign): docs/07
veroeffentlicht „Heilungsrate 11/12" bei zwoelf Faellen und sagt nicht, welcher
zugestanden ist. Er steht in ``known_gaps`` — mit Begruendung, aus der Registry.

Dieses Modul traegt auch die pytest-Seite: ``record_case`` sammelt, was die 66 Faelle
ausgewertet haben, ``pytest_terminal_summary`` gibt die Tabelle aus und schreibt die
Berichte. pytest selbst wird hier nicht importiert — die CLI
(``kintsugi harness report``) laeuft ohne Test-Abhaengigkeit.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol
from weakref import WeakKeyDictionary

from pydantic import BaseModel, ConfigDict

from kintsugi.classify.enums import HarnessOutcome
from kintsugi.heal_protocol import HealerCapabilities

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from kintsugi.harness.catalog import CaseResult
    from kintsugi.harness.mutations import Mutation

__all__ = [
    "HarnessReport",
    "KnownGap",
    "MatrixRow",
    "Rate",
    "build_report",
    "evaluate_catalog",
    "pytest_terminal_summary",
    "record_case",
    "render_markdown",
    "render_terminal",
    "set_report_dir",
    "write_reports",
]

Group = Literal["break", "business_change", "negative"]
Reason = Literal[
    "no_healer",  # Bruch, eskaliert: es gibt (noch) keinen Heiler
    "healed",  # Bruch, automatisch behoben
    "known_gap",  # Bruch, trotz Heiler nicht behoben — benannt und zugestanden
    "business_change",  # fachliche Aenderung, eskaliert immer
    "not_a_break",  # Negativfall, zu Recht nicht behandelt
    "deviation",  # weicht vom deklarierten Outcome ab: der Build scheitert
]

JSON_NAME = "harness.json"
MARKDOWN_NAME = "harness.md"

_GROUP_OF: dict[HarnessOutcome, Group] = {
    HarnessOutcome.auto_healed: "break",
    HarnessOutcome.escalated: "business_change",
    HarnessOutcome.no_action: "negative",
}

# Kennzahl -> (Name, Bedeutung). Der Wortlaut ist der aus docs/07 §Bewertung.
_RATES: dict[Group, tuple[str, str]] = {
    "break": ("Heilungsrate", "echte Brüche automatisch behoben"),
    "business_change": ("Eskalationsrate", "fachliche Änderungen erkannt"),
    "negative": ("Fehlalarmrate", "Negativfälle fälschlich behandelt"),
}


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Rate(_Model):
    """Ein Bruch ``n/of``. ``of`` kommt aus der Registry, ``n`` aus den Faellen."""

    n: int
    of: int


class MatrixRow(_Model):
    """Ein Fall der Matrix ``Mutation x Quelle``."""

    source: str
    mutation_id: str
    group: Group
    outcome: str
    expected: str
    reason: Reason
    signal_kinds: tuple[str, ...]
    severity: str | None


class KnownGap(_Model):
    """Ein Bruch, der bewusst (noch) nicht geheilt wird — mit Begruendung."""

    id: str
    rationale: str


class HarnessReport(_Model):
    """``reports/harness.json``."""

    healing_rate: Rate
    escalation_rate: Rate
    false_alarm_rate: Rate
    matrix: tuple[MatrixRow, ...]
    known_gaps: tuple[KnownGap, ...]

    @property
    def deviations(self) -> tuple[MatrixRow, ...]:
        """Die Faelle, die vom deklarierten Outcome abweichen."""
        return tuple(row for row in self.matrix if row.reason == "deviation")


# --- Bericht bauen --------------------------------------------------------------------


def _declared(entry: Mutation, capabilities: HealerCapabilities) -> HarnessOutcome:
    if capabilities is HealerCapabilities.NONE:
        return entry.expect_without_healer
    return entry.expect_with_healer


def _reason(entry: Mutation, outcome: HarnessOutcome, capabilities: HealerCapabilities) -> Reason:
    group = _GROUP_OF[entry.expect_with_healer]
    if outcome is not _declared(entry, capabilities):
        # Der eine zugestandene Fall: ein Heiler ist da und heilt ihn trotzdem nicht.
        gap = entry.known_gap is not None and capabilities is not HealerCapabilities.NONE
        if gap and group == "break" and outcome is HarnessOutcome.escalated:
            return "known_gap"
        return "deviation"
    if group == "business_change":
        return "business_change"
    if group == "negative":
        return "not_a_break"
    return "healed" if outcome is HarnessOutcome.auto_healed else "no_healer"


def _source_order() -> dict[str, int]:
    from kintsugi.harness.sources import PHASE1_SOURCES

    return {key: index for index, key in enumerate(PHASE1_SOURCES)}


def build_report(
    cases: Iterable[CaseResult],
    *,
    capabilities: HealerCapabilities = HealerCapabilities.NONE,
    entries: Sequence[Mutation] | None = None,
) -> HarnessReport:
    """Die Bewertung aus ausgewerteten Faellen; die Nenner kommen aus der Registry."""
    if entries is None:
        from kintsugi.harness.mutations import registry

        entries = registry.all()
    by_id = {entry.id: entry for entry in entries}
    order = _source_order()

    rows: list[MatrixRow] = []
    for case in sorted(cases, key=lambda c: (c.mutation_id, order.get(c.source_key, 99))):
        entry = by_id[case.mutation_id]
        rows.append(
            MatrixRow(
                source=case.source_key,
                mutation_id=case.mutation_id,
                group=_GROUP_OF[entry.expect_with_healer],
                outcome=case.outcome.value,
                expected=_declared(entry, capabilities).value,
                reason=_reason(entry, case.outcome, capabilities),
                signal_kinds=tuple(kind.value for kind in case.incident_kinds),
                severity=case.severity,
            )
        )

    def outcomes_of(entry: Mutation) -> list[str]:
        return [row.outcome for row in rows if row.mutation_id == entry.id]

    def members(group: Group) -> list[Mutation]:
        return [entry for entry in entries if _GROUP_OF[entry.expect_with_healer] == group]

    def all_are(entry: Mutation, outcome: HarnessOutcome) -> bool:
        seen = outcomes_of(entry)
        return bool(seen) and all(value == outcome.value for value in seen)

    breaks, changes, negatives = members("break"), members("business_change"), members("negative")
    return HarnessReport(
        healing_rate=Rate(
            n=sum(1 for entry in breaks if all_are(entry, HarnessOutcome.auto_healed)),
            of=len(breaks),
        ),
        escalation_rate=Rate(
            n=sum(1 for entry in changes if all_are(entry, HarnessOutcome.escalated)),
            of=len(changes),
        ),
        # Ein Fehlalarm ist ein Negativfall, der in irgendeiner Quelle behandelt wurde.
        false_alarm_rate=Rate(
            n=sum(
                1
                for entry in negatives
                if any(value != HarnessOutcome.no_action.value for value in outcomes_of(entry))
            ),
            of=len(negatives),
        ),
        matrix=tuple(rows),
        known_gaps=tuple(
            KnownGap(id=entry.id, rationale=entry.known_gap)
            for entry in entries
            if entry.known_gap is not None
        ),
    )


def evaluate_catalog(*, seed: int | None = None) -> list[CaseResult]:
    """Wertet jeden deklarierten Fall aus (ohne pytest; fuer die CLI)."""
    from kintsugi.harness.catalog import DEFAULT_SEED, evaluate
    from kintsugi.harness.mutations import registry
    from kintsugi.harness.pages import load_baseline
    from kintsugi.harness.sources import PHASE1_SOURCES

    bases = {key: load_baseline(key) for key in PHASE1_SOURCES}
    chosen = DEFAULT_SEED if seed is None else seed
    return [
        evaluate(entry, bases[key], seed=chosen)
        for entry in registry.all()
        for key in PHASE1_SOURCES
        if key in entry.applies_to
    ]


# --- Darstellen -----------------------------------------------------------------------

_ID = re.compile(r"^([A-Z]+)(\d+)$")


def _span(ids: Iterable[str]) -> str:
    """``M01, M02, M03, M07`` -> ``M01-M03, M07`` (aus den ids, nie getippt)."""
    runs: list[list[str]] = []
    previous: tuple[str, int] | None = None
    for mutation_id in sorted(set(ids)):
        match = _ID.match(mutation_id)
        current = (match.group(1), int(match.group(2))) if match else (mutation_id, -1)
        if previous is not None and current == (previous[0], previous[1] + 1):
            runs[-1].append(mutation_id)
        else:
            runs.append([mutation_id])
        previous = current
    return ", ".join(run[0] if len(run) == 1 else f"{run[0]}-{run[-1]}" for run in runs)


def _coerce(report: HarnessReport | Mapping[str, object]) -> HarnessReport:
    if isinstance(report, HarnessReport):
        return report
    return HarnessReport.model_validate(report)


def _rate_rows(report: HarnessReport) -> list[tuple[str, str, str, str]]:
    """Je Kennzahl: Name, ``n/of``, Bedeutung, Spanne der Mutations-ids."""
    rates: dict[Group, Rate] = {
        "break": report.healing_rate,
        "business_change": report.escalation_rate,
        "negative": report.false_alarm_rate,
    }
    out: list[tuple[str, str, str, str]] = []
    for group, (name, meaning) in _RATES.items():
        ids = [row.mutation_id for row in report.matrix if row.group == group]
        out.append((name, f"{rates[group].n}/{rates[group].of}", meaning, _span(ids)))
    return out


def render_terminal(report: HarnessReport | Mapping[str, object]) -> list[str]:
    """Die drei Raten und die Matrix als Zeilen fuer das Terminal."""
    report = _coerce(report)
    lines = [
        f"{name:<16} {value:<5} {meaning:<34} ({span})"
        for name, value, meaning, span in _rate_rows(report)
    ]
    lines.append("")
    source_width = max([len("Quelle"), *(len(row.source) for row in report.matrix)])
    header = (
        f"{'Mutation':<8}  {'Quelle':<{source_width}}  {'Outcome':<11}  "
        f"{'Erwartet':<11}  {'Grund':<15}  Signale"
    )
    lines.append(header)
    for row in report.matrix:
        lines.append(
            f"{row.mutation_id:<8}  {row.source:<{source_width}}  {row.outcome:<11}  "
            f"{row.expected:<11}  {row.reason:<15}  {', '.join(row.signal_kinds) or '-'}"
        )
    for gap in report.known_gaps:
        lines.extend(["", f"Bekannte Lücke {gap.id}: {gap.rationale}"])
    return lines


def render_markdown(report: HarnessReport | Mapping[str, object]) -> str:
    """``reports/harness.md`` — eine reine Funktion des JSON-Berichts."""
    report = _coerce(report)
    lines = [
        "# Mutations-Harness: Bewertung",
        "",
        "Erzeugt aus `reports/harness.json`. Keine Zahl hier ist von Hand geschrieben.",
        "",
        "| Kennzahl | Wert | Bedeutung | Fälle |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {name} | {value} | {meaning} | {span} |"
        for name, value, meaning, span in _rate_rows(report)
    ]
    lines += ["", "## Bekannte Lücken", ""]
    lines += [f"- **{gap.id}** — {gap.rationale}" for gap in report.known_gaps] or ["Keine."]
    lines += [
        "",
        f"## Matrix ({len(report.matrix)} Fälle)",
        "",
        "| Mutation | Quelle | Outcome | Erwartet | Grund | Signale | Stufe |",
        "|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {row.mutation_id} | {row.source} | {row.outcome} | {row.expected} | {row.reason} "
        f"| {', '.join(row.signal_kinds) or '-'} | {row.severity or '-'} |"
        for row in report.matrix
    ]
    return "\n".join(lines) + "\n"


def write_reports(report: HarnessReport, directory: Path) -> tuple[Path, Path]:
    """Schreibt ``harness.json`` und daraus ``harness.md`` (LF, UTF-8, byte-stabil)."""
    directory.mkdir(parents=True, exist_ok=True)
    json_text = report.model_dump_json(indent=2) + "\n"
    json_path, markdown_path = directory / JSON_NAME, directory / MARKDOWN_NAME
    json_path.write_bytes(json_text.encode("utf-8"))
    # Das Markdown entsteht aus dem, was auf der Platte steht — nicht aus dem Objekt.
    markdown_path.write_bytes(render_markdown(json.loads(json_text)).encode("utf-8"))
    return json_path, markdown_path


# --- pytest-Seite ---------------------------------------------------------------------


class _Config(Protocol):
    @property
    def rootpath(self) -> Path: ...


class _Reporter(Protocol):
    def section(self, title: str, sep: str = ..., **markup: bool) -> None: ...

    def write_line(self, line: str, **markup: bool) -> None: ...


@dataclass
class _Session:
    """Was eine pytest-Session fuer den Bericht gesammelt hat."""

    cases: dict[str, CaseResult] = field(default_factory=dict)
    directory: Path | None = None
    directory_set: bool = False


# Je Session (``Config``) ein eigener Stand: ein im selben Prozess gestarteter zweiter
# Lauf — die Meta-Tests tun das mit gestubbtem ``classify`` — darf den Bericht des
# aeusseren weder fuellen noch ueberschreiben.
_SESSIONS: WeakKeyDictionary[object, _Session] = WeakKeyDictionary()


def _session(config: object) -> _Session:
    session = _SESSIONS.get(config)
    if session is None:
        session = _SESSIONS[config] = _Session()
    return session


def record_case(config: object, case: CaseResult) -> None:
    """Merkt einen ausgewerteten Fall fuer die Bewertungstabelle dieser Session."""
    _session(config).cases[f"{case.mutation_id}-{case.source_key}"] = case


def set_report_dir(config: object, directory: Path | None) -> None:
    """Wohin diese Session schreibt; ``None`` schaltet Ausgabe und Schreiben ab."""
    session = _session(config)
    session.directory, session.directory_set = directory, True


def _declared_case_ids() -> set[str]:
    from kintsugi.harness.mutations import registry

    return {f"{entry.id}-{key}" for entry in registry.all() for key in entry.applies_to}


def _shown(path: Path, root: Path) -> str:
    """Der Pfad relativ zum Projekt, wenn er darin liegt (kuerzer, plattformgleich)."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def pytest_terminal_summary(terminalreporter: _Reporter, exitstatus: int, config: _Config) -> None:
    """Gibt die Bewertungstabelle aus und schreibt ``reports/harness.{json,md}``.

    Nur wenn der Katalog in dieser Session **vollstaendig** gelaufen ist: aus einem
    Teil-Lauf (``-k M03``) entstuende ein Bericht mit falschen Raten.
    """
    del exitstatus
    session = _SESSIONS.get(config)
    if session is None or not session.cases:
        return
    if session.directory_set and session.directory is None:
        return
    declared = _declared_case_ids()
    terminalreporter.section("Bewertungstabelle (Mutations-Harness)")
    missing = declared - set(session.cases)
    if missing:
        terminalreporter.write_line(
            f"{len(session.cases)} von {len(declared)} Fällen gelaufen — "
            "kein Bericht geschrieben (dafür den ganzen Katalog laufen lassen)."
        )
        return
    report = build_report(session.cases.values())
    for line in render_terminal(report):
        terminalreporter.write_line(line)
    directory = session.directory if session.directory_set else config.rootpath / "reports"
    assert directory is not None
    json_path, markdown_path = write_reports(report, directory)
    terminalreporter.write_line("")
    terminalreporter.write_line(
        f"Berichte: {_shown(json_path, config.rootpath)} · {_shown(markdown_path, config.rootpath)}"
    )
    if report.deviations:
        terminalreporter.write_line(
            f"{len(report.deviations)} Fall/Fälle weichen vom deklarierten Outcome ab.", red=True
        )
