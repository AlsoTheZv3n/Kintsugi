"""Stichproben fuer die Baseline-Tests: ohne Datenbank gebaut.

``golden_sample`` nimmt die Soll-Zeilen der Golden-Fixtures als Records. Das ist
keine echte Baseline (dafuer braucht es einen Lauf gegen die Quelle), aber eine
Stichprobe, die fuer jedes der drei Packs existiert und den Goldens per Konstruktion
nicht widerspricht.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from kintsugi.harness.replay import Corpus
from kintsugi.packs.loader import load_pack
from kintsugi.packs.model import SitePack
from kintsugi.quality.baseline import BaselineSample, frame_from_payloads

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PACKS = PROJECT_ROOT / "packs"
FIXTURES = PROJECT_ROOT / "fixtures"

SOURCES = (
    ("books.toscrape.com", "book"),
    ("quotes.toscrape.com", "quote"),
    ("scrapethissite.com", "oscar_film"),
)

RUN_ID = UUID("0d9c4f2e-6f0b-4b1e-9d57-3a2b1c4d5e6f")


def golden_payloads(domain: str, entity: str) -> list[dict[str, object]]:
    """Die Soll-Zeilen aller Golden-Fixtures, abwesende Werte weggelassen."""
    payloads: list[dict[str, object]] = []
    for fixture in Corpus(FIXTURES, domain, entity).fixtures():
        for row in fixture.expected.expected_rows():
            payload = {name: cell.value for name, cell in row.items() if cell.value is not None}
            if payload:
                payloads.append(payload)
    return payloads


def make_sample(
    pack: SitePack,
    payloads: list[dict[str, object]],
    *,
    rows_considered: int | None = None,
    duplicate_rate: float = 0.0,
    run_rows: tuple[int, ...] | None = None,
    run_ids: tuple[UUID, ...] = (RUN_ID,),
) -> BaselineSample:
    return BaselineSample(
        domain=pack.domain,
        entity=pack.entity,
        pack=pack,
        run_ids=run_ids,
        run_rows=run_rows if run_rows is not None else (len(payloads),) * len(run_ids),
        frame=frame_from_payloads(pack, payloads),
        rows_considered=rows_considered if rows_considered is not None else len(payloads),
        duplicate_rate=duplicate_rate,
    )


def golden_sample(domain: str, entity: str) -> BaselineSample:
    return make_sample(load_pack(domain, entity, root=PACKS), golden_payloads(domain, entity))


def books_payloads(rows: int = 200) -> list[dict[str, object]]:
    """Synthetische books-Records; ``price`` als String, wie ihn der Bestand haelt."""
    return [
        {
            "upc": f"{index:016x}",
            "title": f"Book {index}",
            "price": f"{10 + index % 50}.{index % 100:02d}",
            "currency": "GBP",
            "availability": index % 23,
        }
        for index in range(rows)
    ]
