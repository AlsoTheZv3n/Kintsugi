"""DocumentMutation-Stubs: Baum-Edits auf der geparsten Seite (I1.6.1).

Deterministische Identitaets-Stubs; die konkreten Baum-Edits liefern #109 (M01-M09),
#110 (M08-Datumsvariante), #112 (M12), #113 (M13-M16) und #114 (N01-N03). Jede
Funktion greift spaeter am selectolax-Baum an, nie per Regex, mit festem Seed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.harness.mutations import ALL_SOURCES, MutationKind, mutation

if TYPE_CHECKING:
    from selectolax.lexbor import LexborHTMLParser

_DOC = MutationKind.DocumentMutation
_ESC = HarnessOutcome.escalated
_HEAL = HarnessOutcome.auto_healed
_NONE = HarnessOutcome.no_action


def _identity(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    return tree


# --- M01-M09, M12: echte Bruecke, mit Heiler auto_healed (docs/07) ----------------


@mutation(
    id="M01",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def m01_rename_class(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M01: Klassenname umbenannt (`.price_color` -> `.price_color_v2`). Impl #109."""
    return _identity(tree, seed)


@mutation(
    id="M02",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def m02_rotate_hash_class(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M02: Hash-Klasse rotiert (`css-1a2b3c` -> `css-9x8y7z`). Impl #109."""
    return _identity(tree, seed)


@mutation(
    id="M03",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def m03_wrapper_insert(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M03: zusaetzliches Wrapper-Div, Tiefe +1. Impl #109."""
    return _identity(tree, seed)


@mutation(
    id="M04",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def m04_reorder_siblings(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M04: Geschwisterreihenfolge getauscht, `nth-child` verschoben. Impl #109."""
    return _identity(tree, seed)


@mutation(
    id="M05",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def m05_swap_tag(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M05: Tag ausgetauscht (`span` -> `div`). Impl #109."""
    return _identity(tree, seed)


@mutation(
    id="M06",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def m06_split_field(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M06: Feld aufgespalten (`CHF 49.90` -> zwei Elemente). Impl #109."""
    return _identity(tree, seed)


@mutation(
    id="M07",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def m07_merge_fields(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M07: Felder zusammengefuehrt. Impl #109."""
    return _identity(tree, seed)


@mutation(
    id="M08",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def m08_change_format(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M08: Formatwechsel (`49.90` -> `49,90`; ISO-Datum -> `TT.MM.JJJJ`). Impl #109/#110."""
    return _identity(tree, seed)


@mutation(
    id="M09",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def m09_attr_instead_of_text(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M09: Attribut statt Textinhalt (`data-price="49.90"`). Impl #109."""
    return _identity(tree, seed)


@mutation(
    id="M12",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def m12_full_redesign(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M12: vollstaendiges Redesign, Struktur unkenntlich. Impl #112."""
    return _identity(tree, seed)


# --- M13-M16: fachliche Aenderung, immer escalated (nie Reparatur) ----------------


@mutation(
    id="M13",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_ESC,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.field_removed,),
)
def m13_remove_field(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M13: Feld vollstaendig entfernt. Impl #113."""
    return _identity(tree, seed)


@mutation(
    id="M14",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_ESC,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.schema_change,),
)
def m14_new_required_field(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M14: neues Pflichtfeld erschienen (Vertragserweiterung). Impl #113."""
    return _identity(tree, seed)


@mutation(
    id="M15",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_ESC,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.natural_key_broken,),
)
def m15_break_natural_key(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M15: Natural Key nicht mehr extrahierbar (korrumpiert Bestand). Impl #113."""
    return _identity(tree, seed)


@mutation(
    id="M16",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_ESC,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.enum_violation,),
)
def m16_enum_out_of_declaration(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """M16: Enum-Wert ausserhalb der Deklaration (Semantikaenderung). Impl #113."""
    return _identity(tree, seed)


# --- N01-N03: Negativfaelle, kein Handeln (no_action) -----------------------------


@mutation(
    id="N01",
    kind=_DOC,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.blocked,),
)
def n01_consent_wall(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """N01: Consent-Wall mit Status 200 statt Inhalt. Impl #114."""
    return _identity(tree, seed)


@mutation(
    id="N02",
    kind=_DOC,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.soft_404,),
)
def n02_soft_404(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """N02: Soft-404 mit Status 200. Impl #114."""
    return _identity(tree, seed)


@mutation(
    id="N03",
    kind=_DOC,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def n03_ab_reorder(tree: LexborHTMLParser, seed: int) -> LexborHTMLParser:
    """N03: A/B-Test, Inhalt identisch, Reihenfolge anders (kein echter Bruch). Impl #114."""
    return _identity(tree, seed)
