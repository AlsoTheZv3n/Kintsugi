"""RunMutation-Stubs: greifen an Fetch-Ausgaengen und Lauf-Historie an (I1.6.1).

M11 (Umstellung auf Client-Rendering) und die Lauf-Negativfaelle N04-N06 sind keine
Baum-Edits. Deterministische Identitaets-Stubs; die Bruecke liefern #111 (M11) und
#115 (N04-N06). Das ``context``-Objekt (Fetch-Ausgaenge/Historie) formt #115.
"""

from __future__ import annotations

from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.harness.mutations import ALL_SOURCES, MutationKind, mutation

_RUN = MutationKind.RunMutation
_ESC = HarnessOutcome.escalated
_HEAL = HarnessOutcome.auto_healed
_NONE = HarnessOutcome.no_action


@mutation(
    id="M11",
    kind=_RUN,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def m11_client_rendering(context: object, seed: int) -> object:
    """M11: Umstellung auf Client-Rendering, HTML leer (Fetch-Strategie-Wechsel). Impl #111."""
    return context


@mutation(
    id="N04",
    kind=_RUN,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.rate_limited,),
)
def n04_rate_limited(context: object, seed: int) -> object:
    """N04: 429 vom Rate Limiter (Bruch vermuten statt Backoff erhoehen). Impl #115."""
    return context


@mutation(
    id="N05",
    kind=_RUN,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def n05_partial_outage(context: object, seed: int) -> object:
    """N05: Teilausfall, 30 % der Seiten leer (keine Gesamtreparatur). Impl #115."""
    return context


@mutation(
    id="N06",
    kind=_RUN,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.row_count_anomaly,),
)
def n06_seasonal_fewer_rows(context: object, seed: int) -> object:
    """N06: Quelle liefert legitim weniger Zeilen (Saison). Impl #115."""
    return context
