"""Strukturbelege aus dem Vergleich von Basis- und mutiertem Lauf (E1.6).

docs/04-self-healing.md §Ausloeser und §„Was niemals automatisch geheilt wird",
docs/07-test-targets.md §Mutationskatalog. Das Qualitaetsprofil sieht einen Lauf
fuer sich; vier Bruchbilder des Katalogs sind so nicht zu unterscheiden oder gar
nicht zu sehen. Der Harness kennt aber die **Basis** — denselben Lauf ueber die
ungebrochenen Seiten — und leitet aus dem Vergleich vier Belege ab, die er an
``classify`` weiterreicht:

``fill_rate_below_baseline`` (-> ``fill_rate_drop``)
    Ein Feld faellt unter sein Basisniveau, ohne dass sein ``min_fill_rate`` reisst.
    Solange ein Pack ``thresholds_source: provisional`` traegt, steht ``min_fill_rate``
    bei optionalen Feldern auf 0.0 und der deklarative Detektor ist blind. Das ist die
    docs/04-Gate-Regel „optionale Felder mindestens auf altem Niveau", als Signal.

``value_drift`` (-> ``range_violation``)
    Ein Feld ist gefuellt, traegt aber einen anderen Wert als in der Basis — der
    stille Formatwechsel (M08) und der Geschwistertausch (M04). Kein Fill-Rate-Signal
    kann das sehen, nur der Vergleich mit dem bekannten Soll.

``field_removed`` (-> ``field_removed``)
    Der Lokator eines Felds trifft nichts mehr **und** das Dokument hat nur Inhalt
    verloren, keinen gewonnen (M13). Wandert der Wert nur (M01-M09), taucht er als
    neues Blatt wieder auf — dann ist es ein Selektorbruch, kein entferntes Feld.

``undeclared_content`` (-> ``schema_change``)
    Auf jeder Seite ist ein neues, inhaltstragendes Blatt erschienen, nichts ging
    verloren und kein Feld leidet (M14): die Quelle fuehrt etwas, das der Vertrag
    nicht kennt.

Die letzten beiden sind ein bewusst grober DOM-/Nutzlast-Diff ueber Blaetter
(``carriers.leaves``). Der echte DOM-Diff mit Teilbaum-Eingrenzung ist Phase 4; hier
genuegt, was der Katalog braucht, und nichts davon laeuft im Runner.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from typing import TYPE_CHECKING

from kintsugi.classify.enums import IncidentKind
from kintsugi.classify.outcome import evidence_signal
from kintsugi.harness.mutations.carriers import (
    MutationNotApplicable,
    key_fields,
    locators,
    open_doc,
    resolve,
)

if TYPE_CHECKING:
    from kintsugi.classify.outcome import Signal
    from kintsugi.harness.mutations.carriers import Leaf
    from kintsugi.harness.pages import Page
    from kintsugi.harness.simulate import Observation
    from kintsugi.packs.model import SitePack

__all__ = [
    "DISCOVERY_EMPTY",
    "FIELD_REMOVED",
    "FILL_RATE_BELOW_BASELINE",
    "UNDECLARED_CONTENT",
    "VALUE_DRIFT",
    "discovery_evidence",
    "structural_evidence",
]

DISCOVERY_EMPTY = "discovery_empty"
FILL_RATE_BELOW_BASELINE = "fill_rate_below_baseline"
VALUE_DRIFT = "value_drift"
FIELD_REMOVED = "field_removed"
UNDECLARED_CONTENT = "undeclared_content"

_EPSILON = 1e-9


def _empty(value: object) -> bool:
    return value is None or value == ""


def _norm(value: object) -> object:
    """Vergleichsform eines extrahierten Werts (Decimal/datetime als Text, wie im Replay)."""
    if isinstance(value, Decimal) or not isinstance(value, (str, int, float, bool)):
        return str(value)
    return value


def _leaves(pack: SitePack, page: Page) -> Counter[Leaf] | None:
    try:
        return open_doc(pack, page).leaves()
    except (MutationNotApplicable, ValueError):
        return None  # Koerper nicht (mehr) als Dokument dieser Quelle lesbar


def _drift(reference: Observation, mutated: Observation, fields: list[str]) -> dict[str, int]:
    """Je Feld die Zahl der **gueltigen** Zeilen, die gefuellt sind, aber abweichen.

    Zeilen werden ueber ihren Natural Key gepaart, nicht ueber ihre Position: eine
    Seite, die dieselben Entitaeten in anderer Reihenfolge traegt (N03, A/B-Variante),
    ist kein Drift. Eine Zeile, deren Schluessel die Basis nicht kennt, hat kein
    Gegenstueck und wird nicht verglichen.
    """
    key_names = mutated.pack.schema_.natural_key
    out: dict[str, int] = {}

    def key_of(values: dict[str, object]) -> tuple[object, ...] | None:
        key = tuple(_norm(values.get(name)) for name in key_names)
        return None if any(_empty(part) for part in key) else key

    for ref, mut in zip(reference.outcomes, mutated.outcomes, strict=False):
        known = {key: row for row in ref.entities if (key := key_of(row)) is not None}
        for index, after in enumerate(mut.entities):
            if not mut.accepted[index]:
                continue  # verworfene Zeile: der Fill-Rate-Einbruch meldet sie schon
            key = key_of(after)
            before = known.get(key) if key is not None else None
            if before is None:
                continue
            for name in fields:
                old, new = before.get(name), after.get(name)
                if _empty(old) or _empty(new):
                    continue
                if _norm(old) != _norm(new):
                    out[name] = out.get(name, 0) + 1
    return out


def structural_evidence(reference: Observation, mutated: Observation) -> list[Signal]:
    """Die Belege aus dem Vergleich zweier Laeufe ueber **dieselben** Seiten.

    ``reference`` ist der Lauf ueber die ungebrochenen Seiten, ``mutated`` der ueber
    die gebrochenen — gleiche Laenge, gleiche Reihenfolge, gleiches Pack. Bei
    ungleicher Seitenmenge (Lauf-Mutationen) gibt es keinen seitenweisen Vergleich
    und damit keine Belege. Dasselbe gilt, sobald im gebrochenen Lauf eine Seite gar
    nicht ankam (5xx, keine Antwort): ein Feld „unter Basisniveau" waere dann der
    Ausfall selbst und kein Befund am Dokument (N05) — den Ausfall meldet das Profil.
    """
    if len(reference.outcomes) != len(mutated.outcomes):
        return []
    if any(outcome.page.http_status not in (200, 304) for outcome in mutated.outcomes):
        return []
    pack = mutated.pack
    schema = pack.schema_
    fields = list(schema.fields)
    protected = key_fields(pack)
    signals: list[Signal] = []

    # --- Blatt-Diff je Seite ------------------------------------------------------
    only_loss = True
    only_gain = True
    gained_signatures: Counter[str] = Counter()
    compared = 0
    for ref, mut in zip(reference.outcomes, mutated.outcomes, strict=True):
        before, after = _leaves(pack, ref.page), _leaves(pack, mut.page)
        if before is None or after is None:
            only_loss = only_gain = False
            continue
        compared += 1
        lost, gained = before - after, after - before
        only_loss = only_loss and bool(lost) and not gained
        only_gain = only_gain and bool(gained) and not lost
        for signature, _ in gained:
            gained_signatures[signature] += 1
    if compared == 0:
        only_loss = only_gain = False

    ref_fill, mut_fill = reference.profile.fill_rate, mutated.profile.fill_rate

    # --- field_removed: Lokator trifft nichts mehr, das Dokument hat nur verloren --
    # Nur solange die Entitaet selbst noch da ist (gueltige Zeilen): verschwindet
    # alles auf einmal (M11, Client-Rendering), fehlt nicht ein Feld, sondern die Seite.
    removed: set[str] = set()
    if only_loss and mutated.records:
        located = locators(pack)
        for name in fields:
            if name in protected or name not in located:
                continue
            had = any(resolve(pack, o.page, name) for o in reference.outcomes)
            has = any(resolve(pack, o.page, name) for o in mutated.outcomes)
            if had and not has:
                removed.add(name)
                signals.append(
                    evidence_signal(FIELD_REMOVED, name, 0.0, 0.0, IncidentKind.field_removed)
                )

    # --- fill_rate_below_baseline: unter Basisniveau, aber ueber min_fill_rate -----
    regressed = False
    for name in fields:
        before_rate, after_rate = ref_fill.get(name, 0.0), mut_fill.get(name, 0.0)
        if after_rate >= before_rate - _EPSILON:
            continue
        regressed = True
        if name in removed or after_rate < schema.fields[name].min_fill_rate:
            continue  # field_removed bzw. der deklarative Detektor meldet es schon
        signals.append(
            evidence_signal(
                FILL_RATE_BELOW_BASELINE, name, after_rate, before_rate, IncidentKind.fill_rate_drop
            )
        )

    # --- value_drift: gefuellt, aber anders als in der Basis -----------------------
    # Ein Wert ausserhalb der Enum-Deklaration hat schon sein eigenes, schaerferes
    # Signal; dieselbe Zeile zusaetzlich als Drift zu melden, verdoppelte es nur.
    drift = {
        name: count
        for name, count in _drift(reference, mutated, fields).items()
        if name not in mutated.profile.enum_violations
    }
    for name in fields:
        if name in drift:
            signals.append(
                evidence_signal(
                    VALUE_DRIFT, name, float(drift[name]), 0.0, IncidentKind.range_violation
                )
            )

    # --- undeclared_content: nur Zugewinn, auf jeder Seite, kein Feld leidet -------
    if only_gain and not regressed and not drift:
        signature = min(
            (s for s, n in gained_signatures.items() if n >= compared),
            default=min(gained_signatures),
        )
        signals.append(
            evidence_signal(
                UNDECLARED_CONTENT, signature, float(compared), 0.0, IncidentKind.schema_change
            )
        )

    return signals


def discovery_evidence(reference_pages: int, mutated_pages: int) -> list[Signal]:
    """Der Beleg der URL-Schicht: die Aufzaehlung liefert keine einzige Seite mehr.

    ``*_pages`` ist die Zahl der entdeckten URLs, die tatsaechlich eine Seite
    geliefert haben. Faellt sie von „einige" auf null, ist das keine legitime
    Mengenaenderung (N06), sondern ein gebrochenes Paginierungsschema (M10) — die
    Incident-Art ist dieselbe (``row_count_anomaly``), der Beleg aber eskaliert.
    """
    if reference_pages > 0 and mutated_pages == 0:
        return [
            evidence_signal(
                DISCOVERY_EMPTY, None, 0.0, float(reference_pages), IncidentKind.row_count_anomaly
            )
        ]
    return []
