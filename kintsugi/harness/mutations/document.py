"""DocumentMutations: Edits am geparsten Dokument (I1.6.2, M01-M09).

docs/07-test-targets.md §Mutationskatalog, Tabelle „Echte Brueche". Jede Mutation
greift am **geparsten** Dokument an — am selectolax-Baum oder an der geparsten
JSON-Nutzlast (``carriers.py``) —, nie per Regex ueber den Seitentext, und holt ihr
Ziel aus den Lokatoren des aktiven Packs. Derselbe Bruch, zwei Traeger:

==== ============================ =====================================
id   DOM (css, books)             JSON (embedded_json/xhr, quotes, scrapethissite)
==== ============================ =====================================
M01  Klasse umbenannt             Schluessel umbenannt
M02  Hash-Klasse rotiert          Hash-Schluessel rotiert
M03  Wrapper-Element, Tiefe +1    Wrapper-Objekt, Tiefe +1
M04  Geschwister getauscht        Geschwisterwerte getauscht
M05  Tag ausgetauscht             Knotentyp ausgetauscht (Skalar -> Liste)
M06  Feld in zwei Elemente        Feld in zwei Schluessel
M07  zwei Felder zusammengefuehrt zwei Schluessel zusammengefuehrt
M08  Format gewechselt            Format gewechselt
M09  Attribut statt Text          Nebenschluessel statt Wert
==== ============================ =====================================

**Vorbedingungen werden hergestellt, nie uebersprungen.** Keine der drei Quellen
traegt CSS-in-JS-Klassen, also baut M02 erst die Hash-Klasse ein (und ein Pack, das
sie adressiert) und rotiert sie dann; M09 materialisiert erst das Attribut aus dem
aktuellen Text. Was eine Mutation dabei am Pack oder an der Seite vorbereitet, gibt
sie als ``MutationResult.pack`` / ``.baseline`` zurueck.

**Zielwahl** (``pick_target``): Felder am Natural Key werden gemieden — sonst waere
jeder Fall ein M15. Einzige Ausnahme ist M04 auf einem DOM-Traeger: positionsabhaengig
adressiert ist bei books nur der Schluessel selbst (``tr:nth-child(1) td``), und
genau diese Abhaengigkeit will M04 brechen.

**F3:** ``currency`` hat keine eigene Quelle, sie faellt aus dem ``Money`` von
``price``. M06 und M08 treffen deshalb ``currency`` mit, ohne dass irgendwo ein
currency-Lokator nachgeschlagen wuerde — ``dependents`` liest ``derived_from``.

M13-M16 sind die fachlichen Aenderungen (#113), die auch mit Heiler eskalieren.
N01-N03 stehen hier noch als Identitaets-Stubs (#114); M12 ist ein handgeschriebener
Corpus und liegt in ``redesign.py``.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import TYPE_CHECKING

from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.harness.mutations import ALL_SOURCES, MutationKind, MutationResult, mutation
from kintsugi.harness.mutations.carriers import (
    DomDoc,
    JsonDoc,
    MutationNotApplicable,
    Target,
    carrier_of,
    dependents,
    key_fields,
    last_segment,
    locators,
    open_doc,
    pick_target,
)
from kintsugi.packs.model import SitePack

if TYPE_CHECKING:
    from selectolax.lexbor import LexborNode

    from kintsugi.harness.pages import Page

_DOC = MutationKind.DocumentMutation
_ESC = HarnessOutcome.escalated
_HEAL = HarnessOutcome.auto_healed
_NONE = HarnessOutcome.no_action

_FILL = (IncidentKind.fill_rate_drop,)
_DRIFT = (IncidentKind.range_violation,)

# Die zwei Teil-Mutationen von M08 (docs/07) plus der Rueckfall fuer Quellen, deren
# Pack weder ein Zahlen- noch ein Datumsfeld rendert (quotes): dort wechselt das
# Textlayout des Zielfelds. Welche Variante auf welcher Quelle greift, sagt
# ``m08_variant`` — nichts wird stillschweigend uebersprungen.
M08_DECIMAL = "decimal_separator"
M08_DATE = "iso_to_dotted"
M08_TEXT = "text_layout"

_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
_POSITIONAL_RE = re.compile(r":(?:nth-child|nth-of-type|nth-last-child|first-child|last-child)")
_CLASS_RE = re.compile(r"\.(-?[_a-zA-Z][\w-]*)")
_TAG_RE = re.compile(r"^[a-zA-Z][\w-]*")
_SWAP_TAG = {"p": "div", "span": "div", "div": "section", "h1": "h2", "td": "th", "li": "div"}


# --- Selektor-Zerlegung (am Selektor-String des Packs, nicht am HTML) ---------------


def _compounds(selector: str) -> list[tuple[str, str, int]]:
    """Zerlegt einen Selektor in ``(Kombinator, Compound, Endoffset)``.

    Klammern (``:nth-child(2n+1)``, ``[data-x="a b"]``) werden nicht gespalten.
    """
    out: list[tuple[str, str, int]] = []
    depth = 0
    start: int | None = None
    combinator = ""
    for index, char in enumerate(selector):
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        boundary = depth == 0 and (char.isspace() or char in ">+~")
        if boundary:
            if start is not None:
                out.append((combinator or " ", selector[start:index], index))
                start = None
                combinator = ""
            if char in ">+~":
                combinator = char
        elif start is None:
            start = index
    if start is not None:
        out.append((combinator or " ", selector[start:], len(selector)))
    return out


def _subject(selector: str) -> tuple[str, str]:
    combinator, compound, _ = _compounds(selector)[-1]
    return combinator, compound


def _subject_class(selector: str) -> str | None:
    found = _CLASS_RE.findall(_subject(selector)[1])
    return str(found[0]) if found else None


def _subject_tag(selector: str) -> str | None:
    match = _TAG_RE.match(_subject(selector)[1])
    return match.group() if match else None


def _positional_prefix(selector: str) -> str | None:
    """Der Selektor bis einschliesslich des ersten positionsabhaengigen Compounds."""
    for _, compound, end in _compounds(selector):
        if _POSITIONAL_RE.search(compound):
            return selector[:end]
    return None


# --- kleine Werkzeuge ---------------------------------------------------------------


def _token(seed: int, *parts: str) -> str:
    """Sechs Hex-Zeichen, deterministisch aus Seed und Kontext."""
    return hashlib.sha256(":".join((str(seed), *parts)).encode("utf-8")).hexdigest()[:6]


def _with_locator(pack: SitePack, field: str, locator: str) -> SitePack:
    """Das Pack mit ersetztem Lokator fuer ``field`` in der ersten Quelle."""
    data = pack.model_dump(by_alias=True)
    fields = data["extract"]["sources"][0]["fields"]
    if isinstance(fields[field], dict):
        fields[field]["selector"] = locator
    else:
        fields[field] = locator
    return SitePack.model_validate(data)


def _rename_key(parent: dict[str, object], old: str, new: str, value: object = ...) -> None:
    """Benennt ``old`` in ``new`` um und haelt die Schluesselreihenfolge."""
    items = list(parent.items())
    parent.clear()
    for key, current in items:
        if key == old:
            parent[new] = current if value is ... else value
        else:
            parent[key] = current


def _replace_key(parent: dict[str, object], old: str, new: dict[str, object]) -> None:
    """Ersetzt ``old`` an Ort und Stelle durch die Eintraege aus ``new``."""
    items = list(parent.items())
    parent.clear()
    for key, current in items:
        if key == old:
            parent.update(new)
        else:
            parent[key] = current


def _swap_class(node: LexborNode, old: str, new: str) -> None:
    """Ersetzt das Klassen-Token ``old`` durch ``new`` und laesst die uebrigen stehen."""
    classes = (node.attributes.get("class") or "").split()
    node.attrs["class"] = " ".join(new if name == old else name for name in classes)


def _set_text(node: LexborNode, text: str) -> None:
    for child in list(node.iter(include_text=True)):
        child.decompose()
    if text:
        node.insert_child(text)


def _replace_node(node: LexborNode, *replacements: LexborNode) -> None:
    """Setzt Kopien der ``replacements`` vor ``node`` und entfernt ``node``."""
    for replacement in replacements:
        node.insert_before(replacement)
    node.decompose()


def _element_sibling(node: LexborNode) -> LexborNode | None:
    for direction in ("next", "prev"):
        other = getattr(node, direction)
        while other is not None and not other.is_element_node:
            other = getattr(other, direction)
        if other is not None:
            return other  # type: ignore[no-any-return]
    return None


def _split_text(text: str) -> tuple[str, str]:
    """Teilt einen Wert in zwei Teile: Einheit/Zahl, sonst am letzten Leerraum."""
    match = re.match(r"^(\D+?)\s*(\d.*)$", text)
    if match:
        return match.group(1).strip(), match.group(2)
    if " " in text.strip():
        head, tail = text.strip().rsplit(" ", 1)
        return head, tail
    middle = max(len(text) // 2, 1)
    return text[:middle], text[middle:]


def _json_sibling(pack: SitePack, target: Target, parent: dict[str, object]) -> str | None:
    """Ein skalarer Nachbarschluessel im selben Objekt, der nicht am Natural Key haengt."""
    parent_path, own = last_segment(target.locator)
    protected = {own}
    for name in key_fields(pack):
        other = locators(pack).get(name)
        if other is None:
            continue
        other_parent, other_key = last_segment(other.locator)
        if other_parent == parent_path:
            protected.add(other_key)
    for key, value in parent.items():
        if key not in protected and isinstance(value, (str, int, float)):
            return key
    return None


def _fields_at(pack: SitePack, target: Target, key: str) -> tuple[str, ...]:
    """Felder, deren Lokator den Nachbarschluessel ``key`` im selben Objekt adressiert."""
    parent_path, _ = last_segment(target.locator)
    out: list[str] = []
    for name, other in locators(pack).items():
        if name not in pack.schema_.fields:
            continue
        try:
            other_parent, other_key = last_segment(other.locator)
        except MutationNotApplicable:
            continue
        if other_parent == parent_path and other_key == key:
            out.append(name)
    return tuple(out)


def _merge_partner(pack: SitePack, target: Target) -> Target:
    """Das naechste Nicht-Schluessel-Feld nach ``target`` in Schema-Reihenfolge (zyklisch)."""
    located = locators(pack)
    protected = key_fields(pack)
    names = [n for n in pack.schema_.fields if n in located and n not in protected]
    if target.field not in names or len(names) < 2:
        raise MutationNotApplicable(f"{pack.domain}: kein zweites Feld zum Zusammenfuehren")
    return located[names[(names.index(target.field) + 1) % len(names)]]


def _affected(pack: SitePack, *fields: str) -> tuple[str, ...]:
    out: list[str] = []
    for name in fields:
        for item in (name, *dependents(pack, name)):
            if item not in out:
                out.append(item)
    return tuple(out)


def _result(
    pack: SitePack,
    baseline: Page,
    doc: DomDoc | JsonDoc,
    target: Target,
    fields: tuple[str, ...],
    signals: tuple[IncidentKind, ...] = _FILL,
    **detail: str,
) -> MutationResult:
    return MutationResult(
        page=doc.render(),
        pack=pack,
        baseline=baseline,
        target=target,
        affected_fields=fields,
        expected_signals=signals,
        detail=detail,
    )


def _stub(pack: SitePack, page: Page, issue: str) -> MutationResult:
    """Identitaet, bis das genannte Issue den Bruch liefert (nicht anwendbar markiert)."""
    return MutationResult(
        page=page,
        pack=pack,
        baseline=page,
        target=None,
        affected_fields=(),
        expected_signals=(),
        applicable=False,
        detail={"stub": issue},
    )


def _need(nodes: list[LexborNode], target: Target, page: Page) -> list[LexborNode]:
    if not nodes:
        raise MutationNotApplicable(f"{page.url}: Lokator {target.locator!r} trifft nichts")
    return nodes


# --- M01-M09: echte Brueche, mit Heiler auto_healed (docs/07) -----------------------


@mutation(
    id="M01",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=_FILL,
)
def m01_rename_class(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M01: Klassenname umbenannt (`.price_color` -> `.price_color_v2`)."""
    del seed
    doc = open_doc(pack, page)
    if isinstance(doc, DomDoc):
        target = pick_target(
            pack, prefer=("decimal",), where=lambda t: _subject_class(t.locator) is not None
        )
        old = _subject_class(target.locator)
        assert old is not None
        for node in _need(doc.nodes(target.locator), target, page):
            _swap_class(node, old, f"{old}_v2")
        return _result(pack, page, doc, target, _affected(pack, target.field), renamed=old)
    target = pick_target(pack, prefer=("decimal",))
    for parent, key in list(doc.matches(target)):
        _rename_key(parent, key, f"{key}_v2")
    return _result(pack, page, doc, target, _affected(pack, target.field))


