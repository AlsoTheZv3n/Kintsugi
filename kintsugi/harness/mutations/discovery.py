"""DiscoveryMutation-Stub: greift an der URL-Menge an, nicht am Baum (I1.6.1).

M10 (Paginierungsschema geaendert) ist kein Baum-Edit — deshalb eine eigene Art.
Deterministischer Identitaets-Stub; der Bruch kommt in #111.
"""

from __future__ import annotations

from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.harness.mutations import ALL_SOURCES, MutationKind, mutation


@mutation(
    id="M10",
    kind=MutationKind.DiscoveryMutation,
    expect_without_healer=HarnessOutcome.escalated,
    expect_with_healer=HarnessOutcome.auto_healed,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.row_count_anomaly,),
)
def m10_change_pagination(urls: list[str], seed: int) -> list[str]:
    """M10: Paginierungsschema geaendert (`?page=2` -> `?cursor=abc`). Impl #111."""
    return urls
