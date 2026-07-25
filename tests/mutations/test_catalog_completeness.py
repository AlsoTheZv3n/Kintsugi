"""Mutations-Registry: genau 22 Eintraege, drei Arten, Determinismus, Pin (I1.6.1)."""

from __future__ import annotations

import gzip
import importlib.metadata as metadata
from pathlib import Path

import pytest
from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.harness.mutations import (
    ALL_SOURCES,
    MutationKind,
    MutationRegistryError,
    mutation,
    registry,
    round_trip,
)
from kintsugi.harness.sources import PHASE1_SOURCES
from selectolax.lexbor import LexborHTMLParser

_EXPECTED_IDS = [f"M{i:02d}" for i in range(1, 17)] + [f"N{i:02d}" for i in range(1, 7)]
_GOLDEN = sorted(Path("fixtures").rglob("page.html.gz"))
_DOC_MUTATIONS = registry.of_kind(MutationKind.DocumentMutation)


def _html(path: Path) -> str:
    return gzip.decompress(path.read_bytes()).decode("utf-8")


_SAMPLE_HTML = _html(next(p for p in _GOLDEN if "books.toscrape.com" in p.as_posix()))


# --- AC1: genau die 22 Katalog-ids -----------------------------------------------


def test_registry_hat_genau_die_zweiundzwanzig_ids():
    assert registry.ids() == sorted(
        _EXPECTED_IDS
    )  # M01..M16, N01..N06 -- nicht mehr, nicht weniger
    assert len(registry.ids()) == 22


# --- AC2: doppelte / unbekannte id wirft zur Importzeit ---------------------------


def test_doppelte_id_wirft():
    with pytest.raises(MutationRegistryError, match="doppelt"):

        @mutation(
            id="M01",  # bereits registriert
            kind=MutationKind.DocumentMutation,
            expect_without_healer=HarnessOutcome.escalated,
            expect_with_healer=HarnessOutcome.auto_healed,
            applies_to=ALL_SOURCES,
            expected_signals=(IncidentKind.fill_rate_drop,),
        )
        def _dup(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
            return tree


def test_unbekannte_id_wirft():
    with pytest.raises(MutationRegistryError, match="unbekannt"):

        @mutation(
            id="M99",  # keine Katalog-id
            kind=MutationKind.DocumentMutation,
            expect_without_healer=HarnessOutcome.escalated,
            expect_with_healer=HarnessOutcome.auto_healed,
            applies_to=ALL_SOURCES,
            expected_signals=(IncidentKind.fill_rate_drop,),
        )
        def _unknown(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
            return tree


# --- AC3: jeder Eintrag ist gut geformt; Quellen-Keys slash-frei mit entry_url -----


def test_jeder_eintrag_gut_geformt():
    keys = set(PHASE1_SOURCES)
    for entry in registry.all():
        assert entry.kind in set(MutationKind)
        assert entry.expected_signals, f"{entry.id}: leere expected_signals"
        assert entry.applies_to <= keys, f"{entry.id}: applies_to ausserhalb der Keys"


def test_quellen_keys_slash_frei_mit_entry_url():
    for key, source in PHASE1_SOURCES.items():
        assert "/" not in key
        assert source.entry_url  # jeder Key traegt eine eigene Eintritts-URL


# --- AC4: webscraper.io taucht nirgends auf --------------------------------------


def test_webscraper_in_keinem_eintrag_und_keiner_entry_url():
    for entry in registry.all():
        assert not any("webscraper" in key for key in entry.applies_to)
    for source in PHASE1_SOURCES.values():
        assert "webscraper" not in source.entry_url
        assert "webscraper" not in source.domain


# --- AC5: DocumentMutations sind deterministisch ----------------------------------


@pytest.mark.parametrize("entry", _DOC_MUTATIONS, ids=[m.id for m in _DOC_MUTATIONS])
def test_document_mutation_deterministisch(entry):
    first = entry.fn(LexborHTMLParser(_SAMPLE_HTML), 1337)
    second = entry.fn(LexborHTMLParser(_SAMPLE_HTML), 1337)
    assert first.html == second.html  # zweimal mit Seed 1337 -> byte-identisch


# --- AC6: Serialiser-Canary + selectolax-Pin --------------------------------------


def test_serialiser_canary_ist_byte_stabil():
    assert _GOLDEN, "keine Golden-Fixtures gefunden"
    for path in _GOLDEN:
        once = round_trip(_html(path))
        assert round_trip(once) == once, f"parse->serialise nicht stabil: {path}"


def test_selectolax_ist_exakt_gepinnt():
    assert metadata.version("selectolax") == "0.4.11"  # F6
    assert "selectolax==0.4.11" in Path("pyproject.toml").read_text(encoding="utf-8")
