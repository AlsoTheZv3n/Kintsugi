"""Die Transform-Primitiven: strip, nfc, parse_currency, int_from_text, parse_date.

Alle registrieren sich in der Registry aus ``registry.py``. Nur Standard-
bibliothek (``html``, ``unicodedata``, ``decimal``, ``re``, ``datetime``). Kein
``float`` — Geldwerte wuerden sonst unreproduzierbar (ADR-009 Kontrakt 1).
"""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal

from kintsugi.transform.registry import register

# Nicht umbrechende / schmale Leerzeichen, die zu U+0020 werden:
# NBSP, schmales NBSP, Figure Space, Thin Space, Word Joiner.
_NBSP = (chr(0x00A0), chr(0x202F), chr(0x2007), chr(0x2009), chr(0x2060))

# Symbol bzw. ISO-Code -> ISO-4217. Symbole zuerst, dann Codes.
#
# Der Wertebereich ist bewusst **groesser** als der Pack-Enum [GBP, CHF, EUR, USD]
# (docs/02 §Beispiel): „erkannt" und „zugelassen" sind zwei Fragen. Welche Waehrung
# ein Pack annimmt, entscheidet sein ``enum`` — das kann aber nur verletzt werden,
# wenn der Parser eine fremde Waehrung ueberhaupt benennt. Kennt er nur die vier
# zugelassenen, wird aus `¥4,200` ein None (Fill-Rate-Miss) statt der
# ``enum_violation``, die docs/04 „immer Eskalation, nie Heilung" nennt, und der
# Enum-Check des Packs waere toter Code (M16).
SYMBOL_TO_ISO: dict[str, str] = {
    "£": "GBP",
    "€": "EUR",
    "$": "USD",
    "¥": "JPY",
    "GBP": "GBP",
    "EUR": "EUR",
    "USD": "USD",
    "CHF": "CHF",
    "JPY": "JPY",
}


@dataclass(frozen=True)
class Money:
    """Betrag und Waehrung. ``amount`` ist immer ``Decimal``, nie ``float``."""

    amount: Decimal
    currency: str


