"""Ein Lauf ohne Netz und ohne Datenbank: Seiten hinein, Klassifikation heraus (E1.6).

docs/07-test-targets.md §Umsetzung („sechsundsechzig Faelle in wenigen Sekunden")
und docs/08-roadmap.md §Phase 1 DoD. Der Mutations-Harness muss fuer eine Menge
gespeicherter (und gebrochener) Seiten dieselbe Frage beantworten wie der Runner
fuer einen echten Lauf: welches Profil, welches Vorpruefungs-Verdikt, welcher
Outcome. ``observe`` faehrt dafuer exakt die Schritte des Runners in derselben
Reihenfolge — Status, Block-Erkennung, Soft-404, Extraktion, zeilenweise
Validierung, ``compute_profile``, ``precheck_for_run`` — und ``assess`` haengt
``classify`` und ``final_status`` an. Alle Bausteine sind die des Runners; hier
fehlen nur Fetcher, Snapshot-Store und Record-Writer.

Zwei Regeln teilt der Harness mit dem Runner — er hat sie zuerst gefahren, der
Runner hat sie mit dem Mehrzeilen-Pfad uebernommen (#129):

- **Mehrzeilen-Seiten.** quotes und scrapethissite liefern N Entitaeten je Seite.
  ``rows_considered`` zaehlt deshalb je Seite ``max(N, 1)``: jede extrahierte
  Entitaet einen Platz, eine Seite ohne Ergebnis (ausgefallen, leer) genau einen —
  die ehrliche Untergrenze dessen, was sie haette liefern sollen. Fuer books (N=1)
  ist das „Nenner ist die Zahl versuchter Seiten".
- **JSON-Antworten.** Block- und Soft-404-Signaturen beschreiben Dokumente. Der
  Koerper einer JSON-Antwort ist keines; der Text-Floor meldete jedes kurze, gueltige
  Array als leere Blockade. Die Signaturen laufen deshalb nur ueber Nicht-JSON-Koerper
  (eine Consent-Wall, die anstelle des JSON kommt, ist HTML und wird erkannt).

Ein Unterschied bleibt, und er liegt am Bestand, nicht an der Regel: im Runner ist
die Seite einer xhr-Quelle die HTML-Huelle und die AJAX-Antwort ein zweiter Abruf;
im Golden-Bestand liegt die AJAX-Antwort selbst unter der Seiten-URL, und
``_PageFetcher`` reicht sie der xhr-Quelle zurueck.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from selectolax.lexbor import LexborHTMLParser

from kintsugi.canonical import NaturalKeyMissing, encode_natural_key
from kintsugi.classify.enums import PrecheckVerdict
from kintsugi.classify.outcome import classify
from kintsugi.classify.precheck import precheck_for_run
from kintsugi.classify.status import final_status
from kintsugi.extract.entity import extract_entities
from kintsugi.fetch.base import FetchOutcome, FetchResult
from kintsugi.fetch.block_detect import (
    SignatureHit,
    detect_block,
    detect_soft_404,
    resolve_block_signatures,
    resolve_soft_404_signatures,
)
from kintsugi.harness.pages import is_json
from kintsugi.heal_protocol import HealerCapabilities
from kintsugi.quality.counters import RunCounters
from kintsugi.quality.history import HistoryStats
from kintsugi.quality.metrics import FetchStats, compute_profile
from kintsugi.validate.dynamic_model import validate_row

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kintsugi.classify.outcome import Classification, Signal
    from kintsugi.classify.precheck import PrecheckResult
    from kintsugi.harness.pages import Page
    from kintsugi.packs.model import SitePack
    from kintsugi.quality.profile import QualityProfile

__all__ = ["NO_HISTORY", "Assessment", "Observation", "PageOutcome", "assess", "observe"]

# Keine Historie: unter MIN_QUALIFYING_RUNS, der Median-Detektor schweigt.
NO_HISTORY = HistoryStats(median_14d=None)


class _PageFetcher:
    """Reicht den Koerper der Seite an die xhr-Quelle zurueck (kein Netz)."""

    def __init__(self, page: Page) -> None:
        self._page = page

    def fetch(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> FetchResult:
        page = self._page
        return FetchResult(
            url=url,
            final_url=url,
            http_status=page.http_status or 0,
            headers=dict(page.headers),
            body=page.body,
            content_type=page.content_type,
            encoding="utf-8",
            elapsed_ms=0,
            fetcher="harness",
            from_cache=False,
            outcome=FetchOutcome.ok,
        )


@dataclass(frozen=True)
class PageOutcome:
    """Was aus einer Seite wurde: die extrahierten Entitaeten und ob sie gueltig sind."""

    page: Page
    entities: tuple[dict[str, object], ...] = ()
    accepted: tuple[bool, ...] = ()
    extracted: bool = False  # hat die Seite den Extraktor ueberhaupt erreicht


@dataclass(frozen=True)
class Observation:
    """Alles, was ein Lauf vor der Klassifikation weiss."""

    pack: SitePack
    outcomes: tuple[PageOutcome, ...]
    records: tuple[dict[str, object], ...]
    counters: RunCounters
    profile: QualityProfile
    precheck: PrecheckResult
    partial_failures: int
    block_hit: SignatureHit | None


@dataclass(frozen=True)
class Assessment:
    """Die Klassifikation eines beobachteten Laufs."""

    observation: Observation
    classification: Classification
    status: str
    heal_attempts: int = 0  # Phase 1: kein Heiler, also immer 0


def _evidence(page: Page) -> dict[str, object]:
    return {"url": page.url, "http_status": page.http_status}


def observe(
    pack: SitePack,
    pages: Sequence[Page],
    *,
    history: HistoryStats = NO_HISTORY,
    auto_versions_in_window: int = 0,
) -> Observation:
    """Faehrt die Runner-Schritte ueber ``pages`` und liefert Profil und Verdikt."""
    counters = RunCounters()
    block_signatures = resolve_block_signatures(pack.fetch.block_signatures)
    soft_signatures = resolve_soft_404_signatures(pack.fetch.soft_404_signatures)

    outcomes: list[PageOutcome] = []
    records: list[dict[str, object]] = []
    seen_keys: set[str] = set()
    duplicates = 0
    partial_failures = 0
    block_hit: SignatureHit | None = None
    fetch_evidence: dict[str, object] = {}
    soft_hits: list[SignatureHit] = []
    soft_evidence: dict[str, object] = {}

    for page in pages:
        if page.http_status is None:  # gar keine Antwort
            counters.rows_considered += 1
            partial_failures += 1
            outcomes.append(PageOutcome(page))
            continue
        counters.record_http(page.http_status)
        if page.http_status not in (200, 304):
            counters.rows_considered += 1
            partial_failures += 1
            outcomes.append(PageOutcome(page))
            continue

        html = page.text
        if not is_json(page.content_type):
            block_hit = detect_block(html, page.headers, block_signatures)
            if block_hit is not None:
                # Eine Blockade bricht die Domain ab — wie im Runner.
                counters.rows_considered += 1
                fetch_evidence = _evidence(page)
                outcomes.append(PageOutcome(page))
                break
            soft_hit = detect_soft_404(html, page.http_status, page.url, soft_signatures)
            if soft_hit is not None:
                if not soft_hits:
                    soft_evidence = _evidence(page)
                soft_hits.append(soft_hit)
                counters.rows_considered += 1
                partial_failures += 1
                outcomes.append(PageOutcome(page))
                continue

        entities = extract_entities(
            pack, LexborHTMLParser(html), fetcher=_PageFetcher(page), page_url=page.url
        )
        counters.rows_considered += max(len(entities), 1)
        counters.rows_extracted += len(entities)
        accepted: list[bool] = []
        for values, _ in entities:
            result = validate_row(pack, values)
            accepted.append(result.accepted)
            if not result.accepted:
                for code in result.reasons:
                    counters.reject(code)
                continue
            assert result.payload is not None
            try:
                key = encode_natural_key(pack.schema_.natural_key, result.payload)
            except NaturalKeyMissing:  # pragma: no cover - validate_row faengt das vorher
                counters.reject("natural_key_missing")
                continue
            if key in seen_keys:
                duplicates += 1  # wie der Record-Writer: der erste gewinnt
                continue
            seen_keys.add(key)
            counters.rows_valid += 1
            records.append(result.payload)
        outcomes.append(
            PageOutcome(
                page,
                entities=tuple(values for values, _ in entities),
                accepted=tuple(accepted),
                extracted=True,
            )
        )

    profile = compute_profile(
        records,
        pack,
        history,
        FetchStats(
            rows_considered=counters.rows_considered,
            http={str(status): count for status, count in counters.http.items()},
            fetch_ms_p95=0,
            duplicates=duplicates,
            natural_key_missing=counters.rows_rejected.get("natural_key_missing", 0),
        ),
    )
    # Ein Soft-404 wird nur dann zum Lauf-Verdikt, wenn er der Ausgang war.
    soft_404_hit = soft_hits[0] if (soft_hits and counters.rows_valid == 0) else None
    if block_hit is None:
        fetch_evidence = soft_evidence if soft_404_hit is not None else {}
    precheck = precheck_for_run(
        counters,
        max_auto_versions_per_window=pack.healing.max_auto_versions_per_window,
        block_hit=block_hit,
        soft_404_hit=soft_404_hit,
        auto_versions_in_window=auto_versions_in_window,
        evidence=fetch_evidence,
    )
    return Observation(
        pack=pack,
        outcomes=tuple(outcomes),
        records=tuple(records),
        counters=counters,
        profile=profile,
        precheck=precheck,
        partial_failures=partial_failures,
        block_hit=block_hit,
    )


def assess(
    observation: Observation,
    *,
    capabilities: HealerCapabilities = HealerCapabilities.NONE,
    evidence: Sequence[Signal] = (),
) -> Assessment:
    """Klassifiziert den beobachteten Lauf und leitet ``run.status`` ab."""
    pack = observation.pack
    classification = classify(
        observation.profile,
        observation.precheck,
        pack,
        capabilities,
        evidence=evidence,
        fetch_failures=observation.partial_failures,
    )
    fired = any(signal.severity != "info" for signal in classification.signals)
    status = final_status(
        has_error=False,
        verdict_non_ok=observation.precheck.verdict is not PrecheckVerdict.ok,
        partial=observation.partial_failures > 0 or fired,
        meets_min=observation.counters.meets_min_rows(pack.quality.min_rows_per_run),
    )
    return Assessment(observation=observation, classification=classification, status=status)
