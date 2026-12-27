"""Eine Antwortmenge durch den echten ``HttpFetcher`` — ohne Netz (I1.6.6).

docs/07-test-targets.md §Negativfaelle N04-N06 und docs/01 §Fetch. Eine
``RunMutation`` beschreibt, **was die Quelle antwortet** (Status, Header, Koerper).
Was der Lauf daraus sieht, entscheidet aber der Fetcher: er ehrt ``Retry-After``,
hebt die Abkuehlung der Domain an und wiederholt 5xx. Wer das im Harness
nachbaute, pruefte eine zweite Implementierung. ``replay_fetch`` schickt die
Antwortmenge deshalb durch den ``HttpFetcher`` selbst, hinter einem
``httpx.MockTransport`` — kein Socket, keine Wanduhr (Uhr und Sleep sind die
injizierbaren des Fetchers und des Token-Buckets).

Der **Backoff** eines Laufs ist das effektive Mindestintervall des Domain-Limiters
vor und nach dem Lauf: genau der Wert, den ein 429 anheben soll, statt dass die
Pipeline einen Bruch vermutet (N04).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

from kintsugi.config import Settings
from kintsugi.fetch.http import HttpFetcher
from kintsugi.fetch.ratelimit import DomainLimiter
from kintsugi.harness.pages import Page
from kintsugi.logging import muted

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kintsugi.packs.model import SitePack

__all__ = ["FetchReplay", "replay_fetch"]

# Der Fetcher verlangt einen Kontakt im User-Agent. Hier geht keine Anfrage hinaus;
# die reservierte TLD macht sichtbar, dass diese Adresse nie eine echte ist.
_CONTACT = "harness@kintsugi.invalid"


@dataclass(frozen=True)
class FetchReplay:
    """Die Fetch-Ausgaenge eines Laufs und der Backoff davor und danach."""

    pages: tuple[Page, ...]
    backoff_before: float
    backoff_after: float
    requests: int  # tatsaechlich gestellte Anfragen, Wiederholungen eingeschlossen


class _Clock:
    """Eine Uhr, die nur vorrueckt, wenn jemand „schlaeft"."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(seconds, 0.0)


def _response(page: Page, request: httpx.Request) -> httpx.Response:
    if page.http_status is None:
        raise httpx.ConnectError("keine Antwort", request=request)
    headers = dict(page.headers)
    if page.content_type and not any(name.lower() == "content-type" for name in headers):
        headers["content-type"] = page.content_type
    return httpx.Response(page.http_status, headers=headers, content=page.body)


def _no_response(page: Page) -> Page:
    return Page(url=page.url, body=b"", content_type=None, http_status=None, label=page.label)


def replay_fetch(pack: SitePack, pages: Sequence[Page]) -> FetchReplay:
    """Holt jede Seite der Antwortmenge einmal durch den ``HttpFetcher``."""
    clock = _Clock()
    current: list[Page] = []
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return _response(current[0], request)

    limiter = DomainLimiter(
        pack.fetch.rate_limit_rps, pack.fetch.concurrency, clock=clock, sleep=clock.sleep
    )
    before = limiter.bucket.effective_interval
    fetched: list[Page] = []
    # Die Wiederholungen ausgefallener Seiten sind hier gewollt; ihre Warnzeilen
    # gehoeren nicht in die Ausgabe eines Katalog-Laufs.
    with (
        muted(),
        HttpFetcher(
            Settings(contact=_CONTACT),
            transport=httpx.MockTransport(handler),
            respect_robots=False,  # robots ist hier nicht die Frage; es gibt keine Quelle
            limiter=limiter,
            sleep=clock.sleep,
            clock=clock,
        ) as fetcher,
    ):
        for page in pages:
            current[:] = [page]
            try:
                result = fetcher.fetch(page.url)
            except httpx.TransportError:
                fetched.append(_no_response(page))
                continue
            fetched.append(
                Page(
                    url=page.url,
                    body=result.body,
                    content_type=result.content_type,
                    http_status=result.http_status,
                    headers={name.lower(): value for name, value in result.headers.items()},
                    label=page.label,
                )
            )
    return FetchReplay(
        pages=tuple(fetched),
        backoff_before=before,
        backoff_after=limiter.bucket.effective_interval,
        requests=requests,
    )