@register(
    "strip",
    in_type=str | None,
    out_type=str | None,
    failure_mode="Nie ein Fehler; leeres Ergebnis wird zu None statt ''.",
)
def strip(value: str | None) -> str | None:
    """Entschaerft HTML-Entities, normalisiert (NFKC) und kollabiert Whitespace.

    Ein leeres Ergebnis wird ``None``, nicht ``""``: ein Leerstring erfuellte
    still ``required: true`` und blaehte die Fill-Rate auf, die docs/02 „der
    eigentliche Wachhund" nennt.
    """
    if value is None:
        return None
    text = html.unescape(value)
    text = unicodedata.normalize("NFKC", text)
    for nbsp in _NBSP:
        text = text.replace(nbsp, " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


@register(
    "nfc",
    in_type=str | None,
    out_type=str | None,
    failure_mode="Nie ein Fehler; None geht unveraendert durch.",
)
def nfc(value: str | None) -> str | None:
    """Kanonische Unicode-Form (NFC) fuer jeden Payload-Wert vor dem payload_hash.

    Ohne sie erzeugt eine Quelle, die zwischen zerlegter (``e`` + U+0301) und
    zusammengesetzter (``é``) Form wechselt, fuer identische Daten verschiedene
    Hashes, schreibt eine unechte SCD-2-Zeile und bricht die Phase-0-DoD-Zusage
    „zweiter Lauf schreibt keine Duplikate". NFKC-Ausgabe ist bereits
    NFC-komponiert, also ist ``nfc`` nach ``strip`` ein No-op.
    """
    if value is None:
        return None
    return unicodedata.normalize("NFC", value)


@register(
    "parse_currency",
    in_type=str,
    out_type=Money,
    failure_mode="Ohne erkennbares Waehrungssymbol -> None (kein Fehler).",
)
def parse_currency(value: str | None) -> Money | None:
    """Parst ``£51.77`` in ``Money(Decimal('51.77'), 'GBP')``.

    Konstruiert nie ein ``float``. Ohne erkennbares Symbol -> ``None``, damit die
    Fill-Rate-Wache es sieht statt eines Stacktraces. currency wird nicht als
    eigenes Feld extrahiert, sondern via ``derived_from`` aus dem ``Money`` hier
    abgeleitet (ADR-013, F3).
    """
    if value is None:
        return None
    text = value.strip()

    currency: str | None = None
    for token, iso in SYMBOL_TO_ISO.items():
        if token in text:
            currency = iso
            break
    if currency is None:
        return None

    num = text
    for token in SYMBOL_TO_ISO:
        num = num.replace(token, "")
    for nbsp in _NBSP:
        num = num.replace(nbsp, "")
    # Apostroph ist der Schweizer Tausendertrenner.
    num = num.replace(" ", "").replace("'", "")

    num = _normalise_decimal_separators(num)
    try:
        amount = Decimal(num)
    except (InvalidOperation, ValueError):
        return None
    return Money(amount=amount, currency=currency)


def _normalise_decimal_separators(num: str) -> str:
    """Vereinheitlicht Punkt/Komma zu einem Decimal-tauglichen String.

    Kommen beide vor, ist das rechtere das Dezimaltrennzeichen. Kommt nur eines
    vor und folgen ihm genau drei Ziffern, ist es ein Tausendertrenner.
    """
    has_dot, has_comma = "." in num, "," in num
    if has_dot and has_comma:
        if num.rfind(".") > num.rfind(","):
            return num.replace(",", "")
        return num.replace(".", "").replace(",", ".")
    if has_comma:
        after = num.rsplit(",", 1)[1]
        thousands = len(after) == 3 and num.count(",") == 1
        return num.replace(",", "") if thousands else num.replace(",", ".")
    if has_dot:
        after = num.rsplit(".", 1)[1]
        if len(after) == 3 and num.count(".") == 1:
            return num.replace(".", "")
    return num


@register(
    "currency_from_symbol",
    in_type=Money,
    out_type=str,
    failure_mode="None -> None; sonst der ISO-Code des Money-Werts.",
)
def currency_from_symbol(value: Money | None) -> str | None:
    """Leitet currency aus dem ``Money`` von price ab (ADR-013 ``derived_from``).

    Der ``derived_from``-Block von currency nennt price als Quelle und diesen
    Transform. Da price nach ``[strip, parse_currency]`` ein ``Money`` ist,
    liefert dieser Transform dessen Waehrung — ohne die Symbolerkennung zu
    duplizieren.
    """
    return value.currency if value is not None else None


@register(
    "int_from_text",
    in_type=str,
    out_type=int,
    failure_mode="Ohne Zifferngruppe -> None (nie 0, nie ein Fehler).",
)
def int_from_text(value: str | None) -> int | None:
    """Erste Ganzzahl aus dem Text, sonst ``None``.

    ``"Out of stock"`` ergibt ``None``, nicht ``0`` — sonst taeuschte es einen
    echten Lagerbestand von null vor, statt die Fill-Rate von availability zu
    druecken.
    """
    if value is None:
        return None
    match = re.search(r"-?\d+", value)
    return int(match.group()) if match else None


@register(
    "sha256_slug",
    in_type=str,
    out_type=str,
    failure_mode="None -> None; sonst der hexadezimale sha256 des NFC-Texts.",
)
def sha256_slug(value: str | None) -> str | None:
    """Stabiler Hash-Slug fuer abgeleitete Natural Keys (ADR-013, quotes-Pack).

    Der ``derived_from``-Schritt fuegt die Quellfelder (z. B. author, text)
    zusammen und reicht sie hier herein; das NFC macht den Hash unabhaengig von
    der Unicode-Normalform der Quelle.
    """
    if value is None:
        return None
    normalised = unicodedata.normalize("NFC", value)
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


@register(
    "natural_key_16",
    in_type=str,
    out_type=str,
    failure_mode="None -> None; sonst die ersten 16 Hex des sha256.",
)
def natural_key_16(value: str | None) -> str | None:
    """16-Hex-Slug fuer zusammengesetzte, abgeleitete Natural Keys (ADR-013).

    Der ``derived_from``-Schritt fuegt die Quellfelder mit U+001F (Unit Separator,
    == ``derive._COMPOSITE_SEP``) zusammen und reicht sie herein. Diese Primitive
    macht den Schluessel unabhaengig von

    - der Unicode-Normalform (NFC), damit dieselbe Zeichenkette in NFD und NFC
      einen identischen Schluessel ergibt;
    - Rand-Whitespace jedes Segments und kollabierten internen Whitespace-Laeufen,
      damit „dasselbe Zitat mit abweichendem Umgebungs-Whitespace" (docs/02
      §Feldsemantik, quotes) auf **eine** id faellt.

    Sie liefert die ersten 16 Hexziffern des sha256; 64 Bit reichen fuer die
    Sandkasten-Kardinalitaeten (quotes ~100, oscar_film ~75) kollisionsfrei, das
    Muster ist ``^[a-f0-9]{16}$``. Der U+001F-Trenner verhindert die Kollision
    ("ab","c") == ("a","bc"), die trennerloses Verketten haette; Whitespace um den
    Trenner wird entfernt, damit ein Segment mit und ohne Rand-Whitespace denselben
    Schluessel ergibt.
    """
    if value is None:
        return None
    text = unicodedata.normalize("NFC", value)
    # Whitespace um den U+001F-Trenner tilgen, dann interne Laeufe kollabieren:
    # so wird der Rand-Whitespace jedes Segments getrennt (nicht ueber den Trenner
    # hinweg) normalisiert. \x1f ist selbst kein \s, der zweite Lauf laesst ihn stehen.
    text = re.sub(r"\s*\x1f\s*", "\x1f", text)
    text = re.sub(r"\s+", " ", text).strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# --- Datum --------------------------------------------------------------------

DateOrder = Literal["dmy", "mdy"]

# Die deklarierte, geordnete Formatliste von ``parse_date``. Die Reihenfolge ist
# Teil des Vertrags: das erste passende Format gewinnt, kein Raten danach.
DATE_FORMATS: tuple[str, ...] = (
    "ISO-8601 mit Offset",
    "ISO-8601 ohne Offset",
    "DD.MM.YYYY",
    "DD/MM/YYYY",
    "YYYY/MM/DD",
)

_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ].+)?$")
_DOTTED_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")
_SLASH_DMY_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_SLASH_YMD_RE = re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$")


