"""RunMutations: greifen an Fetch-Ausgaengen und Lauf-Historie an (I1.6.3, I1.6.6).

M11 (Umstellung auf Client-Rendering) und die Lauf-Negativfaelle N04-N06 sind keine
Baum-Edits an einem Dokument: sie betreffen, **was der Fetch zurueckbringt**, ueber
den ganzen Lauf. Eine ``RunMutation`` bekommt deshalb den Lauf als ``RunContext``
(alle Seiten plus die Historie) und gibt einen veraenderten zurueck.

**M11** laesst Status 200 und ``<head>`` stehen und leert den ``<body>`` zur
App-Huelle: ein Mount-Punkt, ein ``noscript``-Hinweis, ein Inline-Bootstrap und das
Bundle. Das ist der docs/04-Stufe-2-Fall „leerer Body bei vorher gefuelltem", der
einen Wechsel der Fetch-Strategie verlangt, keine Selektor-Reparatur. Auf einer
Quelle, deren Zeilen aus einem JSON-Endpunkt kommen (scrapethissite), ist das
Gegenstueck ein leeres Array: der Endpunkt, den die Seite frueher rief, liefert
nichts mehr.

Die Huelle traegt bewusst einen Inline-Bootstrap: ``detect_block`` meldet jeden
200-Koerper mit weniger als 200 Byte Text als leere Blockade — eine Huelle ohne
Inline-Skript waere damit ``blocked``/``no_action`` statt ``escalated`` (#130).

**N04-N06** sind die Negativfaelle auf Lauf-Ebene: 429 vom Rate Limiter, ein
Teilausfall und eine legitim kleinere Zeilenmenge. Keiner davon ist ein Bruch, und
keiner darf Heilung ausloesen. Welche Seiten es trifft, bestimmt allein der Seed
(``_pick``); die Historie von N06 ist ein ``HistoryStats``-Literal. Nichts hier
oeffnet eine Verbindung.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import replace
from typing import TYPE_CHECKING

from selectolax.lexbor import LexborHTMLParser

from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.harness.mutations import ALL_SOURCES, MutationKind, RunContext, mutation
from kintsugi.harness.pages import is_json
from kintsugi.quality.history import HistoryStats

if TYPE_CHECKING:
    from kintsugi.harness.pages import Page

__all__ = [
    "N04_RETRY_AFTER_S",
    "N04_THROTTLED_SHARE",
    "N05_MIN_ROWS_SHARE",
    "N06_KEPT_SHARE",
    "N06_QUALIFYING_RUNS",
    "client_shell",
    "m11_client_rendering",
]

# N04: Anteil gedrosselter Seiten (eine Mehrheit, sonst kippt das Verdikt nicht) und
# die Wartezeit, die die Quelle verlangt.
N04_THROTTLED_SHARE = 0.6
N04_RETRY_AFTER_S = 30
# N05: die Mindestzeilenzahl als Anteil des ungebrochenen Laufs — ueber den 70 %, die
# der Ausfall uebrig laesst.
N05_MIN_ROWS_SHARE = 0.9
# N06: Anteil der Seiten, der noch kommt (-40 % liegt ueber row_count_deviation 0.30),
# und die Zahl qualifizierender Laeufe im 14-Tage-Fenster (ein Lauf je Tag).
N06_KEPT_SHARE = 0.6
N06_QUALIFYING_RUNS = 14

_RUN = MutationKind.RunMutation
_ESC = HarnessOutcome.escalated
_HEAL = HarnessOutcome.auto_healed
_NONE = HarnessOutcome.no_action


def client_shell(page: Page, seed: int) -> Page:
    """Dieselbe Antwort als Client-Rendering-Huelle: Status und ``<head>`` bleiben."""
    if is_json(page.content_type):
        return page.with_body(b"[]")  # der fruehere Datenendpunkt liefert nichts mehr
    build = hashlib.sha256(f"{seed}:{page.url}".encode()).hexdigest()[:8]
    bootstrap = json.dumps(
        {
            "build": build,
            "route": page.url,
            "api": "/api/v2/graphql",
            "features": {"ssr": False, "hydrate": True, "streaming": False},
            "locale": "en-GB",
            "note": "content is rendered in the browser after the bundle has loaded",
        }
    )
    tree = LexborHTMLParser(page.text)
    body = tree.body
    if body is None:  # pragma: no cover - der Parser legt immer einen body an
        return page
    for child in list(body.iter(include_text=True)):
        child.decompose()
    shell = LexborHTMLParser(
        '<div id="app" data-server-rendered="false"></div>'
        "<noscript>This site needs JavaScript to display its content.</noscript>"
        f"<script>window.__BOOTSTRAP__ = {bootstrap};</script>"
        f'<script src="/static/js/app.{build}.js" defer></script>'
    ).body
    assert shell is not None
    for node in shell.iter(include_text=True):
        body.insert_child(node)
    return page.with_body((tree.html or "").encode("utf-8"))


@mutation(
    id="M11",
    kind=_RUN,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop, IncidentKind.natural_key_broken),
)
def m11_client_rendering(context: RunContext, seed: int) -> RunContext:
    """M11: Umstellung auf Client-Rendering, HTML leer (Fetch-Strategie-Wechsel)."""
    pages = tuple(client_shell(page, seed) for page in context.pages)
    return replace(context, pages=pages, detail={"layer": "fetch_outcome"})


def _pick(seed: int, salt: str, count: int, of: int) -> frozenset[int]:
    """``count`` von ``of`` Positionen, allein durch den Seed bestimmt."""
    ranked = sorted(
        range(of), key=lambda index: hashlib.sha256(f"{seed}:{salt}:{index}".encode()).digest()
    )
    return frozenset(ranked[:count])


@mutation(
    id="N04",
    kind=_RUN,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.rate_limited,),
)
def n04_rate_limited(context: RunContext, seed: int) -> RunContext:
    """N04: 429 vom Rate Limiter (Bruch vermuten statt Backoff erhoehen).

    Die Mehrheit der Seiten antwortet mit 429 und ``Retry-After``; der Rest kommt
    unveraendert. Erst die *Haeufung* macht das Verdikt (``precheck_for_run``): ein
    einzelnes 429 darf einen echten Bruch im selben Lauf nicht maskieren.
    """
    count = len(context.pages)
    throttled = _pick(seed, "N04", math.ceil(count * N04_THROTTLED_SHARE), count)
    pages = tuple(
        replace(
            page,
            body=b"Too Many Requests\n",
            content_type="text/plain",
            http_status=429,
            headers={"Retry-After": str(N04_RETRY_AFTER_S)},
        )
        if index in throttled
        else page
        for index, page in enumerate(context.pages)
    )
    detail = {
        "layer": "fetch_outcome",
        "pages": str(count),
        "throttled": str(len(throttled)),
        "retry_after_s": str(N04_RETRY_AFTER_S),
    }
    return replace(context, pages=pages, detail=detail)


@mutation(
    id="N05",
    kind=_RUN,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def n05_partial_outage(context: RunContext, seed: int) -> RunContext:
    """N05: Teilausfall, 30 % der Seiten leer (keine Gesamtreparatur).

    Eine leere Seite ist hier eine Antwort ohne Koerper mit HTTP 503: die Quelle
    faellt fuer einen Teil der URLs aus. Damit 30 % **exakt** aufgeht, laeuft der
    Fall ueber die ersten Seiten bis zum groessten Vielfachen von zehn.

    Vorbedingung: ``min_rows_per_run`` liegt ueber dem, was der Ausfall uebrig
    laesst. Sonst haette die Status-Praezedenz nichts zu entscheiden — der Fall soll
    zeigen, dass der Teilausfall die Zeilenschwelle dominiert (``degraded``, nie
    ``failed``).
    """
    usable = len(context.pages) - len(context.pages) % 10
    if usable == 0:
        raise ValueError("N05 braucht mindestens zehn Seiten, damit 30 % exakt aufgeht")
    baseline = context.pages[:usable]
    empty = _pick(seed, "N05", usable * 3 // 10, usable)
    pages = tuple(
        replace(page, body=b"", content_type=None, http_status=503, headers={})
        if index in empty
        else page
        for index, page in enumerate(baseline)
    )
    full_rows = sum(context.rows[:usable]) if context.rows else usable
    quality = context.pack.quality.model_copy(
        update={"min_rows_per_run": max(1, math.ceil(full_rows * N05_MIN_ROWS_SHARE))}
    )
    detail = {
        "layer": "fetch_outcome",
        "pages": str(usable),
        "empty": str(len(empty)),
        "min_rows_per_run": str(quality.min_rows_per_run),
    }
    return replace(
        context,
        pack=context.pack.model_copy(update={"quality": quality}),
        pages=pages,
        baseline=baseline,
        detail=detail,
    )


@mutation(
    id="N06",
    kind=_RUN,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.row_count_anomaly,),
)
def n06_seasonal_fewer_rows(context: RunContext, seed: int) -> RunContext:
    """N06: Quelle liefert legitim weniger Zeilen (Saison).

    Jede Seite, die kommt, ist heil; es kommen nur weniger. Der 14-Tage-Median ist
    ein **Literal**: so viele Zeilen, wie die Quelle bisher je Lauf geliefert hat,
    ueber ein volles Fenster qualifizierender Laeufe. Kein Datenbank-Lesen — den
    Median aus Postgres prueft der ``integration``-markierte Historien-Test.
    """
    count = len(context.pages)
    kept = _pick(seed, "N06", max(1, round(count * N06_KEPT_SHARE)), count)
    pages = tuple(page for index, page in enumerate(context.pages) if index in kept)
    median = sum(context.rows) if context.rows else count
    history = HistoryStats(
        median_14d=median, fill_rate_median={}, qualifying_runs=N06_QUALIFYING_RUNS
    )
    detail = {
        "layer": "run_history",
        "pages": str(len(pages)),
        "median_14d": str(median),
        "qualifying_runs": str(N06_QUALIFYING_RUNS),
    }
    return replace(context, pages=pages, history=history, detail=detail)
