"""Extraktor fuer eingebettetes JSON (docs/01 §Extraction Stufe 3, I1.5.2).

Zwei Modi:

1. **``script_id``** — ``<script id="__NEXT_DATA__">`` / ``__NUXT__`` finden,
   ``json.loads``, die Nutzlast ueber ``root`` adressieren.
2. **``inline_js_var``** — **F5.** ``quotes.toscrape.com/js`` hat null
   ``.quote``-Elemente; die Daten liegen als ``var data = [ {...} ]`` auf einem
   script-Tag **ohne id**, was der script_id-Modus nicht adressieren kann. Der
   Modus findet die Zuweisung an ``var_name``, schneidet das Objekt-/Array-Literal
   per balanciertem Klammer-Scan (string-bewusst, damit Klammern *in* Strings
   nicht mitzaehlen) und parst es. Ohne diesen Modus ist Quelle zwei in Phase 1
   gar nicht extrahierbar (der Playwright-Fetcher kommt erst in Phase 5).

Ein abgeschnittenes Literal wirft ``EmbeddedJsonError`` (typisiert), nie einen
blanken ``json.JSONDecodeError`` — der Aufrufer soll den Bruch als Extraktions-
fehler behandeln, nicht als generischen Parserfehler. Fehlt die Nutzlast dagegen
ganz (kein ``<script id>`` bzw. keine Zuweisung an ``var_name``), ist das in beiden
Modi ein Fehltreffer ohne Ausnahme: null Zeilen, die naechste Quelle ist dran.

Rueckgabe sind die Zeilen-Objekte; ohne ``fields`` sind die Schluessel die
Roh-Keys der Zeile, mit ``fields`` werden sie ueber eine jsonpath-Map (gleiche
Semantik wie jsonld) gebildet — quotes' ``author`` ist ein verschachteltes Objekt,
also ``author -> $.author.name``. Die Transform-/derived_from-Kette liegt wie bei
css spaeter. ``extract`` liefert die erste Entitaet (Prioritaetskette),
``extract_all`` alle Zeilen (Mehrzeilen-Quellen wie quotes).
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, cast

from jsonpath_ng import parse as jsonpath_parse
from selectolax.lexbor import LexborHTMLParser, LexborNode

from kintsugi.extract.base import register
from kintsugi.extract.jsonpath_fields import apply_field_map, compile_field_map
from kintsugi.packs.model import EmbeddedJsonSource

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = ["EmbeddedJsonError", "EmbeddedJsonExtractor", "slice_literal", "var_assignment_pattern"]

_OPEN_TO_CLOSE = {"{": "}", "[": "]"}
_QUOTES = frozenset({"'", '"', "`"})


class EmbeddedJsonError(Exception):
    """Das eingebettete JSON ist unbrauchbar (abgeschnitten, unparsbar)."""


def slice_literal(text: str, start: int) -> str:
    """Schneidet ab ``start`` (einem ``{``/``[``) das balancierte Literal.

    String-bewusst: Klammern innerhalb von '..', ".." oder `..` zaehlen nicht,
    Escapes werden respektiert. Laeuft der Scan ueber das Ende (unbalanciert =
    abgeschnitten), wirft er ``EmbeddedJsonError`` statt still zu viel zu greifen.
    """
    open_ch = text[start]
    close_ch = _OPEN_TO_CLOSE[open_ch]
    depth = 0
    in_str: str | None = None
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in _QUOTES:
            in_str = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise EmbeddedJsonError(f"unbalanciertes Literal ab Index {start} (abgeschnitten?)")


def _script_texts(doc: LexborHTMLParser) -> Iterator[str]:
    for node in doc.css("script"):
        text = node.text()
        if text:
            yield text


def var_assignment_pattern(var_name: str) -> re.Pattern[str]:
    """Das Muster der Zuweisung ``var/let/const <name> =`` bzw. ``window.<name> =``.

    Oeffentlich, weil der Mutations-Harness (E1.6) dieselbe Zuweisung wiederfinden
    muss, um die Nutzlast einer /js/-Seite zu brechen — zwei auseinanderlaufende
    Muster hiessen, dass der Harness etwas mutiert, das der Extraktor nicht liest.
    """
    return re.compile(
        r"(?:(?:var|let|const)\s+|(?:window|globalThis|self)\s*\.\s*)"
        + re.escape(var_name)
        + r"\s*=\s*(?=[\[{])"
    )


def _find_var_literal(doc: LexborHTMLParser, var_name: str) -> str | None:
    """Findet die Zuweisung ``var/let/const <name> =`` oder ``window.<name> =``.

    Verankert am Deklarations-Schluesselwort plus exaktem Namen plus ``=`` direkt
    vor ``[``/``{`` — der blosse Name in einem String-Literal (Decoy) matcht damit
    nicht.

    Gibt es die Zuweisung gar nicht, ist das ``None`` — ein **typisierter
    Fehltreffer**, genau wie ein fehlendes ``<script id=…>``: die Prioritaetskette
    faellt auf die naechste Quelle durch (das quotes-Pack deklariert dafuer die
    css-Quelle der klassischen Variante), und eine Quelle, die ihre Inline-Nutzlast
    abschafft (M11), endet als Fill-Rate-Einbruch statt als Ausnahme. Eine
    **vorhandene**, aber abgeschnittene Zuweisung bleibt ein ``EmbeddedJsonError``
    — das sind kaputte Daten, keine fehlende Quelle.
    """
    pattern = var_assignment_pattern(var_name)
    for text in _script_texts(doc):
        match = pattern.search(text)
        if match is not None:
            return slice_literal(text, match.end())
    return None


def _loads(text: str, ctx: str) -> object:
    try:
        parsed: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise EmbeddedJsonError(f"{ctx}: kein gueltiges JSON: {exc}") from exc
    return parsed


def _load(doc: LexborHTMLParser, source: EmbeddedJsonSource) -> object | None:
    if source.var_name is not None:
        literal = _find_var_literal(doc, source.var_name)
        if literal is None:
            return None  # typisierter Fehltreffer -> Kette faellt durch
        return _loads(literal, f"var {source.var_name!r}")
    # script_id-Modus. css_first ist selectolax-seitig als nicht-optional typisiert,
    # liefert zur Laufzeit aber None bei Fehltreffer -> casten wie in css.py.
    node = cast("LexborNode | None", doc.css_first(f'script[id="{source.script_id}"]'))
    if node is None:
        return None  # typisierter Fehltreffer -> Kette faellt durch
    return _loads(node.text() or "", f"script#{source.script_id}")


def _navigate(payload: object, root: str | None) -> object:
    if not root:
        return payload
    expr = jsonpath_parse(root if root.startswith("$") else "$." + root)
    found: list[object] = [match.value for match in expr.find(payload)]
    if not found:
        return None
    return found[0] if len(found) == 1 else found


def _rows(doc: LexborHTMLParser, source: EmbeddedJsonSource) -> list[dict[str, object]]:
    payload = _load(doc, source)
    if payload is None:
        return []
    target = _navigate(payload, source.root)
    if isinstance(target, list):
        return [row for row in target if isinstance(row, dict)]
    if isinstance(target, dict):
        return [target]
    return []


def _resolved_rows(doc: LexborHTMLParser, source: EmbeddedJsonSource) -> list[dict[str, object]]:
    """Die Zeilen, optional durch die jsonpath-Feld-Map gebildet.

    Ohne ``fields`` bleiben die Roh-Keys der Zeile; mit ``fields`` wird die Map
    **einmal** kompiliert und auf jede der N Zeilen angewandt (#104: author ist ein
    verschachteltes Objekt, author -> $.author.name).
    """
    rows = _rows(doc, source)
    if source.fields is None:
        return rows
    compiled = compile_field_map(source.fields)
    return [
        apply_field_map(compiled, row, source.transforms, {"date_order": source.date_order})
        for row in rows
    ]


class EmbeddedJsonExtractor:
    """Zieht Felder aus eingebettetem JSON (script_id oder inline_js_var)."""

    def extract(self, doc: object, source: object) -> dict[str, object]:
        assert isinstance(doc, LexborHTMLParser)
        assert isinstance(source, EmbeddedJsonSource)
        rows = _resolved_rows(doc, source)
        return dict(rows[0]) if rows else {}

    def extract_all(self, doc: object, source: object) -> list[dict[str, object]]:
        assert isinstance(doc, LexborHTMLParser)
        assert isinstance(source, EmbeddedJsonSource)
        return [dict(row) for row in _resolved_rows(doc, source)]


register("embedded_json", EmbeddedJsonExtractor())
