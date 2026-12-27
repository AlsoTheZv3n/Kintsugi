"""replay_fetch: eine Antwortmenge durch den echten HttpFetcher, ohne Netz (I1.6.6)."""

from __future__ import annotations

import pytest
from kintsugi.harness.fetch_replay import replay_fetch
from kintsugi.harness.pages import Page, load_baseline


@pytest.fixture(scope="module")
def base():
    return load_baseline("books")


def _interval(base) -> float:
    return 1.0 / base.pack.fetch.rate_limit_rps


def test_gesunde_seiten_kommen_byte_gleich_an(base):
    replay = replay_fetch(base.pack, base.pages)
    assert [page.body for page in replay.pages] == [page.body for page in base.pages]
    assert [page.url for page in replay.pages] == [page.url for page in base.pages]
    assert {page.http_status for page in replay.pages} == {200}
    assert {page.content_type for page in replay.pages} == {"text/html"}
    assert replay.requests == len(base.pages)
    assert replay.backoff_before == replay.backoff_after == pytest.approx(_interval(base))


def test_json_antwort_behaelt_ihren_content_type():
    base = load_baseline("scrapethissite_ajax")
    replay = replay_fetch(base.pack, base.pages[:2])
    assert {page.content_type for page in replay.pages} == {"application/json"}
    assert [page.body for page in replay.pages] == [page.body for page in base.pages[:2]]


def test_429_hebt_die_abkuehlung_auf_retry_after(base):
    page = Page(url=base.pages[0].url, body=b"", http_status=429, headers={"Retry-After": "30"})
    replay = replay_fetch(base.pack, [page])
    assert replay.pages[0].http_status == 429
    assert replay.pages[0].headers["retry-after"] == "30"
    assert replay.backoff_after == pytest.approx(30.0)
    assert replay.backoff_after > replay.backoff_before
    assert replay.requests == 1  # ein 429 wird nicht blind wiederholt


def test_retry_after_ist_gedeckelt(base):
    page = Page(url=base.pages[0].url, body=b"", http_status=429, headers={"Retry-After": "9000"})
    assert replay_fetch(base.pack, [page]).backoff_after == pytest.approx(300.0)


def test_503_wird_dreimal_versucht_und_bleibt_ein_503(base):
    page = Page(url=base.pages[0].url, body=b"", http_status=503)
    replay = replay_fetch(base.pack, [page, base.pages[1]])
    assert [p.http_status for p in replay.pages] == [503, 200]
    assert replay.requests == 3 + 1
    assert replay.backoff_after == replay.backoff_before


def test_keine_antwort_bleibt_keine_antwort(base):
    page = Page(url=base.pages[0].url, body=b"", http_status=None)
    replay = replay_fetch(base.pack, [page])
    assert replay.pages[0].http_status is None
    assert replay.pages[0].body == b""
    assert replay.requests == 3  # ConnectError ist transient


def test_keine_wanduhr_und_kein_geteilter_limiter(base):
    """Zwei Laeufe teilen keinen Zustand: der Limiter lebt nur fuer einen Replay."""
    throttled = Page(
        url=base.pages[0].url, body=b"", http_status=429, headers={"Retry-After": "30"}
    )
    first = replay_fetch(base.pack, [throttled])
    second = replay_fetch(base.pack, base.pages[:1])
    assert first.backoff_after == pytest.approx(30.0)
    assert second.backoff_before == second.backoff_after == pytest.approx(_interval(base))


def test_provozierte_wiederholungen_schreiben_keine_logzeilen(base, capsys):
    page = Page(url=base.pages[0].url, body=b"", http_status=503)
    replay = replay_fetch(base.pack, [page])
    captured = capsys.readouterr()
    assert replay.requests == 3
    assert "fetch_retry" not in captured.out + captured.err
