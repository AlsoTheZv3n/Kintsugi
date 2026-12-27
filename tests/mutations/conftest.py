"""Gemeinsame Fixtures des Mutations-Harness (E1.6).

Der Golden-Bestand wird **einmal je Session** gelesen und geparst
(``BaselineRun.parse_count``); jeder Fall bricht eine Kopie des Rohkoerpers, nie den
geteilten Baum.
"""

from __future__ import annotations

import json
import socket
from functools import cache
from pathlib import Path

import pytest
from kintsugi.harness.pages import BaselineRun, load_baseline

# Der Hook, der nach den 66 Faellen die Bewertungstabelle ausgibt und
# reports/harness.{json,md} schreibt (I1.6.8). pytest findet ihn ueber den Namen.
from kintsugi.harness.report import pytest_terminal_summary  # noqa: F401
from kintsugi.harness.sources import PHASE1_SOURCES

SOURCE_KEYS: tuple[str, ...] = tuple(PHASE1_SOURCES)
SEED = 1337

# Das Soll des Katalogs: je Fall ``<Mutation>-<Quelle>`` Outcome, Signalarten,
# betroffene Felder, Alarmstufe und Lauf-Status. Eine gepruefte Erwartung, kein
# Abzug des Ist-Stands — wer sie aendert, aendert, was der Katalog behauptet.
MATRIX_PATH = Path(__file__).with_name("applicability_matrix.json")


@cache
def load_matrix() -> dict[str, dict[str, object]]:
    """Die Faelle der Anwendbarkeits-Matrix, nach Fall-id."""
    document = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))
    cases: dict[str, dict[str, object]] = document["cases"]
    return cases


SOCKET_GUARD_MESSAGE = "socket creation inside the mutation suite"


class _NoSocket(socket.socket):
    """Ein Socket, der sich nicht anlegen laesst."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError(SOCKET_GUARD_MESSAGE)


def _refuse_connection(*args: object, **kwargs: object) -> None:
    raise RuntimeError(f"{SOCKET_GUARD_MESSAGE}: database connection")


@pytest.fixture(autouse=True)
def _no_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Im Mutations-Harness entsteht **kein** Socket — auch keiner nach loopback.

    Der Riegel aus ``tests/conftest.py`` laesst loopback offen, weil die
    Integrationstests Postgres erreichen muessen. Hier waere genau das die Luecke:
    ein Katalog, der seine Historie aus der Datenbank liest, liefe ohne Docker nicht
    mehr.

    Zwei Ebenen, weil eine nicht reicht: libpq oeffnet seinen Socket in C, an Pythons
    ``socket``-Modul vorbei. Der Riegel auf ``socket.socket`` allein saehe eine
    psycopg-Verbindung nie; sie wird deshalb zusaetzlich am Treiber verweigert.
    """
    monkeypatch.setattr(socket, "socket", _NoSocket)
    try:
        import psycopg
    except ImportError:  # pragma: no cover - psycopg ist eine Pflichtabhaengigkeit
        return
    monkeypatch.setattr(psycopg, "connect", _refuse_connection)
    monkeypatch.setattr(psycopg.Connection, "connect", _refuse_connection)


@cache
def baseline_for(source_key: str) -> BaselineRun:
    """Der Basislauf einer Quelle — prozessweit genau einmal geladen."""
    return load_baseline(source_key)


@pytest.fixture(scope="session")
def baselines() -> dict[str, BaselineRun]:
    return {key: baseline_for(key) for key in SOURCE_KEYS}
