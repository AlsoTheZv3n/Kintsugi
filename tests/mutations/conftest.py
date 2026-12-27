"""Gemeinsame Fixtures des Mutations-Harness (E1.6).

Der Golden-Bestand wird **einmal je Session** gelesen und geparst
(``BaselineRun.parse_count``); jeder Fall bricht eine Kopie des Rohkoerpers, nie den
geteilten Baum.
"""

from __future__ import annotations

from functools import cache

import pytest
from kintsugi.harness.pages import BaselineRun, load_baseline
from kintsugi.harness.sources import PHASE1_SOURCES

SOURCE_KEYS: tuple[str, ...] = tuple(PHASE1_SOURCES)
SEED = 1337


@cache
def baseline_for(source_key: str) -> BaselineRun:
    """Der Basislauf einer Quelle — prozessweit genau einmal geladen."""
    return load_baseline(source_key)


@pytest.fixture(scope="session")
def baselines() -> dict[str, BaselineRun]:
    return {key: baseline_for(key) for key in SOURCE_KEYS}
