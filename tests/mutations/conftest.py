"""Gemeinsame Fixtures des Mutations-Harness (E1.6).

Der Golden-Bestand wird **einmal je Session** gelesen und geparst
(``BaselineRun.parse_count``); jeder Fall bricht eine Kopie des Rohkoerpers, nie den
geteilten Baum.
"""

from __future__ import annotations

import socket
from functools import cache

import pytest
from kintsugi.harness.pages import BaselineRun, load_baseline
from kintsugi.harness.sources import PHASE1_SOURCES

SOURCE_KEYS: tuple[str, ...] = tuple(PHASE1_SOURCES)
SEED = 1337

SOCKET_GUARD_MESSAGE = "socket creation inside the mutation suite"


class _NoSocket(socket.socket):
    """Ein Socket, der sich nicht anlegen laesst."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError(SOCKET_GUARD_MESSAGE)


@pytest.fixture(autouse=True)
def _no_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Im Mutations-Harness entsteht **kein** Socket — auch keiner nach loopback.

    Der Riegel aus ``tests/conftest.py`` laesst loopback offen, weil die
    Integrationstests Postgres erreichen muessen. Hier waere genau das die Luecke:
    eine psycopg-Verbindung nach ``localhost:5432`` ist ein Socket, und ein Katalog,
    der seine Historie aus der Datenbank liest, liefe ohne Docker nicht mehr.
    """
    monkeypatch.setattr(socket, "socket", _NoSocket)


@cache
def baseline_for(source_key: str) -> BaselineRun:
    """Der Basislauf einer Quelle — prozessweit genau einmal geladen."""
    return load_baseline(source_key)


@pytest.fixture(scope="session")
def baselines() -> dict[str, BaselineRun]:
    return {key: baseline_for(key) for key in SOURCE_KEYS}
