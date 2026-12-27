"""parse_date: fuenf deklarierte Formate, tz-aware UTC, None statt Ausnahme (#110)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from kintsugi.extract.entity import extract_entities
from kintsugi.packs.loader import load_pack
from kintsugi.packs.model import (
    CssSource,
    EmbeddedJsonSource,
    JsonLdSource,
    SitePack,
    XhrSource,
)
from kintsugi.packs.validate import validate_pack
from kintsugi.transform.primitives import DATE_FORMATS, parse_date
from kintsugi.transform.registry import apply_transforms, resolve, validate_chain
from selectolax.lexbor import LexborHTMLParser

_PACKS = [
    ("books.toscrape.com", "book"),
    ("quotes.toscrape.com", "quote"),
    ("scrapethissite.com", "oscar_film"),
]

# Je deklariertem Format ein Fall: (Eingabe, erwarteter UTC-Zeitpunkt).
_FORMAT_CASES = [
    ("ISO-8601 mit Offset", "2026-03-04T10:30:00+01:00", datetime(2026, 3, 4, 9, 30, tzinfo=UTC)),
    ("ISO-8601 ohne Offset", "2026-03-04T10:30:00", datetime(2026, 3, 4, 10, 30, tzinfo=UTC)),
    ("DD.MM.YYYY", "04.03.2026", datetime(2026, 3, 4, tzinfo=UTC)),
    ("DD/MM/YYYY", "04/03/2026", datetime(2026, 3, 4, tzinfo=UTC)),
    ("YYYY/MM/DD", "2026/03/04", datetime(2026, 3, 4, tzinfo=UTC)),
]


def test_formatliste_ist_deklariert_und_vollstaendig_abgedeckt():
    assert tuple(name for name, _, _ in _FORMAT_CASES) == DATE_FORMATS
    assert len(DATE_FORMATS) == 5


@pytest.mark.parametrize(
    ("text", "expected"),
    [(text, expected) for _, text, expected in _FORMAT_CASES],
    ids=[name for name, _, _ in _FORMAT_CASES],
)
def test_jedes_deklarierte_format_wird_geparst(text, expected):
    assert parse_date(text) == expected


@pytest.mark.parametrize("text", [text for _, text, _ in _FORMAT_CASES])
def test_ergebnis_ist_tz_aware_utc(text):
    result = parse_date(text)
    assert result is not None
    assert result.tzinfo is not None
    assert result.utcoffset().total_seconds() == 0
    assert result.tzinfo is UTC


def test_weitere_iso_schreibweisen():
    assert parse_date("2026-03-04") == datetime(2026, 3, 4, tzinfo=UTC)
    assert parse_date("2026-03-04T10:30:00Z") == datetime(2026, 3, 4, 10, 30, tzinfo=UTC)
    assert parse_date("  2026-03-04 10:30:00  ") == datetime(2026, 3, 4, 10, 30, tzinfo=UTC)


def test_kalendarisch_ungueltig_ist_none_keine_ausnahme():
    assert parse_date("31/02/2026") is None  # den 31. Februar gibt es nicht
    assert parse_date("31.02.2026") is None
    assert parse_date("2026/02/31") is None
    assert parse_date("2026-02-31") is None


@pytest.mark.parametrize("text", [None, "", "   ", "morgen", "2026", "04-03-2026", "4.3.26"])
def test_unparsbares_ist_none(text):
    assert parse_date(text) is None


# --- Mehrdeutigkeit: allein date_order entscheidet ---------------------------------


def test_date_order_entscheidet_die_mehrdeutige_schreibweise():
    assert parse_date("03/04/2026", date_order="mdy") == datetime(2026, 3, 4, tzinfo=UTC)
    assert parse_date("03/04/2026", date_order="dmy") == datetime(2026, 4, 3, tzinfo=UTC)
    assert parse_date("03/04/2026") == parse_date("03/04/2026", date_order="dmy")  # Default


def test_kein_schnueffeln_am_wert():
    # 13/04 kann nur der 13. April sein — unter mdy ist es trotzdem None, nie
    # stillschweigend umgedeutet.
    assert parse_date("13/04/2026", date_order="mdy") is None
    assert parse_date("13/04/2026", date_order="dmy") == datetime(2026, 4, 13, tzinfo=UTC)


def test_pack_feld_date_order_defaultet_auf_dmy():
    for model in (CssSource, EmbeddedJsonSource, JsonLdSource, XhrSource):
        assert model.model_fields["date_order"].default == "dmy"
    for domain, entity in _PACKS:
        pack = load_pack(domain, entity)
        for source in pack.extract.sources:
            assert source.date_order == "dmy"  # type: ignore[union-attr]


def test_failure_mode_dokumentiert_die_mehrdeutigkeitsregel():
    transform = resolve("parse_date")
    assert transform is not None
    assert "date_order" in transform.failure_mode
    assert "dmy" in transform.failure_mode
    assert transform.options == ("date_order",)


# --- Registry: Typen und Ketten ------------------------------------------------------


def test_registry_typen():
    transform = resolve("parse_date")
    assert transform is not None
    assert transform.out_type == datetime | None
    assert transform.in_type == str | None


def test_kette_parse_date_int_from_text_ist_typfehler():
    findings = validate_chain(["parse_date", "int_from_text"])
    assert [f.code for f in findings] == ["transform_type_mismatch"]
    assert validate_chain(["strip", "parse_date"]) == []


def test_apply_transforms_reicht_die_option_nur_an_parse_date():
    assert apply_transforms(["strip", "parse_date"], " 03/04/2026 ", {"date_order": "mdy"}) == (
        datetime(2026, 3, 4, tzinfo=UTC)
    )
    # strip deklariert keine Option und bekommt auch keine.
    assert apply_transforms(["strip"], " x ", {"date_order": "mdy"}) == "x"
    assert apply_transforms(["strip", "parse_date"], "03/04/2026") == (
        datetime(2026, 4, 3, tzinfo=UTC)
    )


# --- Ende-zu-Ende: das Pack-Feld erreicht die Primitive ---------------------------------


def _pack(source: dict[str, object]) -> SitePack:
    return SitePack.model_validate(
        {
            "apiVersion": "kintsugi/v1",
            "domain": "example.test",
            "entity": "event",
            "version": 1,
            "discovery": {"strategy": "seed_list", "seeds": ["https://example.test/"]},
            "extract": {"sources": [source]},
            "schema": {
                "natural_key": ["slug"],
                "fields": {
                    "slug": {"type": "string", "required": True},
                    "starts_at": {"type": "datetime", "required": False},
                },
            },
            "compliance": {
                "tos_url": "https://example.test/",
                "tos_verdict": "permits",
                "tos_reviewed_at": "2026-07-21",
                "reviewed_by": "human:sven",
                "robots_checked_at": "2026-07-21",
                "public_content": True,
                "personal_data": False,
            },
        }
    )


_HTML = "<html><body><p class='slug'>abc</p><time class='start'>03/04/2026</time></body></html>"
_EMBEDDED = (
    '<html><body><script>var data = [{"slug": "abc", "start": "03/04/2026"}];</script>'
    "</body></html>"
)


@pytest.mark.parametrize(
    ("order", "expected"),
    [("dmy", datetime(2026, 4, 3, tzinfo=UTC)), ("mdy", datetime(2026, 3, 4, tzinfo=UTC))],
)
def test_css_quelle_liest_date_order(order, expected):
    pack = _pack(
        {
            "kind": "css",
            "date_order": order,
            "fields": {
                "slug": {"selector": "p.slug", "transform": ["strip"]},
                "starts_at": {"selector": "time.start", "transform": ["strip", "parse_date"]},
            },
        }
    )
    assert validate_pack(pack) == []
    (values, _), *_ = extract_entities(pack, LexborHTMLParser(_HTML))
    assert values["starts_at"] == expected


@pytest.mark.parametrize(
    ("order", "expected"),
    [("dmy", datetime(2026, 4, 3, tzinfo=UTC)), ("mdy", datetime(2026, 3, 4, tzinfo=UTC))],
)
def test_embedded_json_quelle_liest_date_order(order, expected):
    pack = _pack(
        {
            "kind": "embedded_json",
            "var_name": "data",
            "date_order": order,
            "fields": {"slug": "$.slug", "starts_at": "$.start"},
            "transforms": {"starts_at": ["strip", "parse_date"]},
        }
    )
    assert validate_pack(pack) == []
    (values, _), *_ = extract_entities(pack, LexborHTMLParser(_EMBEDDED))
    assert values["starts_at"] == expected


def test_unbekannte_date_order_laedt_nicht():
    with pytest.raises(ValueError, match="date_order"):
        _pack({"kind": "css", "date_order": "ymd", "fields": {"slug": {"selector": "p"}}})
