"""N04-N06: die Negativfaelle auf Lauf-Ebene (I1.6.6).

Drei Laeufe, die aussehen wie ein Bruch und keiner sind: 429 vom Rate Limiter, ein
Teilausfall, eine legitim kleinere Zeilenmenge. Jeder Fall prueft seinen
dokumentierten Outcome **und** Incident-Art und Alarmstufe — kein blankes Label.
Die Suite laeuft hinter dem Socket-Riegel aus ``conftest.py``; die Historie von N06
ist ein ``HistoryStats``-Literal.
"""

from __future__ import annotations

import socket

import psycopg
import pytest
from kintsugi.classify.enums import HarnessOutcome, IncidentKind, PrecheckVerdict
from kintsugi.classify.outcome import classify, derive_signals
from kintsugi.classify.status import final_status
from kintsugi.harness.catalog import evaluate, run_context
from kintsugi.harness.fetch_replay import replay_fetch
from kintsugi.harness.mutations import MutationKind, RunContext, registry
from kintsugi.harness.mutations.run_level import (
    N04_RETRY_AFTER_S,
    N06_QUALIFYING_RUNS,
)
from kintsugi.harness.simulate import assess, observe
from kintsugi.heal_protocol import HealerCapabilities
from kintsugi.quality.history import MIN_QUALIFYING_RUNS, HistoryStats
from kintsugi.quality.metrics import FILL_RATE_BELOW_DECLARED, ROW_COUNT_ANOMALY
from tests.mutations.conftest import SEED, SOCKET_GUARD_MESSAGE, SOURCE_KEYS, baseline_for

NEGATIVES = ("N04", "N05", "N06")
CASES = [(mid, key) for mid in NEGATIVES for key in SOURCE_KEYS]
CASE_IDS = [f"{mid}-{key}" for mid, key in CASES]

# Was jeder Fall oeffnet: Incident-Art und Alarmstufe (docs/04 §Negativtests).
EXPECTED: dict[str, tuple[IncidentKind, str, str]] = {
    "N04": (IncidentKind.rate_limited, "warn", "degraded"),
    "N05": (IncidentKind.fill_rate_drop, "warn", "degraded"),
    "N06": (IncidentKind.row_count_anomaly, "info", "ok"),
}

# Der feste 14-Tage-Median je Quelle: so viele Zeilen liefert der Basislauf.
MEDIAN_14D = {"books": 23, "quotes_js": 46, "scrapethissite_ajax": 46}


def _case(mid: str, key: str, *, seed: int = SEED):
    return evaluate(registry.get(mid), baseline_for(key), seed=seed)


def _mutated(mid: str, key: str, *, seed: int = SEED) -> RunContext:
    result = registry.get(mid).fn(run_context(baseline_for(key)), seed)
    assert isinstance(result, RunContext)
    return result


# --- AC1: provably offline ------------------------------------------------------------


def test_jede_socket_erzeugung_wirft():
    with pytest.raises(RuntimeError, match=SOCKET_GUARD_MESSAGE):
        socket.socket()
    with pytest.raises(RuntimeError, match=SOCKET_GUARD_MESSAGE):
        socket.create_connection(("127.0.0.1", 5432), timeout=0.1)  # auch loopback
    # ... und die Datenbank, deren Treiber seinen Socket an Python vorbei oeffnet.
    with pytest.raises(RuntimeError, match=SOCKET_GUARD_MESSAGE):
        psycopg.connect("host=127.0.0.1 port=5432 dbname=kintsugi connect_timeout=1")


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_fall_laeuft_hinter_dem_riegel_und_ist_no_action(mid, key):
    """Liefe einer der Faelle ueber einen Socket, scheiterte er hier am Riegel."""
    kind, severity, status = EXPECTED[mid]
    case = _case(mid, key)
    assert case.applicable is True
    assert case.reference_clean is True
    assert case.outcome is HarnessOutcome.no_action
    assert case.incident_kinds == (kind,)
    assert case.severity == severity
    assert {signal.severity for signal in case.signals} == {severity}
    assert case.status == status
    assert case.heal_attempts == 0


@pytest.mark.parametrize("mid", NEGATIVES)
def test_registry_no_action_in_beiden_spalten(mid):
    entry = registry.get(mid)
    assert entry.kind is MutationKind.RunMutation
    assert entry.expect_without_healer is HarnessOutcome.no_action
    assert entry.expect_with_healer is HarnessOutcome.no_action
    assert entry.applies_to == frozenset(SOURCE_KEYS)
    assert entry.expected_signals == (EXPECTED[mid][0],)


