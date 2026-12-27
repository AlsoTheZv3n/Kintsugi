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

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kintsugi.classify.enums import HarnessOutcome
from kintsugi.harness.evidence import structural_evidence
from kintsugi.harness.mutations import Mutation, MutationKind, MutationResult
from kintsugi.harness.simulate import Assessment, assess, observe
from kintsugi.heal_protocol import HealerCapabilities

if TYPE_CHECKING:
    from collections.abc import Mapping

    from kintsugi.classify.enums import IncidentKind
    from kintsugi.classify.outcome import Severity, Signal
    from kintsugi.harness.pages import BaselineRun
    from kintsugi.packs.model import SitePack

__all__ = ["DEFAULT_SEED", "CaseResult", "CatalogError", "evaluate", "harness_pack"]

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
    for page in base.pages:
        result = entry.fn(base.pack, page, seed)
        if not isinstance(result, MutationResult):
            raise CatalogError(f"{entry.id}: DocumentMutation lieferte kein MutationResult")
        results.append(result)

    packs = {result.pack.model_dump_json() for result in results}
    if len(packs) != 1:
        raise CatalogError(f"{entry.id}: das Fall-Pack haengt von der einzelnen Seite ab")
    expected_rows = sum(item.expected.expected_row_count for item in base.golden)
    pack = harness_pack(results[0].pack, expected_rows)

    reference_obs = observe(pack, [result.baseline for result in results])
    mutated_obs = observe(pack, [result.page for result in results])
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
    classification = assessment.classification
    return CaseResult(
        mutation_id=entry.id,
        source_key=base.source_key,
        applicable=all(result.applicable for result in results),
        outcome=classification.outcome,
        incident_kinds=classification.incident_kinds,
        signals=classification.signals,
        affected_fields=tuple(affected),
        severity=_severity(classification.signals),
        status=assessment.status,
        heal_attempts=assessment.heal_attempts,
        reference_clean=_is_clean(reference),
        reference=reference,
        assessment=assessment,
        detail=dict(results[0].detail),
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
    raise CatalogError(f"{entry.id}: Art {entry.kind.value} wird noch nicht ausgewertet")