@mutation(
    id="M02",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=_FILL,
)
def m02_rotate_hash_class(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M02: Hash-Klasse rotiert (`css-1a2b3c` -> `css-9x8y7z`).

    Vorbedingung selbst hergestellt: das Ziel bekommt erst eine Hash-Klasse (bzw.
    einen Hash-Schluessel), und das Pack adressiert sie. Der Bruch ist die Rotation.
    """
    doc = open_doc(pack, page)
    if isinstance(doc, DomDoc):
        target = pick_target(
            pack, prefer=("decimal",), where=lambda t: _subject_class(t.locator) is not None
        )
    else:
        target = pick_target(pack, prefer=("decimal",))
    before = "css-" + _token(seed, pack.domain, target.field, "a")
    after = "css-" + _token(seed, pack.domain, target.field, "b")
    if after == before:  # 1 zu 16 Millionen; die Rotation muss den Wert trotzdem aendern
        after = "css-" + _token(seed, pack.domain, target.field, "c")

    if isinstance(doc, DomDoc):
        old = _subject_class(target.locator)
        assert old is not None
        nodes = _need(doc.nodes(target.locator), target, page)
        for node in nodes:
            _swap_class(node, old, before)
        head, _, tail = target.locator.rpartition(f".{old}")
        hashed = Target(target.field, f"{head}.{before}{tail}", "dom")
        case_pack = _with_locator(pack, target.field, hashed.locator)
        baseline = doc.render()
        for node in doc.nodes(hashed.locator):
            _swap_class(node, before, after)
    else:
        parent_path, _ = last_segment(target.locator)
        hashed = Target(target.field, f"{parent_path}['{before}']", "json")
        for parent, key in list(doc.matches(target)):
            _rename_key(parent, key, before)
        case_pack = _with_locator(pack, target.field, hashed.locator)
        baseline = doc.render()
        for parent, key in list(doc.matches(hashed)):
            _rename_key(parent, key, after)
    return _result(
        case_pack,
        baseline,
        doc,
        hashed,
        _affected(pack, target.field),
        hash_before=before,
        hash_after=after,
    )


@mutation(
    id="M03",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=_FILL,
)
def m03_wrapper_insert(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M03: zusaetzlicher Wrapper, Tiefe +1.

    Im DOM bricht ein Wrapper nur einen Selektor mit Kind-Kombinator (``a > b``);
    das Ziel ist deshalb das erste Feld, dessen Subjekt so adressiert ist.
    """
    doc = open_doc(pack, page)
    name = "wrap-" + _token(seed, pack.domain, "m03")
    if isinstance(doc, DomDoc):
        target = pick_target(pack, where=lambda t: _subject(t.locator)[0] == ">")
        for node in _need(doc.nodes(target.locator), target, page):
            wrapper = doc.tree.create_node("div")
            wrapper.attrs["class"] = name
            wrapper.insert_child(node)
            _replace_node(node, wrapper)
        return _result(pack, page, doc, target, _affected(pack, target.field))
    target = pick_target(pack, prefer=("decimal",))
    for parent, key in list(doc.matches(target)):
        _replace_key(parent, key, {name.replace("-", "_"): {key: parent[key]}})
    return _result(pack, page, doc, target, _affected(pack, target.field))


@mutation(
    id="M04",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(*_FILL, *_DRIFT),
)
def m04_reorder_siblings(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M04: Geschwisterreihenfolge getauscht, ``nth-child`` verschoben.

    DOM: das positionsabhaengig adressierte Element tauscht den Platz mit seinem
    Nachbarn — der Selektor trifft danach die falsche Zelle. JSON kennt keine
    Position fuer Schluessel; dort wandern die **Werte** zweier Nachbarschluessel,
    was denselben Effekt hat: der Lokator liefert den Wert des Nachbarn.
    """
    del seed
    doc = open_doc(pack, page)
    if isinstance(doc, DomDoc):
        target = pick_target(
            pack, allow_key=True, where=lambda t: _positional_prefix(t.locator) is not None
        )
        prefix = _positional_prefix(target.locator)
        assert prefix is not None
        for node in _need(doc.nodes(prefix), target, page):
            sibling = _element_sibling(node)
            if sibling is None:
                raise MutationNotApplicable(f"{page.url}: {prefix!r} hat kein Geschwister")
            sibling.insert_after(node)
            node.decompose()
        return _result(pack, page, doc, target, _affected(pack, target.field))
    target = pick_target(pack, prefer=("decimal",))
    swapped: str | None = None
    for parent, key in list(doc.matches(target)):
        sibling_key = _json_sibling(pack, target, parent)
        if sibling_key is None:
            raise MutationNotApplicable(f"{page.url}: kein tauschbarer Nachbar fuer {key!r}")
        parent[key], parent[sibling_key] = parent[sibling_key], parent[key]
        swapped = sibling_key
    fields = _affected(pack, target.field, *(_fields_at(pack, target, swapped) if swapped else ()))
    return _result(pack, page, doc, target, fields, _DRIFT, swapped_with=swapped or "")


@mutation(
    id="M05",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=_FILL,
)
def m05_swap_tag(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M05: Tag ausgetauscht (`span` -> `div`); JSON: Skalar wird zur Liste."""
    del seed
    doc = open_doc(pack, page)
    if isinstance(doc, DomDoc):
        target = pick_target(
            pack, prefer=("decimal",), where=lambda t: _subject_tag(t.locator) is not None
        )
        old = _subject_tag(target.locator)
        assert old is not None
        new_tag = _SWAP_TAG.get(old, "div")
        for node in _need(doc.nodes(target.locator), target, page):
            replacement = doc.tree.create_node(new_tag)
            for name, value in node.attributes.items():
                replacement.attrs[name] = value or ""
            for child in node.iter(include_text=True):
                replacement.insert_child(child)
            _replace_node(node, replacement)
        return _result(pack, page, doc, target, _affected(pack, target.field), tag=new_tag)
    target = pick_target(pack, prefer=("decimal",))
    for parent, key in list(doc.matches(target)):
        parent[key] = [parent[key]]
    return _result(pack, page, doc, target, _affected(pack, target.field))


@mutation(
    id="M06",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=_FILL,
)
def m06_split_field(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M06: Feld aufgespalten (`CHF 49.90` -> zwei Elemente). Trifft ``currency`` mit (F3)."""
    del seed
    doc = open_doc(pack, page)
    target = pick_target(pack, prefer=("decimal",))
    if isinstance(doc, DomDoc):
        base = _subject_class(target.locator) or target.field
        for node in _need(doc.nodes(target.locator), target, page):
            head, tail = _split_text(node.text(strip=True))
            parts = []
            for suffix, text in (("unit", head), ("value", tail)):
                part = doc.tree.create_node("span")
                part.attrs["class"] = f"{base}-{suffix}"
                part.insert_child(text)
                parts.append(part)
            _replace_node(node, *parts)
        return _result(pack, page, doc, target, _affected(pack, target.field))
    for parent, key in list(doc.matches(target)):
        value = parent[key]
        if isinstance(value, str):
            head, tail = _split_text(value)
            _replace_key(parent, key, {f"{key}_1": head, f"{key}_2": tail})
        else:
            _replace_key(parent, key, {f"{key}_value": value, f"{key}_unit": "count"})
    return _result(pack, page, doc, target, _affected(pack, target.field))


@mutation(
    id="M07",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=_FILL,
)
def m07_merge_fields(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M07: zwei Felder in einen Knoten zusammengefuehrt."""
    doc = open_doc(pack, page)
    target = pick_target(pack, prefer=("decimal",))
    if isinstance(doc, DomDoc):
        other = _merge_partner(pack, target)
        first = _need(doc.nodes(target.locator), target, page)
        second = _need(doc.nodes(other.locator), other, page)
        for node, partner in zip(first, second, strict=False):
            merged = doc.tree.create_node("p")
            merged.attrs["class"] = "merged-" + _token(seed, pack.domain, "m07")
            merged.insert_child(f"{node.text(strip=True)} · {partner.text(strip=True)}")
            partner.decompose()
            _replace_node(node, merged)
        return _result(pack, page, doc, target, _affected(pack, target.field, other.field))
    merged_with: str | None = None
    for parent, key in list(doc.matches(target)):
        sibling_key = _json_sibling(pack, target, parent)
        if sibling_key is None:
            raise MutationNotApplicable(f"{page.url}: kein Nachbar zum Zusammenfuehren")
        joined = f"{parent[key]} / {parent.pop(sibling_key)}"
        _rename_key(parent, key, f"{key}_{sibling_key}", joined)
        merged_with = sibling_key
    fields = _affected(
        pack, target.field, *(_fields_at(pack, target, merged_with) if merged_with else ())
    )
    return _result(pack, page, doc, target, fields, merged_with=merged_with or "")


# Das Feld, das die Datumsvariante auf einer Quelle ohne eigenes Datumsfeld
# herstellt, und der Zeitpunkt, den sie rendert: ein Abendtermin mit Offset. Die
# gepunktete Schreibweise verliert Uhrzeit **und** Offset — der geparste Wert
# weicht damit vom Soll ab, obwohl ``parse_date`` beide Schreibweisen liest.
M08_DATE_FIELD = "released_at"
_M08_ISO = "{year:04d}-02-28T20:30:00-08:00"


def _datetime_target(pack: SitePack) -> Target | None:
    """Das erste deklarierte ``datetime``-Feld mit Lokator, falls das Pack eines hat."""
    located = locators(pack)
    for name, schema in pack.schema_.fields.items():
        if schema.type == "datetime" and name in located:
            return located[name]
    return None


def _year_anchor(pack: SitePack) -> Target | None:
    """Ein Integer-Feld, dessen ``sane_range`` ein Kalenderjahr ist (1000..3000).

    Keine der drei Phase-1-Quellen rendert ein Datum; die einzige Zeitangabe ist das
    ``year`` der Oscar-Filme. Die Datumsvariante leitet ihr ISO-Datum daraus ab — und
    stellt damit ihre Vorbedingung selbst her, statt auf den Quellen ohne Datum
    uebersprungen zu werden.
    """
    if carrier_of(pack) != "json":
        return None
    located = locators(pack)
    for name, schema in pack.schema_.fields.items():
        bounds = schema.sane_range
        if schema.type != "integer" or name not in located or bounds is None:
            continue
        if bounds[0] >= 1000 and bounds[1] <= 3000:
            return located[name]
    return None


def m08_variant(pack: SitePack) -> str:
    """Welche Teil-Mutation von M08 auf dem Pack greift (im Katalog festgehalten).

    - ``iso_to_dotted``: das Pack deklariert ein ``datetime``-Feld — oder traegt
      ein Kalenderjahr, aus dem die Mutation ein ISO-Datum herstellt.
    - ``decimal_separator``: sonst, wenn das Zielfeld eine Zahl rendert.
    - ``text_layout``: wo es weder Datum noch Zahl gibt (quotes).
    """
    if _datetime_target(pack) is not None or _year_anchor(pack) is not None:
        return M08_DATE
    target = pick_target(pack, prefer=("decimal", "integer"))
    kind = pack.schema_.fields[target.field].type
    return M08_DECIMAL if kind in ("decimal", "integer") else M08_TEXT


def _iso_to_dotted(text: str) -> str:
    """`2026-03-04T10:00:00+01:00` -> `04.03.2026` (TT.MM.JJJJ)."""
    moment = datetime.fromisoformat(text.strip())
    return f"{moment.day:02d}.{moment.month:02d}.{moment.year:04d}"


def _with_datetime_field(pack: SitePack, path: str) -> SitePack:
    """Das Pack um ein optionales ``datetime``-Feld erweitert (``[strip, parse_date]``)."""
    data = pack.model_dump(by_alias=True)
    source = data["extract"]["sources"][0]
    source["fields"][M08_DATE_FIELD] = path
    source["transforms"][M08_DATE_FIELD] = ["strip", "parse_date"]
    data["schema"]["fields"][M08_DATE_FIELD] = {
        "type": "datetime",
        "required": False,
        "min_fill_rate": 0.0,
    }
    return SitePack.model_validate(data)


def _m08_date(pack: SitePack, page: Page) -> MutationResult:
    """Die Datumsvariante: ISO-Datum -> ``TT.MM.JJJJ``."""
    doc = open_doc(pack, page)
    target = _datetime_target(pack)
    case_pack, baseline, synthesised = pack, page, ""
    if target is None:
        anchor = _year_anchor(pack)
        if anchor is None or not isinstance(doc, JsonDoc):
            raise MutationNotApplicable(f"{pack.domain}: kein Datum und kein Kalenderjahr")
        parent_path, _ = last_segment(anchor.locator)
        target = Target(M08_DATE_FIELD, f"{parent_path}.{M08_DATE_FIELD}", "json")
        for parent, key in list(doc.matches(anchor)):
            parent[M08_DATE_FIELD] = _M08_ISO.format(year=int(str(parent[key])))
        case_pack = _with_datetime_field(pack, target.locator)
        baseline = doc.render()
        synthesised = f"{M08_DATE_FIELD} aus {anchor.field}"
    if isinstance(doc, DomDoc):
        for node in _need(doc.nodes(target.locator), target, page):
            _set_text(node, _iso_to_dotted(node.text(strip=True)))
    else:
        for parent, key in list(doc.matches(target)):
            parent[key] = _iso_to_dotted(str(parent[key]))
    return _result(
        case_pack,
        baseline,
        doc,
        target,
        _affected(case_pack, target.field),
        _DRIFT,
        variant=M08_DATE,
        synthesised=synthesised,
    )


def _decimal_comma(text: str) -> str | None:
    """`£51.77` -> `51,77`: deutsches Zahlenformat, das Symbol steht nicht mehr am Wert."""
    match = _NUMBER_RE.search(text)
    if match is None:
        return None
    number = match.group()
    return number.replace(".", ",") if "." in number else f"{number},0"


@mutation(
    id="M08",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=(*_FILL, *_DRIFT),
    variants=(M08_DECIMAL, M08_DATE),
)
def m08_change_format(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M08: Formatwechsel (`49.90` -> `49,90`; ISO-Datum -> `TT.MM.JJJJ`).

    Der Dezimaltrenner-Wechsel rendert den Wert im deutschen Zahlenformat **ohne**
    Waehrungszeichen (`£51.77` -> `51,77`) — so steht er im Katalog, und nur so trifft
    er auch ``currency`` (F3): ``parse_currency`` toleriert ein blosses Komma, findet
    aber ohne Symbol keine Waehrung mehr.

    Die Datumsvariante (#110) greift, wo das Pack ein ``datetime``-Feld deklariert —
    oder ein Kalenderjahr traegt, aus dem sie ihr Datum selbst herstellt
    (``m08_variant``). ``parse_date`` liest beide Schreibweisen; der Bruch ist, dass
    die gepunktete Uhrzeit und Offset verliert und der Wert vom Soll wegdriftet.
    """
    del seed
    variant = m08_variant(pack)
    if variant == M08_DATE:
        return _m08_date(pack, page)
    doc = open_doc(pack, page)
    target = pick_target(pack, prefer=("decimal", "integer"))
    fields = _affected(pack, target.field)
    if isinstance(doc, DomDoc):
        for node in _need(doc.nodes(target.locator), target, page):
            rewritten = _decimal_comma(node.text(strip=True))
            if rewritten is None:
                raise MutationNotApplicable(f"{page.url}: {target.field} traegt keine Zahl")
            _set_text(node, rewritten)
        return _result(pack, page, doc, target, fields, variant=variant)
    for parent, key in list(doc.matches(target)):
        value = parent[key]
        if variant == M08_DECIMAL:
            parent[key] = _decimal_comma(str(value)) or str(value)
        else:
            head, _, tail = str(value).strip().rpartition(" ")
            parent[key] = f"{tail}, {head}" if head else f"{tail},"
    signals = _FILL if variant == M08_DECIMAL else _DRIFT
    return _result(pack, page, doc, target, fields, signals, variant=variant)


@mutation(
    id="M09",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_HEAL,
    applies_to=ALL_SOURCES,
    expected_signals=_FILL,
)
def m09_attr_instead_of_text(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M09: Attribut statt Textinhalt (`data-price="49.90"`).

    Vorbedingung selbst hergestellt: das Attribut wird erst aus dem aktuellen Text
    materialisiert, dann der Textknoten geleert. Der Lokator trifft weiter — aber leer.
    """
    del seed
    doc = open_doc(pack, page)
    target = pick_target(pack, prefer=("decimal",))
    attr = f"data-{target.field}"
    if isinstance(doc, DomDoc):
        for node in _need(doc.nodes(target.locator), target, page):
            text = node.text(strip=True)
            number = _NUMBER_RE.search(text)
            node.attrs[attr] = number.group() if number else text
            _set_text(node, "")
    else:
        for parent, key in list(doc.matches(target)):
            value = parent[key]
            _replace_key(parent, key, {key: None, f"data-{key}": value})
    return _result(pack, page, doc, target, _affected(pack, target.field), attribute=attr)


# --- M13-M16: fachliche Aenderung, immer escalated (nie Reparatur) ----------------
#
# docs/04-self-healing.md §„Was niemals automatisch geheilt wird": das sind
# Schemaentscheidungen, keine Reparaturen. Beide Erwartungsspalten stehen deshalb
# auf ``escalated`` — auch mit Heiler.

# Das Feld, das M14 neu auf die Seite setzt, und das Feld, das M16 auf Quellen ohne
# Enum-Feld erst herstellt (Vorbedingung), samt Deklaration und Verletzung.
M14_FIELD = "reference_code"
M16_FIELD = "language"
_M16_ENUM = ["en", "de", "fr"]
_M16_FOREIGN = "ja"
_M16_SYMBOL = "¥"  # parse_currency erkennt JPY; kein Phase-1-Pack laesst es zu


def _optional_first(pack: SitePack) -> Target:
    """Das erste optionale Nicht-Schluessel-Feld, sonst das erste ueberhaupt."""
    located = locators(pack)
    protected = key_fields(pack)
    names = [n for n in pack.schema_.fields if n in located and n not in protected]
    if not names:
        raise MutationNotApplicable(f"{pack.domain}: kein Feld ausserhalb des Natural Keys")
    optional = [n for n in names if not pack.schema_.fields[n].required]
    return located[(optional or names)[0]]


def _key_target(pack: SitePack) -> Target:
    """Der Knoten, an dem der Natural Key haengt.

    Ein extrahierter Schluessel (books: ``upc``) ist das Feld selbst. Ein
    abgeleiteter (``quote_id`` aus ``[author_slug, text]``) hat keinen eigenen Knoten
    — dort ist es die erste Quelle der Ableitung, die einen Lokator hat.
    """
    located = locators(pack)
    for name in pack.schema_.natural_key:
        if name in located:
            return located[name]
        schema = pack.schema_.fields[name]
        if schema.derived_from is None:
            continue
        source = schema.derived_from.source
        for part in [source] if isinstance(source, str) else source:
            if part in located:
                return located[part]
    raise MutationNotApplicable(f"{pack.domain}: der Natural Key hat keinen Lokator")


@mutation(
    id="M13",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_ESC,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.field_removed,),
)
def m13_remove_field(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M13: Feld vollstaendig entfernt — der Knoten ist weg, nicht nur verschoben."""
    del seed
    doc = open_doc(pack, page)
    target = _optional_first(pack)
    if isinstance(doc, DomDoc):
        for node in _need(doc.nodes(target.locator), target, page):
            node.decompose()
    else:
        for parent, key in list(doc.matches(target)):
            del parent[key]
    return _result(
        pack, page, doc, target, _affected(pack, target.field), (IncidentKind.field_removed,)
    )


@mutation(
    id="M14",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_ESC,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.schema_change,),
)
def m14_new_required_field(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M14: neues Pflichtfeld erschienen (Vertragserweiterung).

    Die Quelle fuehrt auf jeder Entitaet einen Block, den das Pack nicht deklariert.
    Kein Selektor bricht und kein Feld fehlt — der Vertrag ist zu klein geworden.
    """
    doc = open_doc(pack, page)
    target = pick_target(pack, prefer=("decimal",))
    if isinstance(doc, DomDoc):
        for index, node in enumerate(_need(doc.nodes(target.locator), target, page)):
            block = doc.tree.create_node("p")
            block.attrs["class"] = M14_FIELD
            code = _token(seed, page.url, str(index)).upper()
            block.insert_child(f"Reference code: RC-{code}")
            node.insert_after(block)
    else:
        for index, row in enumerate(doc.rows):
            row[M14_FIELD] = "RC-" + _token(seed, page.url, str(index)).upper()
    new_target = Target(
        M14_FIELD, f"p.{M14_FIELD}" if isinstance(doc, DomDoc) else M14_FIELD, target.carrier
    )
    return _result(pack, page, doc, new_target, (M14_FIELD,), (IncidentKind.schema_change,))


@mutation(
    id="M15",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_ESC,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.natural_key_broken, IncidentKind.fill_rate_drop),
)
def m15_break_natural_key(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M15: Natural Key nicht mehr extrahierbar (korrumpiert Bestand).

    Der Knoten bleibt, sein Inhalt ist leer. docs/04 §Ausloeser: „Natural Key nicht
    extrahierbar, ueber 0" ist immer Eskalation, nie Heilung, Stufe ``critical``.
    """
    del seed
    doc = open_doc(pack, page)
    target = _key_target(pack)
    if isinstance(doc, DomDoc):
        for node in _need(doc.nodes(target.locator), target, page):
            _set_text(node, "")
    else:
        for parent, key in list(doc.matches(target)):
            parent[key] = None
    fields = tuple(dict.fromkeys((*pack.schema_.natural_key, target.field)))
    return _result(
        pack,
        page,
        doc,
        target,
        fields,
        (IncidentKind.natural_key_broken, IncidentKind.fill_rate_drop),
    )


def _enum_field(pack: SitePack) -> str | None:
    for name, schema in pack.schema_.fields.items():
        if schema.enum is not None:
            return name
    return None


def _with_enum_field(pack: SitePack, path: str) -> SitePack:
    """Das Pack um ein optionales, enum-beschraenktes Feld erweitert (Vorbedingung M16)."""
    data = pack.model_dump(by_alias=True)
    data["extract"]["sources"][0]["fields"][M16_FIELD] = path
    data["schema"]["fields"][M16_FIELD] = {
        "type": "string",
        "required": False,
        "min_fill_rate": 0.0,
        "enum": list(_M16_ENUM),
    }
    return SitePack.model_validate(data)


@mutation(
    id="M16",
    kind=_DOC,
    expect_without_healer=_ESC,
    expect_with_healer=_ESC,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.enum_violation,),
    scope="single_row",
)
def m16_enum_out_of_declaration(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """M16: Enum-Wert ausserhalb der Deklaration — ein einziger, kein Toleranzband.

    **F3:** ``currency`` hat keine Extraktionsquelle, sie faellt aus dem Symbol im
    Preisknoten. Die Mutation tauscht deshalb dort das Symbol (`£` -> `¥`); die
    Verletzung muss trotzdem dem abgeleiteten Feld ``currency`` zugeschrieben werden.

    Quellen ohne enum-beschraenktes Feld (quotes, scrapethissite) bekommen die
    Vorbedingung hergestellt: jede Zeile traegt ein ``language`` aus der Deklaration,
    das Fall-Pack deklariert das Enum — und genau eine Zeile verlaesst es.
    """
    del seed
    doc = open_doc(pack, page)
    name = _enum_field(pack)

    if name is None:
        if not isinstance(doc, JsonDoc):
            raise MutationNotApplicable(f"{pack.domain}: kein Enum-Feld und kein JSON-Traeger")
        anchor = pick_target(pack)
        parent_path, _ = last_segment(anchor.locator)
        target = Target(M16_FIELD, f"{parent_path}.{M16_FIELD}", "json")
        for parent, _ in list(doc.matches(anchor)):
            parent[M16_FIELD] = _M16_ENUM[0]
        case_pack = _with_enum_field(pack, target.locator)
        baseline = doc.render()
        first = next(iter(doc.matches(target)), None)
        if first is None:
            raise MutationNotApplicable(f"{page.url}: keine Zeile fuer die Enum-Verletzung")
        first[0][first[1]] = _M16_FOREIGN
        return _result(
            case_pack,
            baseline,
            doc,
            target,
            (M16_FIELD,),
            (IncidentKind.enum_violation,),
            value=_M16_FOREIGN,
            synthesised=f"{M16_FIELD} in {_M16_ENUM}",
        )

    # Ein deklariertes Enum-Feld: direkt adressiert oder (F3) aus einem anderen abgeleitet.
    schema = pack.schema_.fields[name]
    located = locators(pack)
    if name in located:
        target, value = located[name], "__undeclared__"
    elif schema.derived_from is not None and isinstance(schema.derived_from.source, str):
        target, value = located[schema.derived_from.source], _M16_SYMBOL
    else:
        raise MutationNotApplicable(f"{pack.domain}: Enum-Feld {name!r} hat keinen Lokator")

    if isinstance(doc, DomDoc):
        node = _need(doc.nodes(target.locator), target, page)[0]
        text = node.text(strip=True)
        number = _NUMBER_RE.search(text)
        derived = name not in located
        _set_text(node, f"{value}{number.group()}" if derived and number else value)
    else:
        first = next(iter(doc.matches(target)), None)
        if first is None:
            raise MutationNotApplicable(f"{page.url}: keine Zeile fuer die Enum-Verletzung")
        first[0][first[1]] = value
    return _result(pack, page, doc, target, (name,), (IncidentKind.enum_violation,), value=value)


# --- N01-N03: Negativfaelle, kein Handeln (no_action) -----------------------------


@mutation(
    id="N01",
    kind=_DOC,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.blocked,),
)
def n01_consent_wall(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """N01: Consent-Wall mit Status 200 statt Inhalt. Impl #114."""
    del seed
    return _stub(pack, page, "#114")


@mutation(
    id="N02",
    kind=_DOC,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.soft_404,),
)
def n02_soft_404(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """N02: Soft-404 mit Status 200. Impl #114."""
    del seed
    return _stub(pack, page, "#114")


@mutation(
    id="N03",
    kind=_DOC,
    expect_without_healer=_NONE,
    expect_with_healer=_NONE,
    applies_to=ALL_SOURCES,
    expected_signals=(IncidentKind.fill_rate_drop,),
)
def n03_ab_reorder(pack: SitePack, page: Page, seed: int) -> MutationResult:
    """N03: A/B-Test, Inhalt identisch, Reihenfolge anders (kein echter Bruch). Impl #114."""
    del seed
    return _stub(pack, page, "#114")
