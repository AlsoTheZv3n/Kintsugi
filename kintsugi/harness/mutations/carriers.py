"""Traeger einer Dokument-Mutation: DOM-Baum oder JSON-Nutzlast (I1.6.2).

docs/07-test-targets.md §Umsetzung: Mutationen werden **am geparsten Dokument**
gebrochen, nie per Regex ueber den HTML-Text, und ihre Ziele stammen aus den
Lokatoren des aktiven Site-Packs. Fuer books ist der Lokator ein CSS-Selektor und
der Traeger der selectolax-Baum. Zwei der drei Phase-1-Quellen tragen ihre Daten
aber gar nicht im Markup (F4/F5): quotes.toscrape.com/js haelt sie in
``var data = [...]``, scrapethissite liefert sie als bares JSON-Array aus dem
AJAX-Endpunkt. Dort ist der Lokator ein jsonpath und der Traeger die geparste
JSON-Nutzlast.

Dieselbe Bruchklasse existiert auf beiden Traegern — ein umbenannter Schluessel ist
fuer einen jsonpath, was eine umbenannte Klasse fuer einen Selektor ist. Dieses
Modul stellt deshalb eine gemeinsame Sicht bereit: ``Target`` (Feld + Lokator),
``DomDoc``/``JsonDoc`` (das veraenderbare Dokument) und ``resolve`` (was der
Lokator des Packs auf einer Seite gerade liefert).

``leaves`` flacht ein Dokument zu seinen inhaltstragenden Blaettern ab. Der Harness
vergleicht damit Basis- und mutierte Seite (``harness/evidence.py``): nur Verluste
heisst „Feld entfernt", nur Zugewinne heisst „neuer, nicht deklarierter Inhalt".
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from jsonpath_ng import parse as jsonpath_parse
from selectolax.lexbor import LexborHTMLParser, LexborNode

from kintsugi.extract.embedded_json import slice_literal, var_assignment_pattern
from kintsugi.packs.model import CssSource, EmbeddedJsonSource, SitePack, XhrSource

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from kintsugi.harness.pages import Page
    from kintsugi.packs.model import FieldType

__all__ = [
    "Carrier",
    "DomDoc",
    "JsonDoc",
    "Leaf",
    "MutationNotApplicable",
    "Target",
    "carrier_of",
    "dependents",
    "key_fields",
    "locators",
    "open_doc",
    "pick_target",
    "resolve",
]

Carrier = Literal["dom", "json"]

# Ein Blatt: (Signatur, Text). Signatur ist ``tag.klasse`` bzw. der Schluesselpfad.
Leaf = tuple[str, str]

_SKIP_TAGS = frozenset({"script", "style", "noscript", "template"})


class MutationNotApplicable(Exception):
    """Die Mutation findet auf dieser Quelle keinen Angriffspunkt.

    Der Katalog verlangt null uebersprungene Faelle: diese Ausnahme ist deshalb
    kein Skip, sondern ein roter Test, der die fehlende Vorbedingung benennt.
    """


@dataclass(frozen=True)
class Target:
    """Ein Feld und der Lokator, ueber den das aktive Pack es holt."""

    field: str
    locator: str
    carrier: Carrier


def carrier_of(pack: SitePack) -> Carrier:
    """Der Traeger der ersten (priorisierten) Extraktionsquelle des Packs."""
    source = pack.extract.sources[0]
    if isinstance(source, CssSource):
        return "dom"
    if isinstance(source, (EmbeddedJsonSource, XhrSource)):
        return "json"
    raise MutationNotApplicable(f"keine Dokument-Mutation fuer Quelle kind={source.kind!r}")


def locators(pack: SitePack) -> dict[str, Target]:
    """Feld -> Lokator der ersten Quelle (Selektor bzw. jsonpath), in Pack-Reihenfolge."""
    source = pack.extract.sources[0]
    if isinstance(source, CssSource):
        return {name: Target(name, spec.selector, "dom") for name, spec in source.fields.items()}
    if isinstance(source, (EmbeddedJsonSource, XhrSource)):
        return {name: Target(name, path, "json") for name, path in (source.fields or {}).items()}
    raise MutationNotApplicable(f"keine Lokatoren fuer Quelle kind={source.kind!r}")


def key_fields(pack: SitePack) -> frozenset[str]:
    """Natural-Key-Felder samt der Quellfelder abgeleiteter Schluessel.

    ``quote_id`` entsteht aus ``[author_slug, text]``: wer ``text`` bricht, bricht
    den Schluessel. Eine Mutation, die einen gewoehnlichen Selektorbruch darstellen
    soll, muss diese Felder meiden — sonst misst der Fall den Natural Key (M15).
    """
    fields = pack.schema_.fields
    out: set[str] = set(pack.schema_.natural_key)
    pending = list(out)
    while pending:
        schema = fields.get(pending.pop())
        if schema is None or schema.derived_from is None:
            continue
        source = schema.derived_from.source
        for name in [source] if isinstance(source, str) else source:
            if name not in out:
                out.add(name)
                pending.append(name)
    return frozenset(out)


def dependents(pack: SitePack, field: str) -> tuple[str, ...]:
    """Felder, die aus ``field`` abgeleitet werden (F3: ``currency`` aus ``price``)."""
    out: list[str] = []
    for name, schema in pack.schema_.fields.items():
        if schema.derived_from is None:
            continue
        source = schema.derived_from.source
        sources = [source] if isinstance(source, str) else list(source)
        if field in sources:
            out.append(name)
    return tuple(out)


def pick_target(
    pack: SitePack,
    *,
    prefer: Sequence[FieldType] = (),
    allow_key: bool = False,
    where: Callable[[Target], bool] | None = None,
) -> Target:
    """Waehlt das Zielfeld deterministisch aus den Lokatoren des Packs.

    Kandidaten in Schema-Reihenfolge, die einen Lokator in der ersten Quelle haben
    und (ohne ``allow_key``) nicht am Natural Key haengen. ``prefer`` zieht Feldtypen
    vor (der Preis fuer die Format-Mutationen), ``where`` filtert auf die
    strukturelle Vorbedingung der Mutation (etwa einen positionsabhaengigen
    Selektor). Kein Kandidat -> ``MutationNotApplicable``.
    """
    located = locators(pack)
    protected = frozenset() if allow_key else key_fields(pack)
    candidates = [
        located[name]
        for name in pack.schema_.fields
        if name in located and name not in protected and (where is None or where(located[name]))
    ]
    if not candidates:
        raise MutationNotApplicable(
            f"{pack.domain}/{pack.entity}: kein Feld erfuellt die Vorbedingung der Mutation"
        )

    def rank(target: Target) -> int:
        kind = pack.schema_.fields[target.field].type
        return prefer.index(kind) if kind in prefer else len(prefer)

    return min(candidates, key=rank)  # stabil: bei Gleichstand gewinnt die Schema-Reihenfolge


# --- DOM ---------------------------------------------------------------------------


def _own_text(node: LexborNode) -> str:
    """Der direkte Text eines Elements, ohne den seiner Kindelemente."""
    parts = [child.text() for child in node.iter(include_text=True) if child.tag == "-text"]
    return " ".join(" ".join(parts).split())


def _signature(node: LexborNode) -> str:
    classes = sorted((node.attributes.get("class") or "").split())
    return (node.tag or "") + "".join(f".{name}" for name in classes)


class DomDoc:
    """Eine Seite als veraenderbarer selectolax-Baum."""

    carrier: Carrier = "dom"

    def __init__(self, page: Page) -> None:
        self.page = page
        self.tree = LexborHTMLParser(page.text)

    def render(self) -> Page:
        return self.page.with_body((self.tree.html or "").encode("utf-8"))

    def nodes(self, selector: str) -> list[LexborNode]:
        return list(self.tree.css(selector))

    def values(self, target: Target, attr: str | None = None) -> list[object]:
        """Was der Selektor liefert — wie der CssExtractor: Text oder Attribut je Knoten."""
        out: list[object] = []
        for node in self.nodes(target.locator):
            out.append(node.attributes.get(attr) if attr else (node.text(strip=True) or None))
        return out

    def leaves(self) -> Counter[Leaf]:
        out: Counter[Leaf] = Counter()
        for node in self.tree.css("*"):
            if node.tag in _SKIP_TAGS or node.tag in ("html", "head", "title", "meta"):
                continue
            signature = _signature(node)
            text = _own_text(node)
            if text:
                out[(signature, text)] += 1
            for name, value in node.attributes.items():
                if name.startswith("data-") and value:
                    out[(f"{signature}[@{name}]", value)] += 1
        return out


# --- JSON --------------------------------------------------------------------------


def _find(path: str, obj: object) -> list[Any]:
    """Die jsonpath-Treffer (fuehrendes ``$`` optional, wie in ``jsonpath_fields``)."""
    expr = jsonpath_parse(path if path.startswith("$") else "$." + path)
    return list(expr.find(obj))


def _flatten(prefix: str, value: object, out: Counter[Leaf]) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            _flatten(f"{prefix}.{key}" if prefix else str(key), child, out)
    elif isinstance(value, list):
        for child in value:
            _flatten(f"{prefix}[]", child, out)
    elif value is not None and value != "":
        out[(prefix, json.dumps(value, ensure_ascii=False))] += 1


class JsonDoc:
    """Eine Seite, deren Zeilen als JSON vorliegen (``var data`` oder XHR-Antwort)."""

    carrier: Carrier = "json"

    def __init__(self, page: Page, source: EmbeddedJsonSource | XhrSource) -> None:
        self.page = page
        self._literal: str | None = None
        text = page.text
        if isinstance(source, EmbeddedJsonSource):
            if source.var_name is None:
                raise MutationNotApplicable("embedded_json ohne var_name wird nicht mutiert")
            self._literal = self._find_literal(text, source.var_name)
            self.payload: object = json.loads(self._literal)
            root = source.root
        else:
            self.payload = json.loads(text)
            root = source.row_root
        self._root = root

    @staticmethod
    def _find_literal(html: str, var_name: str) -> str:
        pattern = var_assignment_pattern(var_name)
        for node in LexborHTMLParser(html).css("script"):
            script = node.text() or ""
            match = pattern.search(script)
            if match is None:
                continue
            literal = slice_literal(script, match.end())
            if literal not in html:
                break  # der Parser hat den Skripttext normalisiert -> nicht rueckschreibbar
            return literal
        raise MutationNotApplicable(f"keine rueckschreibbare Zuweisung an {var_name!r} gefunden")

    @property
    def rows(self) -> list[dict[str, object]]:
        """Die Zeilen-Objekte **als Referenzen** in ``payload`` (Edits wirken direkt)."""
        payload = self.payload
        if self._root:
            found = [match.value for match in _find(self._root, payload)]
            if len(found) == 1 and isinstance(found[0], list):
                found = found[0]
        elif isinstance(payload, list):
            found = payload
        else:
            found = [payload]
        return [row for row in found if isinstance(row, dict)]

    def render(self) -> Page:
        dumped = json.dumps(self.payload, ensure_ascii=False)
        if self._literal is None:
            return self.page.with_body(dumped.encode("utf-8"))
        return self.page.with_body(self.page.text.replace(self._literal, dumped, 1).encode("utf-8"))

    def matches(self, target: Target) -> Iterator[tuple[dict[str, object], str]]:
        """Je Treffer das Eltern-Objekt und der Schluessel — die Stelle, die ein Edit anfasst."""
        for row in self.rows:
            for match in _find(target.locator, row):
                parent = match.context.value if match.context is not None else None
                if isinstance(parent, dict):
                    yield cast("dict[str, object]", parent), str(match.path)

    def values(self, target: Target, attr: str | None = None) -> list[object]:
        del attr  # Attribute gibt es nur im DOM
        return [parent[key] for parent, key in self.matches(target)]

    def leaves(self) -> Counter[Leaf]:
        out: Counter[Leaf] = Counter()
        for row in self.rows:
            _flatten("", row, out)
        return out


def open_doc(pack: SitePack, page: Page) -> DomDoc | JsonDoc:
    """Oeffnet ``page`` auf dem Traeger der ersten Quelle des Packs."""
    source = pack.extract.sources[0]
    if isinstance(source, CssSource):
        return DomDoc(page)
    if isinstance(source, (EmbeddedJsonSource, XhrSource)):
        try:
            return JsonDoc(page, source)
        except json.JSONDecodeError as exc:
            raise MutationNotApplicable(f"{page.url}: Nutzlast ist kein JSON: {exc}") from exc
    raise MutationNotApplicable(f"keine Dokument-Mutation fuer Quelle kind={source.kind!r}")


def resolve(pack: SitePack, page: Page, field: str) -> list[object]:
    """Die nicht-leeren Werte, die der Lokator des Packs fuer ``field`` auf ``page`` liefert.

    Der Mutations-Test prueft damit die Kernaussage jedes Selektorbruchs: nach der
    Mutation liefert der **unveraenderte** Lokator des Packs den Wert nicht mehr.
    Eine Seite, deren Nutzlast gar nicht mehr lesbar ist, liefert ``[]``.
    """
    target = locators(pack)[field]
    source = pack.extract.sources[0]
    attr = source.fields[field].attr if isinstance(source, CssSource) else None
    try:
        doc = open_doc(pack, page)
    except MutationNotApplicable:
        return []
    return [value for value in doc.values(target, attr) if value is not None and value != ""]


_LAST_FIELD_RE = re.compile(r"(?:\.([A-Za-z_][\w-]*)|\[['\"]([^'\"]+)['\"]\])$")


def last_segment(path: str) -> tuple[str, str]:
    """Zerlegt einen jsonpath in (Eltern-Pfad, letzter Schluessel)."""
    match = _LAST_FIELD_RE.search(path)
    if match is None:
        raise MutationNotApplicable(f"jsonpath {path!r} endet nicht auf einem Feldnamen")
    return path[: match.start()], match.group(1) or match.group(2)
