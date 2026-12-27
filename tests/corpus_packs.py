"""Packs fuer Tests, die gegen die synthetischen Corpora laufen.

Die ausgelieferten Packs tragen Schwellwerte aus Laeufen gegen die echten Quellen
(``thresholds_source: baseline``). Die synthetischen Corpora der Tests sind kleiner
und anders verteilt: der quotes-Corpus hat 46 Zeilen, die echte Quelle 100; der
books-Corpus kennt Preise, die es auf books.toscrape.com nicht gibt. Ein Test, der
ein ausgeliefertes Pack gegen einen Corpus faehrt, prueft Discovery, Extraktion und
den Schreibpfad — nicht, ob der Corpus die Produktionsschwellen trifft.

``corpus_pack`` liefert deshalb das **ausgelieferte** Pack (jede Aenderung an einem
Selektor oder einer Discovery-Regel schlaegt weiter durch) mit den Schwellwerten des
Stands vor der Baseline. Dieser Stand liegt eingefroren unter
``tests/packs_provisional`` und dient zugleich ``baseline apply`` als Eingabe.
"""

from __future__ import annotations

from pathlib import Path

from kintsugi.packs.loader import load_pack
from kintsugi.packs.model import SitePack

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PACKS = PROJECT_ROOT / "packs"
PROVISIONAL_PACKS = PROJECT_ROOT / "tests" / "packs_provisional"

_THRESHOLD_KEYS = ("min_fill_rate", "sane_range", "enum")


def corpus_pack(domain: str, entity: str) -> SitePack:
    """Das ausgelieferte Pack mit den Schwellwerten von vor der Baseline."""
    shipped = load_pack(domain, entity, root=PACKS)
    provisional = load_pack(domain, entity, root=PROVISIONAL_PACKS)
    fields = {
        name: fschema.model_copy(
            update={key: getattr(provisional.schema_.fields[name], key) for key in _THRESHOLD_KEYS}
        )
        for name, fschema in shipped.schema_.fields.items()
    }
    return shipped.model_copy(
        update={
            "schema_": shipped.schema_.model_copy(update={"fields": fields}),
            "quality": provisional.quality,
            "baseline": None,
        }
    )
