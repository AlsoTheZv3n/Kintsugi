"""M10 (Discovery) und M11 (Client-Rendering): zwei Brueche jenseits des Baum-Edits (I1.6.3).

M10 greift an der URL-Schicht an, M11 an den Fetch-Ausgaengen. Beide laufen offline
gegen Fixtures und klassifizieren in Phase 1 als ``escalated`` — es gibt keinen Heiler.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.fetch.block_detect import detect_block
from kintsugi.harness.catalog import evaluate, site_for
from kintsugi.harness.evidence import DISCOVERY_EMPTY
from kintsugi.harness.mutations import MutationKind, RunContext, registry
from kintsugi.harness.mutations import discovery as discovery_mod
from kintsugi.harness.mutations import run_level as run_level_mod
from kintsugi.harness.mutations.carriers import locators, resolve
from kintsugi.harness.mutations.discovery import SiteFetcher, discover_offline, listing_urls
from kintsugi.harness.pages import is_json
from kintsugi.harness.simulate import NO_HISTORY, observe
from kintsugi.packs.model import CssSource
from selectolax.lexbor import LexborHTMLParser
from tests.mutations.conftest import SEED, SOURCE_KEYS, baseline_for

CASES = [(mid, key) for mid in ("M10", "M11") for key in SOURCE_KEYS]
CASE_IDS = [f"{mid}-{key}" for mid, key in CASES]


@pytest.fixture(scope="module")
def sites():
    return {key: site_for(key) for key in SOURCE_KEYS}


@pytest.mark.parametrize(("mid", "key"), CASES, ids=CASE_IDS)
def test_fall_laeuft_und_eskaliert_ohne_heiler(mid, key):
    case = evaluate(registry.get(mid), baseline_for(key), seed=SEED)
    assert case.applicable is True
    assert case.reference_clean is True
    assert case.outcome is HarnessOutcome.escalated
    assert set(case.incident_kinds) <= set(registry.get(mid).expected_signals)
    assert case.heal_attempts == 0


@pytest.mark.parametrize("mid", ["M10", "M11"])
def test_registry_erwartet_escalated_ohne_heiler(mid):
    entry = registry.get(mid)
    assert entry.expect_without_healer is HarnessOutcome.escalated
    assert entry.expect_with_healer is HarnessOutcome.auto_healed
    assert entry.applies_to == frozenset(SOURCE_KEYS)


def test_arten_der_beiden_eintraege():
    assert registry.get("M10").kind is MutationKind.DiscoveryMutation
    assert registry.get("M11").kind is MutationKind.RunMutation


# --- M10: das Paginierungsschema wechselt, die Aufzaehlung liefert nichts mehr ------


def test_m10_books_seite_eins_liefert_zwanzig_urls_danach_null(sites):
    pack = baseline_for("books").pack
    site = sites["books"]
    pattern = re.compile(pack.discovery.url_pattern)
    first_index = listing_urls(pack, site)[0]
    assert first_index.endswith("/catalogue/page-1.html")

    # Nur Seite 1: die Paginierung endet am 404 der zweiten (F1).
    page_one = {first_index: site[first_index]}
    found = discover_offline(pack, page_one)
    assert len(found) >= 20
    assert all(pattern.search(url) for url in found)

    mutated = registry.get("M10").fn(pack, page_one, SEED)
    assert discover_offline(pack, mutated) == []
    links = LexborHTMLParser(mutated[first_index].text).css(pack.discovery.link_selector)
    assert len(links) >= 20
    assert all(node.attributes["href"].startswith("?cursor=") for node in links)


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_m10_aufzaehlung_liefert_danach_keine_einzige_seite(sites, key):
    pack = baseline_for(key).pack
    site = sites[key]
    before = discover_offline(pack, site)
    assert before, "die unmutierte Discovery liefert nichts — der Fall waere hohl"
    assert all(url in site for url in before)

    mutated = registry.get("M10").fn(pack, site, SEED)
    after = discover_offline(pack, mutated)
    assert [url for url in after if url in mutated] == []  # exakt 0 lieferbare URLs
    assert any("cursor=" in url for url in mutated) or any(
        "cursor=" in page.text for page in mutated.values()
    )


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_m10_feuert_das_zeilenzahl_signal(key):
    case = evaluate(registry.get("M10"), baseline_for(key), seed=SEED)
    empty = [s for s in case.signals if s.id == DISCOVERY_EMPTY]
    assert len(empty) == 1
    assert empty[0].incident_kind is IncidentKind.row_count_anomaly
    assert empty[0].observed == 0.0
    assert empty[0].threshold > 0
    assert case.detail["pages_after"] == "0"
    assert case.assessment.observation.records == ()


def test_m10_ist_deterministisch(sites):
    pack = baseline_for("books").pack
    first = registry.get("M10").fn(pack, sites["books"], SEED)
    second = registry.get("M10").fn(pack, sites["books"], SEED)
    assert {url: page.body for url, page in first.items()} == {
        url: page.body for url, page in second.items()
    }


def test_site_fetcher_beantwortet_unbekanntes_mit_echtem_404(sites):
    fetcher = SiteFetcher(sites["books"])
    assert fetcher.fetch("https://books.toscrape.com/catalogue/page-13.html").http_status == 404
    assert fetcher.fetch("https://books.toscrape.com/catalogue/page-1.html").http_status == 200


# --- M11: Status 200, <head> bleibt, der Body ist eine leere App-Huelle -------------


def _m11(key: str) -> RunContext:
    base = baseline_for(key)
    context = RunContext(pack=base.pack, pages=base.pages, history=NO_HISTORY)
    result = registry.get("M11").fn(context, SEED)
    assert isinstance(result, RunContext)
    return result


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_m11_status_200_und_kein_knoten_trifft_einen_pack_lokator(key):
    base = baseline_for(key)
    mutated = _m11(key)
    assert len(mutated.pages) == len(base.pages)
    for before, after in zip(base.pages, mutated.pages, strict=True):
        assert after.http_status == 200
        assert after.url == before.url
        assert after.body != before.body
        # Kein Lokator der ersten Quelle liefert noch etwas …
        for name in locators(base.pack):
            assert resolve(base.pack, after, name) == []
        if is_json(after.content_type):
            assert json.loads(after.text) == []
            continue
        tree = LexborHTMLParser(after.text)
        # … und kein Selektor irgendeiner css-Quelle trifft einen Knoten.
        for source in base.pack.extract.sources:
            if not isinstance(source, CssSource):
                continue
            if source.row_selector is not None:
                assert tree.css(source.row_selector) == []
            for spec in source.fields.values():
                assert tree.css(spec.selector) == []
        # <head> ist erhalten, der Body traegt nur noch die Huelle.
        assert tree.css_first("head > title") is not None
        assert tree.css_first("body > #app") is not None


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_m11_extraktor_liefert_null_zeilen_ohne_zu_werfen(key):
    base = baseline_for(key)
    observation = observe(base.pack, _m11(key).pages)
    assert observation.records == ()
    assert all(not any(outcome.accepted) for outcome in observation.outcomes)
    assert all(outcome.extracted for outcome in observation.outcomes)  # nicht geblockt


@pytest.mark.parametrize("key", [k for k in SOURCE_KEYS if k != "scrapethissite_ajax"])
def test_m11_huelle_ist_keine_blockade(key):
    """Die Huelle liegt ueber dem Text-Floor — sonst waere der Fall blocked (#130)."""
    for page in _m11(key).pages:
        assert detect_block(page.text, {}) is None


# --- Abgrenzung zu M12 --------------------------------------------------------------


@pytest.mark.parametrize("module", [discovery_mod, run_level_mod])
def test_modul_traegt_weder_redesign_template_noch_expected_json(module):
    """M12 (#112) ist ein handgeschriebener Corpus und gehoert in keines der beiden Module."""
    source = Path(module.__file__).read_text(encoding="utf-8")
    assert "expected.json" not in source
    assert "redesign" not in source.lower()
    assert "<nav" not in source
    assert "<footer" not in source