def _utc(year: int, month: int, day: int) -> datetime | None:
    try:
        return datetime(year, month, day, tzinfo=UTC)
    except ValueError:  # kalendarisch ungueltig (31.02.) -> kein Datum, kein Fehler
        return None


@register(
    "parse_date",
    in_type=str | None,
    out_type=datetime | None,
    failure_mode=(
        "Unparsbar oder kalendarisch ungueltig -> None (nie ein Fehler). "
        "Formate in dieser Reihenfolge: ISO-8601 mit und ohne Offset, DD.MM.YYYY, "
        "DD/MM/YYYY, YYYY/MM/DD. Mehrdeutigkeit: ein Wert, der sowohl DD/MM/YYYY als "
        "auch MM/DD/YYYY sein kann, wird allein ueber die Quellen-Option date_order "
        "(dmy | mdy, Default dmy) entschieden — kein Schnueffeln am Wert. Ein Ergebnis "
        "ohne Zeitzone gilt als UTC; die Rueckgabe ist immer tz-aware UTC."
    ),
    options=("date_order",),
)
def parse_date(value: str | None, *, date_order: DateOrder = "dmy") -> datetime | None:
    """Parst ein Datum in ein tz-awares UTC-``datetime``, sonst ``None``.

    docs/01-architecture.md §Normalization („Datum mit Zeitzone"). Ein naives
    Ergebnis wird als UTC lokalisiert, ein Wert mit Offset nach UTC umgerechnet —
    zwei Schreibweisen desselben Zeitpunkts ergeben so denselben ``payload_hash``.

    Unparsbares liefert ``None`` und wirft nie: der Fehltreffer soll als
    Fill-Rate-Einbruch auffallen, nicht als Stacktrace. ``31/02/2026`` ist
    kalendarisch ungueltig und damit ebenfalls ``None``.

    ``date_order`` entscheidet **allein** ueber ``03/04/2026``: ``dmy`` liest den
    3. April, ``mdy`` den 4. Maerz. Es gibt bewusst keine Heuristik („der zweite
    Teil ist groesser als 12, also …") — die liesse denselben Selektor je nach
    Tagesdatum zwischen zwei Lesarten kippen.
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None

    if _ISO_RE.match(text):
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)

    match = _DOTTED_RE.match(text)
    if match:
        day, month, year = (int(part) for part in match.groups())
        return _utc(year, month, day)

    match = _SLASH_DMY_RE.match(text)
    if match:
        first, second, year = (int(part) for part in match.groups())
        day, month = (first, second) if date_order == "dmy" else (second, first)
        return _utc(year, month, day)

    match = _SLASH_YMD_RE.match(text)
    if match:
        year, month, day = (int(part) for part in match.groups())
        return _utc(year, month, day)

    return None
