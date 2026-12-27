"""Pandera-Negativtests: je Pack und deklarierter Constraint genau ein Signal (I1.2.3).

Kein Netz, keine DB. Fuer jeden der drei Phase-1-Quellen-Packs (books, quotes,
scrapethissite; webscraper.io ist per F4 ausgeschlossen) wird ein gueltiger Frame
gebaut (null Signale) und je deklariertem Constraint **eine** chirurgische
Verletzung, die **genau ein** Signal mit dem erwarteten reason erzeugt.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import polars as pl
import pytest
from kintsugi.classify.enums import IncidentKind
from kintsugi.packs.loader import load_pack
from kintsugi.packs.model import SitePack
from kintsugi.quality.pandera_gen import schema_from_sitepack
from kintsugi.quality.signals import CHECK_TO_REASON, emittable_check_names, validate

_INCIDENT_VALUES = {kind.value for kind in IncidentKind}


# --- gueltige Frames je Pack (distinkte Natural Keys, alle Constraints erfuellt) --


def _books_frame(rows: int = 200) -> dict[str, list[object]]:
    return {
        "upc": [f"{i:016x}" for i in range(rows)],
        "title": [f"Book {i}" for i in range(rows)],
        "price": [10.0 + (i % 100) for i in range(rows)],
        "currency": ["GBP"] * rows,
        "availability": [i % 50 for i in range(rows)],
    }


def _quotes_frame(rows: int = 12) -> dict[str, list[object]]:
    return {
        "quote_id": [f"{i:016x}" for i in range(rows)],
        "text": [f"Zitat {i}" for i in range(rows)],
        "author": [f"Autor {i}" for i in range(rows)],
        "author_slug": [f"autor-{i}" for i in range(rows)],
    }


def _scrapethissite_frame(rows: int = 12) -> dict[str, list[object]]:
    return {
        "film_id": [f"{i:016x}" for i in range(rows)],
        "title": [f"Film {i}" for i in range(rows)],
        "year": [1980 + i for i in range(rows)],
        "awards": [i % 5 for i in range(rows)],
        "nominations": [i % 8 for i in range(rows)],
        "best_picture": [True if i % 2 == 0 else None for i in range(rows)],
    }


_PACKS: dict[str, tuple[str, Callable[[], dict[str, list[object]]]]] = {
    "books.toscrape.com": ("book", _books_frame),
    "quotes.toscrape.com": ("quote", _quotes_frame),
    "scrapethissite.com": ("oscar_film", _scrapethissite_frame),
}


def _load(domain: str) -> SitePack:
    entity, _ = _PACKS[domain]
    return load_pack(domain, entity, root=Path("packs"))


def _within(pack: SitePack, name: str, values: list[object]) -> list[object]:
    """Legt die Werte in den deklarierten Bereich des Felds; der Typ bleibt erhalten."""
    low, high = pack.schema_.fields[name].sane_range
    if pack.schema_.fields[name].type == "integer":
        span = int(high) - int(low) + 1
        return [None if value is None else int(low) + int(value) % span for value in values]
    return [
        None if value is None else low + (float(value) % 100) / 100 * (high - low)
        for value in values
    ]


def _frame(domain: str) -> dict[str, list[object]]:
    """Ein gueltiger Frame fuer das Pack, wie es ausgeliefert ist.

    Zeilenzahl und Wertebereiche folgen dem Pack statt fester Zahlen: seine
    Schwellwerte stammen aus einer Baseline und aendern sich mit ihr. Ein Frame mit
    12 Zeilen waere unter ``min_rows_per_run: 70`` kein gueltiger mehr.
    """
    pack = _load(domain)
    rows = max(pack.quality.min_rows_per_run + 2, 12)
    frame = _PACKS[domain][1](rows)
    for name, fschema in pack.schema_.fields.items():
        if fschema.sane_range is not None:
            frame[name] = _within(pack, name, frame[name])
    return frame


# --- deklarierte Constraints je Pack, mit chirurgischer Einzelverletzung ----------

_Mutate = Callable[[dict[str, list[object]]], dict[str, list[object]]]


def _set_first(d: dict[str, list[object]], field: str, value: object) -> dict[str, list[object]]:
    return {**d, field: [value, *d[field][1:]]}


def _constraints(pack: SitePack) -> list[tuple[str, _Mutate, str]]:
    """(label, mutate, erwarteter reason) je deklariertem Constraint des Packs."""
    fields = pack.schema_.fields
    nk = pack.schema_.natural_key[0]
    out: list[tuple[str, _Mutate, str]] = []

    for name, fs in fields.items():
        if fs.enum is not None:
            out.append(
                (f"enum:{name}", lambda d, n=name: _set_first(d, n, "JPY"), "range_violation")
            )
        if fs.pattern is not None:
            out.append(
                (f"pattern:{name}", lambda d, n=name: _set_first(d, n, "nothex!"), "schema_change")
            )

    range_field = next((n for n, fs in fields.items() if fs.sane_range is not None), None)
    if range_field is not None:
        # Jeder Wert +1e9 -> weit ausserhalb sane_range, aber TYPERHALTEND (float
        # bleibt float, int bleibt int), damit nur der Range-Check feuert und nicht
        # zusaetzlich ein dtype-Bruch. Addiert statt multipliziert: ein Bereich, der
        # bei 0 beginnt, enthaelt 0, und 0 * 1e6 bliebe drin.
        out.append(
            (
                f"range:{range_field}",
                lambda d, n=range_field: {**d, n: [v + 1_000_000_000 for v in d[n]]},
                "range_violation",
            )
        )

    out.append((f"not_nullable:{nk}", lambda d, n=nk: _set_first(d, n, None), "fill_rate_drop"))
    out.append(("min_rows", lambda d: {k: v[:5] for k, v in d.items()}, "row_count_anomaly"))
    out.append(("duplicate", lambda d, n=nk: {**d, n: [d[n][0]] * len(d[n])}, "row_count_anomaly"))
    return out


_CASES: list[tuple[str, str, _Mutate, str]] = [
    (domain, label, mutate, reason)
    for domain in _PACKS
    for label, mutate, reason in _constraints(_load(domain))
]


def _expected_case_count() -> int:
    total = 0
    for domain in _PACKS:
        fields = _load(domain).schema_.fields.values()
        total += sum(1 for fs in fields if fs.enum is not None)  # enum-Constraints
        total += sum(1 for fs in fields if fs.pattern is not None)  # pattern-Constraints
        total += 1 if any(fs.sane_range is not None for fs in fields) else 0  # range
        total += 3  # not_nullable(nk) + min_rows + duplicate
    return total


# --- AC1: 3 Packs x deklarierte Constraints, je genau ein Signal -------------------


def test_fallzahl_ist_die_summe_der_constraints_nicht_magisch():
    assert len(_CASES) == _expected_case_count()


@pytest.mark.parametrize(
    ("domain", "label", "mutate", "reason"),
    _CASES,
    ids=[f"{domain}:{label}" for domain, label, _m, _r in _CASES],
)
def test_je_constraint_genau_ein_signal(domain, label, mutate, reason):
    pack = _load(domain)
    frame = pl.DataFrame(mutate(_frame(domain)))
    signals = validate(frame, pack)
    assert len(signals) == 1, f"{domain}:{label} -> {signals}"
    assert signals[0].reason == reason


# --- AC3: die gueltigen Frames erzeugen null Signale -------------------------------


@pytest.mark.parametrize("domain", list(_PACKS))
def test_gueltiger_frame_null_signale(domain):
    assert validate(pl.DataFrame(_frame(domain)), _load(domain)) == []


# --- AC2: validate wirft nie, auch bei falschen dtypes und null Zeilen -------------


def test_validate_wirft_nie_bei_null_zeilen_und_falschem_dtype():
    pack = _load("books.toscrape.com")
    empty_wrong = pl.DataFrame(
        {"upc": [], "title": [], "price": [], "currency": [], "availability": []},
        schema={
            "upc": pl.Utf8,
            "title": pl.Utf8,
            "price": pl.Utf8,  # soll Float64 sein
            "currency": pl.Utf8,
            "availability": pl.Int64,
        },
    )
    result = validate(empty_wrong, pack)
    assert isinstance(result, list)  # nie eine Ausnahme


# --- AC4: Vollstaendigkeit -- jeder emittierbare Check ist gemappt -----------------


@pytest.mark.parametrize("domain", list(_PACKS))
def test_jeder_emittierbare_check_ist_gemappt(domain):
    schema = schema_from_sitepack(_load(domain))
    for name in emittable_check_names(schema):
        assert name in CHECK_TO_REASON, f"Check {name!r} ohne reason-Mapping"


# --- AC5: jeder reason ist ein incident_kind-Wert ---------------------------------


def test_jeder_reason_ist_ein_incident_kind():
    for domain, _label, mutate, _reason in _CASES:
        for signal in validate(pl.DataFrame(mutate(_frame(domain))), _load(domain)):
            assert signal.reason in _INCIDENT_VALUES


def test_mapping_zielt_nur_auf_incident_kind_werte():
    assert all(reason.value in _INCIDENT_VALUES for reason in CHECK_TO_REASON.values())


# --- AC6: der currency-Enum-Negativfall (M16) -> range_violation, kein Absturz -----


def test_currency_enum_ausserhalb_der_menge_gibt_range_violation():
    pack = _load("books.toscrape.com")
    # Ein Waehrungswert ausserhalb [GBP, CHF, EUR, USD] (M16); kein Parse-Absturz.
    frame = pl.DataFrame(_set_first(_frame("books.toscrape.com"), "currency", "JPY"))
    signals = validate(frame, pack)
    assert len(signals) == 1
    assert signals[0].field == "currency"
    assert signals[0].reason == "range_violation"
