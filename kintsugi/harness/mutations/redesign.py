"""M12 - vollstaendiges Redesign: ein handgeschriebener Corpus, kein Code-Pfad (I1.6.3b).

docs/07-test-targets.md §Mutationskatalog (M12, Zielstufe LLM) und
docs/04-self-healing.md §Reparaturstufen, Stufe 3. M12 teilt nichts mit den
Mutationen der URL-Schicht (M10) und der Fetch-Ausgaenge (M11): hier wird nichts
berechnet. Je Quelle liegt unter ``fixtures/<domain>/<entity>/redesign/`` eine
komplett neu gesetzte Seite, die dieselben Werte traegt wie die gleichnamige
Golden-Fixture — andere Tags, keine gemeinsamen Klassennamen, andere Tiefe, keine
der urspruenglichen Attributnamen — samt eigenem ``expected.json``. Die Mutation
tauscht die Golden-Seite gegen ihr Template; Seiten ohne Template liegen nicht im
Fall (``in_scope=False``).

Die Markup-Quelltexte stehen lesbar in ``tests/generate_redesign_templates.py``.

**Der eine benannte ``known_gap``.** docs/07 veroeffentlicht „Heilungsrate 11/12",
waehrend M01-M12 zwoelf Faelle sind, und sagt nicht, welcher fehlt. Er ist dieser:
ein Redesign, an dem weder Wertanker noch DOM-Diff einen Halt finden, braucht die
LLM-Stufe, und die ist Phase 4. ``expect_with_healer`` bleibt ``auto_healed`` — das
ist das Ziel —, ``known_gap`` haelt fest, warum es bis dahin nicht erreicht wird.
"""

from __future__ import annotations

import gzip
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.harness.mutations import ALL_SOURCES, MutationKind, MutationResult, mutation
from kintsugi.harness.mutations.carriers import dependents, locators
from kintsugi.harness.pages import Page

if TYPE_CHECKING:
    from kintsugi.packs.model import SitePack

__all__ = ["KNOWN_GAP", "m12_full_redesign", "redesign_root", "templates"]

# Steht woertlich im Bericht (reports/harness.{json,md}), deshalb mit Umlauten.
KNOWN_GAP = (
    "Vollständiges Redesign: Wertanker und DOM-Diff finden keinen Halt, die Reparatur "
    "braucht die LLM-Vorschlagsstufe (docs/04 Stufe 3) — geplant für Phase 4. Der eine "
    "Fall hinter der veröffentlichten Heilungsrate 11/12."
)


def redesign_root(pack: SitePack, fixtures_root: Path = Path("fixtures")) -> Path:
    return fixtures_root / pack.domain / pack.entity / "redesign"


@cache
def _load(root: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    if root.is_dir():
        for path in sorted(root.glob("*/page.html.gz")):
            out[path.parent.name] = gzip.decompress(path.read_bytes())
    return out


def templates(pack: SitePack, fixtures_root: Path = Path("fixtures")) -> dict[str, bytes]:
    """Fixture-Label -> Rohkoerper des Redesign-Templates dieser Quelle."""
    return _load(redesign_root(pack, fixtures_root))


@mutation(
    id="M12",
    kind=MutationKind.DocumentMutation,
    expect_without_healer=HarnessOutcome.escalated,
    expect_with_healer=HarnessOutcome.auto_healed,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop, IncidentKind.natural_key_broken),
    known_gap=KNOWN_GAP,
)
def m12_full_redesign(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M12: vollstaendiges Redesign, Struktur unkenntlich."""
    del seed
    body = templates(pack).get(page.label)
    fields: list[str] = []
    for name in locators(pack):
        for item in (name, *dependents(pack, name)):
            if item in pack.schema_.fields and item not in fields:
                fields.append(item)
    if body is None:
        return MutationResult(
            page=page,
            pack=pack,
            baseline=page,
            target=None,
            affected_fields=(),
            expected_signals=(),
            in_scope=False,
        )
    return MutationResult(
        # Die neue Seite ist HTML — auch dort, wo vorher ein JSON-Endpunkt antwortete.
        page=page.with_body(body, content_type="text/html"),
        pack=pack,
        baseline=page,
        target=None,
        affected_fields=tuple(fields),
        expected_signals=(IncidentKind.fill_rate_drop, IncidentKind.natural_key_broken),
        detail={"template": f"{pack.domain}/{pack.entity}/redesign/{page.label}"},
    )
