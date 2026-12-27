"""Der Mutations-Katalog: Registry, ``@mutation``-Decorator, drei Dispatch-Arten (I1.6.1).

docs/07-test-targets.md §Mutationskatalog und §Umsetzung. Zweiundzwanzig
Bruchszenarien (M01-M16 plus N01-N06) werden **an einem geparsten selectolax-Baum**
gebrochen, nie per Regex, mit festem Seed fuer Reproduzierbarkeit. Diese Datei ist
das Fundament, in das jedes andere Epic-Issue einsteckt; die Mutations-**Koerper**
stehen in den Untermodulen (``document``, ``discovery``, ``redesign``, ``negative``,
``run_level``).

Drei Arten, weil vier Eintraege keine Baum-Edits sind (docs/07): ``DocumentMutation``
``(pack, page, seed) -> MutationResult``, ``DiscoveryMutation`` ``(pack, site, seed)
-> site`` (M10, auf dem, was die Quelle unter welcher URL ausliefert) und
``RunMutation`` ``(RunContext, seed) -> RunContext`` (M11, N04-N06, auf
Fetch-Ausgaengen und Lauf-Historie).

Eine ``DocumentMutation`` bekommt das **Pack** mit herein, weil ihre Ziele aus dessen
eigenen Lokatoren stammen (I1.6.2), und liefert neben der gebrochenen Seite das
betroffene Feld, die erwarteten Signalarten und — wo sie ihre Vorbedingung selbst
herstellt — das Pack und die Seite **nach** der Vorbedingung (``MutationResult``).

**Zwei Erwartungsspalten**, weil Phase 1 keinen Heiler hat (docs/08 DoD):
``expect_without_healer`` ist ueberall ``escalated`` (M01-M16) oder ``no_action``
(N01-N06); ``expect_with_healer`` traegt das docs/07-Ziel (``auto_healed`` M01-M12,
``escalated`` M13-M16, ``no_action`` N01-N06).

Die Quellen-Keys sind **slash-frei** (``books`` etc., nie die URL — F4/F5, siehe
``harness/sources.py``); ``webscraper.io`` taucht nirgends auf (robots verbietet es).
Determinismus wird gegen die **round-trip-Basislinie** (``parse -> serialise`` der
unmutierten Fixture) verglichen, weil selectolax das Markup normalisiert.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Literal

from selectolax.lexbor import LexborHTMLParser

from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.harness.sources import PHASE1_SOURCES

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from kintsugi.harness.mutations.carriers import Target
    from kintsugi.harness.pages import Page
    from kintsugi.packs.model import SitePack
    from kintsugi.quality.history import HistoryStats

__all__ = [
    "ALL_SOURCES",
    "VALID_IDS",
    "Mutation",
    "MutationKind",
    "MutationRegistryError",
    "MutationResult",
    "RunContext",
    "mutation",
    "registry",
    "round_trip",
]

# Slash-freie Quellen-Keys aus der Phase-1-Registry (kein webscraper.io, F4).
ALL_SOURCES: frozenset[str] = frozenset(PHASE1_SOURCES)

# Genau die 22 Katalog-ids: M01-M16 plus N01-N06.
VALID_IDS: tuple[str, ...] = tuple(f"M{i:02d}" for i in range(1, 17)) + tuple(
    f"N{i:02d}" for i in range(1, 7)
)


Scope = Literal["every_page", "single_row"]


class MutationKind(Enum):
    """Die drei Dispatch-Arten (docs/07 §Umsetzung)."""

    DocumentMutation = "DocumentMutation"  # (HTMLParser, seed) -> HTMLParser
    DiscoveryMutation = "DiscoveryMutation"  # auf der URL-Menge (M10)
    RunMutation = "RunMutation"  # auf Fetch-Ausgaengen/Historie (M11, N04-N06)


class MutationRegistryError(Exception):
    """Doppelte oder unbekannte Mutations-id — ein Katalog-Fehler zur Importzeit."""


@dataclass(frozen=True)
class MutationResult:
    """Was eine ``DocumentMutation`` an **einer** Seite angerichtet hat.

    ``page`` ist die gebrochene Seite. ``pack`` und ``baseline`` sind Pack und Seite
    **nach** der Vorbedingung, vor dem Bruch: die meisten Mutationen lassen beide
    unveraendert, M02 aber stellt erst her, was es danach bricht (eine Hash-Klasse,
    die das Pack adressiert), und M16 deklariert auf Quellen ohne Enum-Feld erst das
    Enum, das es dann verletzt. Der Fall wird gegen ``pack`` gewertet, und
    ``(pack, baseline)`` muss ein sauberer Lauf sein — sonst misst der Fall seine
    eigene Vorbedingung statt des Bruchs.
    """

    page: Page
    pack: SitePack
    baseline: Page
    target: Target | None
    affected_fields: tuple[str, ...]
    expected_signals: tuple[IncidentKind, ...]
    applicable: bool = True
    # False: die Mutation deckt diese Seite nicht ab (M12 hat nur fuer einzelne
    # Fixtures ein handgeschriebenes Gegenstueck). Solche Seiten fallen aus dem Lauf
    # des Falls — aus dem Vergleichslauf wie aus dem gebrochenen.
    in_scope: bool = True
    detail: Mapping[str, str] = field(default_factory=dict)

    @property
    def html(self) -> str:
        """Der gebrochene Koerper als Text (Determinismus-Vergleich)."""
        return self.page.text


@dataclass(frozen=True)
class RunContext:
    """Was eine ``RunMutation`` sieht und zurueckgibt: ein ganzer Lauf.

    Die Fetch-Ausgaenge aller Seiten (Status, Header, Koerper) und die
    Lauf-Historie, gegen die das Profil gemessen wird. Die Historie ist ein
    hereingereichtes ``HistoryStats``-Literal, kein Datenbank-Lesen — der Katalog
    laeuft hinter einem Socket-Riegel und oeffnet nie eine Verbindung.

    ``rows`` ist die Soll-Zeilenzahl je Seite (aus ``expected.json``, in der
    Reihenfolge von ``pages``): N06 baut daraus den Median, gegen den der Lauf
    „weniger" liefert. ``baseline`` sind die Seiten des Vergleichslaufs, wenn die
    Mutation die Seitenmenge selbst zuschneidet (N05 nimmt zwanzig der Basisseiten,
    damit 30 % exakt aufgeht); ``None`` heisst: die Seiten, die hereinkamen.
    """

    pack: SitePack
    pages: tuple[Page, ...]
    history: HistoryStats
    detail: Mapping[str, str] = field(default_factory=dict)
    rows: tuple[int, ...] = ()
    baseline: tuple[Page, ...] | None = None


@dataclass(frozen=True)
class Mutation:
    """Ein Katalog-Eintrag: die id, ihre Art, beide Erwartungen und der Bruch.

    ``expected_signals`` ist die Menge der Incident-Arten, die der Fall ausloesen
    **darf**; mindestens eine davon muss feuern, keine andere darf. Welche Art je
    Quelle genau feuert, haelt ``tests/mutations/applicability_matrix.json`` fest.
    Leer ist sie nur bei einem Negativfall, der gar nichts ausloesen darf (N03).
    ``variants`` benennt die Teil-Mutationen eines mehrteiligen Eintrags (M08),
    ``known_gap`` den Grund, aus dem ein Eintrag bewusst (noch) nicht geheilt wird.
    """

    id: str
    kind: MutationKind
    expect_without_healer: HarnessOutcome
    expect_with_healer: HarnessOutcome
    applies_to: frozenset[str]
    expected_signals: tuple[IncidentKind, ...]
    fn: Callable[..., object]
    variants: tuple[str, ...] = ()
    known_gap: str | None = None
    # ``single_row``: der Bruch trifft genau eine Zeile des Laufs (M16, „ein einziger
    # Wert ausserhalb der Deklaration"); die Vorbedingung gilt trotzdem fuer jede Seite.
    scope: Scope = "every_page"


_REGISTRY: dict[str, Mutation] = {}


def _register(entry: Mutation) -> None:
    if entry.id not in VALID_IDS:
        raise MutationRegistryError(f"unbekannte Mutations-id: {entry.id!r}")
    # Leer darf die Menge nur bei einem Negativfall sein, der gar nichts ausloesen
    # soll (N03): ein Bruch ohne erwartetes Signal waere ein Katalog-Fehler.
    if not entry.expected_signals and entry.expect_without_healer is not HarnessOutcome.no_action:
        raise MutationRegistryError(f"{entry.id}: expected_signals darf nicht leer sein")
    if entry.id in _REGISTRY:
        raise MutationRegistryError(f"doppelte Mutations-id: {entry.id!r}")
    if not entry.applies_to <= ALL_SOURCES:
        raise MutationRegistryError(f"{entry.id}: applies_to ausserhalb der Quellen-Keys")
    _REGISTRY[entry.id] = entry


def mutation(
    *,
    id: str,
    kind: MutationKind,
    expect_without_healer: HarnessOutcome,
    expect_with_healer: HarnessOutcome,
    applies_to: frozenset[str],
    expected_signals: tuple[IncidentKind, ...],
    variants: tuple[str, ...] = (),
    known_gap: str | None = None,
    scope: Scope = "every_page",
) -> Callable[[Callable[..., object]], Callable[..., object]]:
    """Registriert die dekorierte Funktion als Katalog-Eintrag (docs/07 §Umsetzung)."""

    def decorator(fn: Callable[..., object]) -> Callable[..., object]:
        _register(
            Mutation(
                id=id,
                kind=kind,
                expect_without_healer=expect_without_healer,
                expect_with_healer=expect_with_healer,
                applies_to=applies_to,
                expected_signals=expected_signals,
                fn=fn,
                variants=variants,
                known_gap=known_gap,
                scope=scope,
            )
        )
        return fn

    return decorator


class _Registry:
    """Nur-Lese-Sicht auf den Katalog."""

    def ids(self) -> list[str]:
        return sorted(_REGISTRY)

    def get(self, id: str) -> Mutation:
        return _REGISTRY[id]

    def all(self) -> list[Mutation]:
        return [_REGISTRY[i] for i in self.ids()]

    def of_kind(self, kind: MutationKind) -> list[Mutation]:
        return [m for m in self.all() if m.kind is kind]


registry = _Registry()


def round_trip(html: str) -> str:
    """``parse -> serialise`` — die Determinismus-Basislinie (selectolax normalisiert)."""
    return LexborHTMLParser(html).html or ""


# Submodule fuer den Registrierungs-Seiteneffekt importieren (nach dem Kern, damit
# ``from kintsugi.harness.mutations import mutation`` in ihnen aufloest).
from kintsugi.harness.mutations import discovery as discovery  # noqa: E402
from kintsugi.harness.mutations import document as document  # noqa: E402
from kintsugi.harness.mutations import negative as negative  # noqa: E402
from kintsugi.harness.mutations import redesign as redesign  # noqa: E402
from kintsugi.harness.mutations import run_level as run_level  # noqa: E402