# --- AC2: N04 — 429 hebt den Backoff, statt einen Bruch zu vermuten -------------------


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n04_rate_limited_warn_und_backoff_steigt(key):
    case = _case("N04", key)
    assert case.outcome is HarnessOutcome.no_action
    assert case.incident_kinds == (IncidentKind.rate_limited,)
    assert case.severity == "warn"
    assert case.assessment.observation.precheck.verdict is PrecheckVerdict.rate_limited
    assert case.backoff_before is not None
    assert case.backoff_after is not None
    assert case.backoff_after > case.backoff_before
    # Der Fetcher uebernimmt, was die Quelle verlangt — nicht mehr, nicht weniger.
    pack = baseline_for(key).pack
    assert case.backoff_before == pytest.approx(1.0 / pack.fetch.rate_limit_rps)
    assert case.backoff_after == pytest.approx(float(N04_RETRY_AFTER_S))


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n04_antwortmenge_ist_mehrheitlich_429_mit_retry_after(key):
    mutated = _mutated("N04", key)
    throttled = [page for page in mutated.pages if page.http_status == 429]
    assert len(mutated.pages) == len(baseline_for(key).pages)
    assert len(throttled) * 2 > len(mutated.pages)  # gehaeuft, sonst kippt das Verdikt nicht
    assert len(throttled) < len(mutated.pages)  # der Rest kommt weiter an
    assert {page.headers["Retry-After"] for page in throttled} == {str(N04_RETRY_AFTER_S)}


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n04_unterdrueckt_jedes_profil_signal(key):
    """Die angekommenen Seiten liefern weiter Zeilen; der Einbruch dahinter ist kein Bruch."""
    case = _case("N04", key)
    observation = case.assessment.observation
    assert len(observation.records) > 0
    # Fuer sich genommen feuerte das Profil: jedes Feld liegt unter seiner Schwelle.
    assert derive_signals(observation.profile, observation.pack)
    assert [signal.id for signal in case.signals] == [PrecheckVerdict.rate_limited.value]


def test_n04_ein_einzelnes_429_kippt_das_verdikt_nicht():
    context = run_context(baseline_for("books"))
    throttled = _mutated("N04", "books").pages
    index = next(i for i, page in enumerate(throttled) if page.http_status == 429)
    pages = [*context.pages[:index], throttled[index], *context.pages[index + 1 :]]
    replay = replay_fetch(context.pack, pages)
    observation = observe(context.pack, replay.pages)
    assert observation.precheck.verdict is PrecheckVerdict.ok
    assert replay.backoff_after > replay.backoff_before  # langsamer wird der Lauf trotzdem


@pytest.mark.parametrize("mid", ["M11", "N05", "N06"])
def test_ohne_429_bleibt_der_backoff_stehen(mid):
    case = _case(mid, "books")
    assert case.backoff_after == case.backoff_before


# --- AC3: N05 — Teilausfall ist degraded, nie failed ----------------------------------


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n05_degraded_nicht_failed_genau_dreissig_prozent_leer(key):
    case = _case("N05", key)
    observation = case.assessment.observation
    fetched = [outcome.page for outcome in observation.outcomes]
    empty = [page for page in fetched if page.body == b""]

    assert case.status == "degraded"
    assert case.status != "failed"
    assert len(empty) * 10 == len(fetched) * 3  # exakt 30 %
    assert {page.http_status for page in empty} == {503}
    assert case.heal_attempts == 0
    assert case.outcome is HarnessOutcome.no_action
    assert case.incident_kinds == (IncidentKind.fill_rate_drop,)
    assert case.severity == "warn"


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n05_der_teilausfall_dominiert_die_zeilenschwelle(key):
    """Die Zeilenzahl liegt unter ``min_rows_per_run`` — allein waere das ``failed``."""
    case = _case("N05", key)
    observation = case.assessment.observation
    minimum = observation.pack.quality.min_rows_per_run
    assert observation.counters.meets_min_rows(minimum) is False
    assert observation.partial_failures > 0
    verdict = {"has_error": False, "verdict_non_ok": False, "meets_min": False}
    assert final_status(**verdict, partial=False) == "failed"
    assert final_status(**verdict, partial=True) == "degraded" == case.status
    # Der Vergleichslauf ueber dieselben Seiten erfuellt die Schwelle und ist ok.
    assert case.reference.status == "ok"
    assert case.reference.observation.counters.meets_min_rows(minimum) is True


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n05_erst_die_ausgefallenen_abrufe_machen_es_zum_teilausfall(key):
    """Dasselbe Profil ohne den Fetch-Befund saehe aus wie ein Bruch in jedem Feld."""
    case = _case("N05", key)
    observation = case.assessment.observation
    assert {signal.id for signal in case.signals} == {FILL_RATE_BELOW_DECLARED}
    blind = classify(
        observation.profile, observation.precheck, observation.pack, HealerCapabilities.NONE
    )
    assert blind.outcome is HarnessOutcome.escalated
    assert blind.signals == case.signals  # dieselben Signale, andere Entscheidung


