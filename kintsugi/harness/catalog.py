"""Ein Katalog-Fall von der Fixture bis zum Outcome (E1.6).

docs/08-roadmap.md §Phase 1 DoD („Ohne Heilung ist das erwartete Ergebnis ueberall
``escalated`` beziehungsweise ``no_action``") und docs/07-test-targets.md
§Bewertung. ``evaluate`` nimmt einen Registry-Eintrag und den Basislauf einer
Quelle und liefert, was der Katalog je Fall behauptet und pruefen will: den
Outcome, die ausgeloesten Incident-Arten, die betroffenen Felder, die Alarmstufe.

Der Weg ist fuer jeden Fall derselbe und der des Runners:

1. Die Mutation bricht die Basisseiten (und stellt, wo noetig, ihre Vorbedingung
   her — dann ist der Vergleichslauf der ueber die Seiten **nach** der Vorbedingung).
2. ``observe`` faehrt den Lauf ueber beide Seitenmengen (``harness/simulate.py``).
3. ``structural_evidence`` vergleicht beide Laeufe (``harness/evidence.py``).
4. ``classify`` entscheidet — dieselbe reine Funktion wie im Runner.

Der Vergleichslauf muss sauber sein (``reference_clean``): ein Fall, dessen Basis
schon Signale wirft, misst seine Vorbedingung statt des Bruchs.

``min_rows_per_run`` wird fuer den Harness auf den Fixture-Bestand skaliert: das
books-Pack verlangt 200 Zeilen je Lauf, der Golden-Bestand hat 23 Basisseiten.
Die Schwelle prueft die Menge einer echten Quelle, nicht die des Testbestands.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import cache
from typing import TYPE_CHECKING

from kintsugi.classify.enums import HarnessOutcome
from kintsugi.harness.evidence import discovery_evidence, structural_evidence
from kintsugi.harness.fetch_replay import replay_fetch
from kintsugi.harness.mutations import Mutation, MutationKind, MutationResult, RunContext
from kintsugi.harness.mutations.discovery import discover_offline
from kintsugi.harness.pages import Page, load_site
from kintsugi.harness.simulate import NO_HISTORY, Assessment, Observation, assess, observe
from kintsugi.heal_protocol import HealerCapabilities

if TYPE_CHECKING:
    from collections.abc import Mapping

    from kintsugi.classify.enums import IncidentKind
    from kintsugi.classify.outcome import Severity, Signal
    from kintsugi.harness.pages import BaselineRun
    from kintsugi.packs.model import SitePack

__all__ = [
    "DEFAULT_SEED",
    "CaseResult",
    "CatalogError",
    "evaluate",
    "harness_pack",
    "run_context",
    "site_for",
]

DEFAULT_SEED = 1337

_SEVERITY_RANK: dict[str, int] = {"info": 0, "warn": 1, "critical": 2}


class CatalogError(Exception):
    """Ein Katalog-Fall laesst sich nicht auswerten (Programmier-, kein Testfehler)."""


@dataclass(frozen=True)
class CaseResult:
    """Das Ergebnis eines Falls ``<Mutation> x <Quelle>``."""

    mutation_id: str
    source_key: str
    applicable: bool
    outcome: HarnessOutcome
    incident_kinds: tuple[IncidentKind, ...]
    signals: tuple[Signal, ...]
    affected_fields: tuple[str, ...]
    severity: Severity | None
    status: str
    heal_attempts: int
    reference_clean: bool
    reference: Assessment
    assessment: Assessment
    detail: Mapping[str, str] = field(default_factory=dict)
    # Nur Lauf-Mutationen: das Mindestintervall des Domain-Limiters vor und nach dem
    # Lauf durch den echten Fetcher (``harness/fetch_replay.py``).
    backoff_before: float | None = None
    backoff_after: float | None = None


def harness_pack(pack: SitePack, expected_rows: int) -> SitePack:
    """Das Pack mit auf den Fixture-Bestand skalierter Mindestzeilenzahl."""
    quality = pack.quality.model_copy(update={"min_rows_per_run": max(1, expected_rows // 2)})
    return pack.model_copy(update={"quality": quality})


def _severity(signals: tuple[Signal, ...]) -> Severity | None:
    if not signals:
        return None
    return max((s.severity for s in signals), key=lambda level: _SEVERITY_RANK[level])


def _is_clean(reference: Assessment) -> bool:
    classification = reference.classification
    return classification.outcome is HarnessOutcome.no_action and not classification.signals


def _evaluate_document(
    entry: Mutation, base: BaselineRun, seed: int, capabilities: HealerCapabilities
) -> CaseResult:
    results: list[MutationResult] = []
    expected_rows = 0
    for golden in base.golden:
        result = entry.fn(base.pack, golden.page, seed)
        if not isinstance(result, MutationResult):
            raise CatalogError(f"{entry.id}: DocumentMutation lieferte kein MutationResult")
        if result.in_scope:
            results.append(result)
            expected_rows += golden.expected.expected_row_count
    if not results:
        raise CatalogError(f"{entry.id}: keine Seite von {base.source_key!r} liegt im Fall")

    packs = {result.pack.model_dump_json() for result in results}
    if len(packs) != 1:
        raise CatalogError(f"{entry.id}: das Fall-Pack haengt von der einzelnen Seite ab")
    pack = harness_pack(results[0].pack, expected_rows)

    reference_obs = observe(pack, [result.baseline for result in results])
    if entry.scope == "single_row":
        # Die Vorbedingung gilt auf jeder Seite, der Bruch nur auf der ersten.
        broken = [results[0].page, *(result.baseline for result in results[1:])]
    else:
        broken = [result.page for result in results]
    mutated_obs = observe(pack, broken)
    reference = assess(reference_obs, capabilities=capabilities)
    assessment = assess(
        mutated_obs,
        capabilities=capabilities,
        evidence=structural_evidence(reference_obs, mutated_obs),
    )

    affected: list[str] = []
    for result in results:
        for name in result.affected_fields:
            if name not in affected:
                affected.append(name)
    return _case(
        entry,
        base,
        reference,
        assessment,
        affected=tuple(affected),
        detail=results[0].detail,
        applicable=all(result.applicable for result in results),
    )


def _case(
    entry: Mutation,
    base: BaselineRun,
    reference: Assessment,
    assessment: Assessment,
    *,
    affected: tuple[str, ...],
    detail: Mapping[str, str],
    applicable: bool = True,
    backoff: tuple[float, float] | None = None,
) -> CaseResult:
    classification = assessment.classification
    return CaseResult(
        mutation_id=entry.id,
        source_key=base.source_key,
        applicable=applicable,
        outcome=classification.outcome,
        incident_kinds=classification.incident_kinds,
        signals=classification.signals,
        affected_fields=affected,
        severity=_severity(classification.signals),
        status=assessment.status,
        heal_attempts=assessment.heal_attempts,
        reference_clean=_is_clean(reference),
        reference=reference,
        assessment=assessment,
        detail=dict(detail),
        backoff_before=None if backoff is None else backoff[0],
        backoff_after=None if backoff is None else backoff[1],
    )


def _signal_fields(assessment: Assessment) -> tuple[str, ...]:
    """Die Felder, an denen die Signale des Falls haengen (in Signal-Reihenfolge)."""
    out: list[str] = []
    for signal in assessment.classification.signals:
        if signal.field is not None and signal.field not in out:
            out.append(signal.field)
    return tuple(out)


@cache
def site_for(source_key: str) -> dict[str, Page]:
    """Die Site einer Quelle — einmal je Prozess gelesen (der Bestand ist unveraenderlich)."""
    return load_site(source_key)


def _fetch(site: Mapping[str, Page], urls: list[str]) -> list[Page]:
    """Die Seiten zu den entdeckten URLs; was die Site nicht kennt, ist ein 404."""
    return [site.get(url) or Page(url=url, body=b"", http_status=404) for url in urls]


def _served(observation: Observation) -> int:
    return sum(1 for outcome in observation.outcomes if outcome.page.http_status == 200)


def _evaluate_discovery(
    entry: Mutation, base: BaselineRun, seed: int, capabilities: HealerCapabilities
) -> CaseResult:
    site = site_for(base.source_key)
    mutated_site = entry.fn(base.pack, site, seed)
    if not isinstance(mutated_site, dict):
        raise CatalogError(f"{entry.id}: DiscoveryMutation lieferte keine Site-Abbildung")

    reference_urls = discover_offline(base.pack, site)
    mutated_urls = discover_offline(base.pack, mutated_site)
    reference_raw = observe(base.pack, _fetch(site, reference_urls))
    pack = harness_pack(base.pack, len(reference_raw.records))
    reference_obs = replace(reference_raw, pack=pack)  # nur die Mindestzeilenzahl aendert sich
    mutated_obs = observe(pack, _fetch(mutated_site, mutated_urls))

    reference = assess(reference_obs, capabilities=capabilities)
    assessment = assess(
        mutated_obs,
        capabilities=capabilities,
        evidence=discovery_evidence(_served(reference_obs), _served(mutated_obs)),
    )
    detail = {
        "urls_before": str(len(reference_urls)),
        "urls_after": str(len(mutated_urls)),
        "pages_after": str(_served(mutated_obs)),
    }
    return _case(entry, base, reference, assessment, affected=(), detail=detail)


def run_context(base: BaselineRun) -> RunContext:
    """Der ungebrochene Lauf einer Quelle, wie ihn eine ``RunMutation`` hereinbekommt."""
    rows = tuple(item.expected.expected_row_count for item in base.golden)
    return RunContext(
        pack=harness_pack(base.pack, sum(rows)), pages=base.pages, history=NO_HISTORY, rows=rows
    )


def _evaluate_run(
    entry: Mutation, base: BaselineRun, seed: int, capabilities: HealerCapabilities
) -> CaseResult:
    context = run_context(base)
    mutated = entry.fn(context, seed)
    if not isinstance(mutated, RunContext):
        raise CatalogError(f"{entry.id}: RunMutation lieferte keinen RunContext")

    # Die Mutation sagt, was die Quelle antwortet; was der Lauf davon sieht,
    # entscheidet der echte Fetcher (Retry-After, Abkuehlung, 5xx-Wiederholung).
    replay = replay_fetch(mutated.pack, mutated.pages)
    reference_pages = context.pages if mutated.baseline is None else mutated.baseline
    reference_obs = observe(mutated.pack, reference_pages, history=mutated.history)
    mutated_obs = observe(mutated.pack, replay.pages, history=mutated.history)
    reference = assess(reference_obs, capabilities=capabilities)
    assessment = assess(
        mutated_obs,
        capabilities=capabilities,
        evidence=structural_evidence(reference_obs, mutated_obs),
    )
    return _case(
        entry,
        base,
        reference,
        assessment,
        affected=_signal_fields(assessment),
        detail=mutated.detail,
        backoff=(replay.backoff_before, replay.backoff_after),
    )


def evaluate(
    entry: Mutation,
    base: BaselineRun,
    *,
    seed: int = DEFAULT_SEED,
    capabilities: HealerCapabilities = HealerCapabilities.NONE,
) -> CaseResult:
    """Wertet einen Katalog-Fall aus. ``capabilities`` ist in Phase 1 immer ``NONE``."""
    if base.source_key not in entry.applies_to:
        raise CatalogError(f"{entry.id} ist fuer {base.source_key!r} nicht deklariert")
    if entry.kind is MutationKind.DocumentMutation:
        return _evaluate_document(entry, base, seed, capabilities)
    if entry.kind is MutationKind.DiscoveryMutation:
        return _evaluate_discovery(entry, base, seed, capabilities)
    return _evaluate_run(entry, base, seed, capabilities)
