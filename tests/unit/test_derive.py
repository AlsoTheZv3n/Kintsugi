"""Abgeleitete Felder: eine fehlende Komponente ergibt keinen Schluessel (#128)."""

from __future__ import annotations

import pytest
from kintsugi.extract.derive import apply_derived_fields
from kintsugi.packs.loader import load_pack
from kintsugi.transform.primitives import Money
from kintsugi.validate.dynamic_model import validate_row


def _quotes():
    return load_pack("quotes.toscrape.com", "quote")


def _films():
    return load_pack("scrapethissite.com", "oscar_film")


def test_vollstaendige_komponenten_ergeben_den_bekannten_schluessel():
    fields = _films().schema_.fields
    first = apply_derived_fields({"title": "Spotlight", "year": 2015}, fields)["film_id"]
    again = apply_derived_fields({"title": "Spotlight", "year": 2015}, fields)["film_id"]
    other = apply_derived_fields({"title": "Mad Max", "year": 2015}, fields)["film_id"]
    assert isinstance(first, str)
    assert len(first) == 16
    assert first == again
    assert first != other


@pytest.mark.parametrize(
    "values",
    [
        {"year": 2015},
        {"title": None, "year": 2015},
        {"title": "", "year": 2015},
        {"title": "Spotlight"},
        {"title": "Spotlight", "year": None},
        {},
    ],
)
def test_fehlende_komponente_ergibt_none_statt_eines_hashes(values):
    assert apply_derived_fields(values, _films().schema_.fields)["film_id"] is None


def test_zwei_filme_ohne_titel_fallen_nicht_mehr_auf_einen_schluessel():
    fields = _films().schema_.fields
    a = apply_derived_fields({"year": 2015, "awards": 2}, fields)["film_id"]
    b = apply_derived_fields({"year": 2015, "awards": 6}, fields)["film_id"]
    assert a is None  # frueher: beide 'a85e9db4851f7cd3'
    assert b is None


def test_validate_row_meldet_natural_key_missing_fuer_quotes_ohne_slug():
    pack = _quotes()
    values = apply_derived_fields({"text": "Zitat", "author": "Autor"}, pack.schema_.fields)
    result = validate_row(pack, values)
    assert result.accepted is False
    assert result.reasons == ["natural_key_missing"]


def test_validate_row_meldet_natural_key_missing_fuer_film_ohne_titel():
    pack = _films()
    values = apply_derived_fields({"year": 2015, "awards": 2}, pack.schema_.fields)
    result = validate_row(pack, values)
    assert result.accepted is False
    assert result.reasons == ["natural_key_missing"]


def test_einzelquelle_bleibt_unveraendert():
    fields = load_pack("books.toscrape.com", "book").schema_.fields
    from decimal import Decimal

    out = apply_derived_fields({"price": Money(Decimal("51.77"), "GBP")}, fields)
    assert out["currency"] == "GBP"
    assert out["price"] == Decimal("51.77")  # Money ist auf den Betrag ausgepackt
    assert apply_derived_fields({"price": None}, fields)["currency"] is None