def test_n05_ein_bruch_auf_den_angekommenen_seiten_eskaliert_weiter():
    """Der Teilausfall entschuldigt nur, was er erklaert — nicht M01 obendrauf."""
    base = baseline_for("books")
    mutated = _mutated("N05", "books")
    m01 = registry.get("M01")
    pages = [
        m01.fn(mutated.pack, page, SEED).page if page.http_status == 200 else page
        for page in mutated.pages
    ]
    result = assess(observe(mutated.pack, replay_fetch(mutated.pack, pages).pages))
    assert result.observation.partial_failures == 6
    assert result.classification.outcome is HarnessOutcome.escalated
    assert result.status == "degraded"
    assert base.pack.schema_.natural_key == ["upc"]


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n05_fetcher_wiederholt_jede_ausgefallene_seite(key):
    mutated = _mutated("N05", key)
    replay = replay_fetch(mutated.pack, mutated.pages)
    failed = sum(1 for page in mutated.pages if page.http_status == 503)
    assert failed == 6
    assert replay.requests == (len(mutated.pages) - failed) + failed * 3  # 3 Versuche je 503
    assert [page.http_status for page in replay.pages] == [
        page.http_status for page in mutated.pages
    ]


def test_n05_braucht_mindestens_zehn_seiten():
    context = run_context(baseline_for("books"))
    short = RunContext(pack=context.pack, pages=context.pages[:9], history=context.history)
    with pytest.raises(ValueError, match="zehn Seiten"):
        registry.get("N05").fn(short, SEED)


# --- AC4: N06 — weniger Zeilen gegen einen festen Median ------------------------------


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n06_median_ist_ein_history_stats_literal(key):
    history = _mutated("N06", key).history
    assert isinstance(history, HistoryStats)
    assert history.median_14d == MEDIAN_14D[key]
    assert history.qualifying_runs == N06_QUALIFYING_RUNS >= MIN_QUALIFYING_RUNS
    assert history.insufficient_baseline is False


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n06_row_count_anomaly_info_trotz_ueberschrittener_schwelle(key):
    case = _case("N06", key)
    observation = case.assessment.observation
    row_count = observation.profile.row_count
    assert row_count.median_14d == MEDIAN_14D[key]
    assert row_count.actual < row_count.median_14d
    assert row_count.deviation is not None
    # Die Abweichung liegt UEBER der Schwelle — und heilt trotzdem nicht.
    assert abs(row_count.deviation) > observation.pack.quality.row_count_deviation

    assert case.incident_kinds == (IncidentKind.row_count_anomaly,)
    assert case.severity == "info"
    assert [signal.id for signal in case.signals] == [ROW_COUNT_ANOMALY]
    assert case.outcome is HarnessOutcome.no_action
    assert case.heal_attempts == 0
    assert case.status == "ok"


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_n06_jede_gelieferte_seite_ist_heil(key):
    base = baseline_for(key)
    mutated = _mutated("N06", key)
    originals = {page.url: page.body for page in base.pages}
    assert 0 < len(mutated.pages) < len(base.pages)
    assert all(page.http_status == 200 for page in mutated.pages)
    assert all(originals[page.url] == page.body for page in mutated.pages)
    assert _case("N06", key).assessment.observation.partial_failures == 0


def test_n06_ohne_ausreichende_historie_schweigt_der_detektor():
    mutated = _mutated("N06", "books")
    thin = HistoryStats(median_14d=None, qualifying_runs=MIN_QUALIFYING_RUNS - 1)
    result = assess(observe(mutated.pack, mutated.pages, history=thin))
    assert result.classification.signals == ()
    assert result.classification.outcome is HarnessOutcome.no_action


# --- AC5: Determinismus ohne geseedete Datenbank --------------------------------------


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_zwei_laeufe_liefern_denselben_median_und_dieselbe_klassifikation(mid, key):
    first, second = _case(mid, key), _case(mid, key)
    assert first.assessment.classification == second.assessment.classification
    assert first.assessment.observation.profile == second.assessment.observation.profile
    assert (first.status, first.detail) == (second.status, second.detail)
    assert (first.backoff_before, first.backoff_after) == (
        second.backoff_before,
        second.backoff_after,
    )
    one, two = _mutated(mid, key), _mutated(mid, key)
    assert one.history == two.history
    assert one.history.median_14d == two.history.median_14d
    assert one.pages == two.pages


@pytest.mark.parametrize("mid", NEGATIVES)
def test_der_seed_bestimmt_welche_seiten_es_trifft(mid):
    def touched(seed: int) -> list[tuple[str, int | None]]:
        return [(page.url, page.http_status) for page in _mutated(mid, "books", seed=seed).pages]

    assert touched(SEED) == touched(SEED)
    assert touched(SEED) != touched(SEED + 1)
    # ... nicht aber, wie der Fall ausgeht.
    assert (
        _case(mid, "books", seed=SEED + 1).assessment.classification.outcome
        is HarnessOutcome.no_action
    )
