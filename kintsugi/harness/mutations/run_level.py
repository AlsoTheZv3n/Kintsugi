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

N04-N06 stehen hier noch als Identitaets-Stubs (#115).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import TYPE_CHECKING

from selectolax.lexbor import LexborHTMLParser

from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.harness.mutations import ALL_SOURCES, MutationKind, RunContext, mutation
from kintsugi.harness.pages import is_json

if TYPE_CHECKING:
    from kintsugi.harness.pages import Page

__all__ = ["client_shell", "m11_client_rendering"]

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


@mutation(
    id="N04",
    kind=_RUN,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.rate_limited,),
)
def n04_rate_limited(context: RunContext, seed: int) -> RunContext:
    """N04: 429 vom Rate Limiter (Bruch vermuten statt Backoff erhoehen). Impl #115."""
    del seed
    return replace(context, detail={"stub": "#115"})


@mutation(
    id="N05",
    kind=_RUN,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def n05_partial_outage(context: RunContext, seed: int) -> RunContext:
    """N05: Teilausfall, 30 % der Seiten leer (keine Gesamtreparatur). Impl #115."""
    del seed
    return replace(context, detail={"stub": "#115"})


@mutation(
    id="N06",
    kind=_RUN,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.row_count_anomaly,),
)
def n06_seasonal_fewer_rows(context: RunContext, seed: int) -> RunContext:
    """N06: Quelle liefert legitim weniger Zeilen (Saison). Impl #115."""
    del seed
    return replace(context, detail={"stub": "#115"})
