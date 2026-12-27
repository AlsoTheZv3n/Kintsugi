"""observe/assess: der Runner-Weg ohne Netz und Datenbank (E1.6)."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from kintsugi.classify.enums import HarnessOutcome, IncidentKind, PrecheckVerdict
from kintsugi.harness.catalog import harness_pack
from kintsugi.harness.pages import Page, load_baseline
from kintsugi.harness.replay import _json_val
from kintsugi.harness.simulate import assess, observe
from kintsugi.harness.sources import PHASE1_SOURCES

SOURCE_KEYS = tuple(PHASE1_SOURCES)

_CONSENT = (
    '<html><head><title>Consent</title></head><body><div id="onetrust-consent-sdk">'
    + "We value your privacy. " * 20
    + "</div></body></html>"
).encode()
_SOFT_404 = (
    "<html><head><title>Page not found</title></head><body><p>"
    + "The page you requested could not be found. " * 10
    + "</p></body></html>"
).encode()


@pytest.fixture(scope="module")
def bases():
    return {key: load_baseline(key) for key in SOURCE_KEYS}


def _expected_rows(base) -> int:
    return sum(item.expected.expected_row_count for item in base.golden)


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_basislauf_ist_sauber_und_deckt_sich_mit_expected_json(bases, key):
    base = bases[key]
    pack = harness_pack(base.pack, _expected_rows(base))
    observation = observe(pack, base.pages)
    result = assess(observation)

    assert result.classification.outcome is HarnessOutcome.no_action
    assert result.classification.signals == ()
    assert result.status == "ok"
    assert observation.precheck.verdict is PrecheckVerdict.ok
    assert len(observation.records) == _expected_rows(base)
    # Jede Fill-Rate liegt bei hoechstens 1.0 — auch auf den Mehrzeilen-Quellen.
    assert all(0.0 <= rate <= 1.0 for rate in observation.profile.fill_rate.values())

    for outcome, golden in zip(observation.outcomes, base.golden, strict=True):
        assert outcome.extracted
        expected = golden.expected.expected_rows()
        assert len(outcome.entities) == len(expected)
        for values, row in zip(outcome.entities, expected, strict=True):
            for name, field in row.items():
                assert _json_val(values.get(name)) == field.value


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_rows_considered_zaehlt_je_entitaet(bases, key):
    base = bases[key]
    observation = observe(base.pack, base.pages)
    assert observation.counters.rows_considered == _expected_rows(base)
    assert observation.counters.pages_fetched == len(base.pages)


def test_ausgefallene_seite_zaehlt_genau_einen_platz(bases):
    base = bases["scrapethissite_ajax"]
    pages = [replace(base.pages[0], http_status=503, body=b""), *base.pages[1:]]
    observation = observe(base.pack, pages)
    assert observation.partial_failures == 1
    assert observation.counters.rows_considered == _expected_rows(base) - 2 + 1
    assert observation.outcomes[0].extracted is False


def test_keine_antwort_ist_teilausfall_ohne_http_zaehler(bases):
    base = bases["books"]
    pages = [replace(base.pages[0], http_status=None, body=b""), *base.pages[1:]]
    observation = observe(base.pack, pages)
    assert observation.partial_failures == 1
    assert observation.counters.pages_fetched == len(base.pages) - 1
    assert assess(observation).status == "degraded"


def test_gar_keine_antwort_ist_unreachable(bases):
    base = bases["books"]
    pages = [replace(page, http_status=None, body=b"") for page in base.pages]
    result = assess(observe(base.pack, pages))
    assert result.observation.precheck.verdict is PrecheckVerdict.unreachable
    assert result.classification.outcome is HarnessOutcome.no_action
    assert result.classification.incident_kinds == (IncidentKind.unreachable,)


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_consent_wall_bricht_ab_und_ist_blocked(bases, key):
    base = bases[key]
    pages = [page.with_body(_CONSENT, content_type="text/html") for page in base.pages]
    observation = observe(base.pack, pages)
    result = assess(observation)
    assert observation.precheck.verdict is PrecheckVerdict.blocked
    assert observation.block_hit is not None
    assert len(observation.outcomes) == 1  # die Domain wird beim ersten Treffer verlassen
    assert observation.records == ()
    assert result.classification.outcome is HarnessOutcome.no_action
    assert result.classification.incident_kinds == (IncidentKind.blocked,)
    assert result.status == "degraded"


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_soft_404_auf_allen_seiten_ist_verdikt_soft_404(bases, key):
    base = bases[key]
    pages = [page.with_body(_SOFT_404, content_type="text/html") for page in base.pages]
    result = assess(observe(base.pack, pages))
    assert result.observation.precheck.verdict is PrecheckVerdict.soft_404
    assert result.classification.outcome is HarnessOutcome.no_action
    # docs/04: ein Soft-404 ist effektiv nicht erreichbarer Inhalt.
    assert result.classification.incident_kinds == (IncidentKind.unreachable,)


def test_kurze_json_antwort_ist_keine_leere_blockade(bases):
    """Der Text-Floor gilt Dokumenten: ein gueltiges, kurzes Array ist keine Blockade."""
    base = bases["scrapethissite_ajax"]
    assert all(len(page.body) < 200 for page in base.pages)
    observation = observe(base.pack, base.pages)
    assert observation.block_hit is None
    empty = [page.with_body(b"[]") for page in base.pages]
    assert observe(base.pack, empty).block_hit is None


def test_doppelter_natural_key_wird_wie_beim_writer_gezaehlt(bases):
    base = bases["books"]
    pages = [base.pages[0], base.pages[0], *base.pages[1:]]
    observation = observe(base.pack, pages)
    assert len(observation.records) == len(base.pages)
    assert observation.profile.duplicate_rate == pytest.approx(1 / (len(base.pages) + 1))


def test_page_with_body_laesst_das_original_unveraendert():
    page = Page(url="https://example.test/", body=b"a", label="x")
    other = page.with_body(b"b", content_type="application/json")
    assert (page.body, page.content_type) == (b"a", "text/html")
    assert (other.body, other.content_type, other.label) == (b"b", "application/json", "x")
    assert json.loads(Page(url="u", body=b"[1]").text) == [1]
