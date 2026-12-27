"""Gemeinsame jsonpath-Feld-Map fuer die strukturierten Extraktoren.

jsonld (#102), embedded_json (#104) und der kommende xhr (#103) bilden Felder
identisch ab: **Feldname -> jsonpath** relativ zum getroffenen Objekt bzw. zur
Zeile. Ein Ausdruck ohne fuehrendes ``$`` wird als ``$.<pfad>`` gelesen. Trifft
der Pfad genau einen Wert, ist das Feld dieser Wert; trifft er mehrere, die Liste;
trifft er keinen, bleibt das Feld **weg** (ein Fehltreffer ist ein Fill-Rate-
Signal, kein Fehler — dieselbe Regel wie ein leerer css-Selektor).

Die Ausdruecke werden **einmal je Prozess** kompiliert (``compile_path``) und ueber
alle Zeilen und alle Seiten wiederverwendet. ``jsonpath_ng.parse`` baut bei jedem
Aufruf seinen PLY-Parser samt LR-Tabellen neu auf — rund fuenf Millisekunden je
Pfad. Je Seite neu kompiliert (#138) frass das den Loewenanteil eines Laufs: sechs
immer gleiche Zeichenketten, hunderte Male uebersetzt.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Any

from jsonpath_ng import parse as jsonpath_parse

from kintsugi.transform.registry import apply_transforms

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "CompiledFieldMap",
    "apply_field_map",
    "compile_field_map",
    "compile_path",
    "map_fields",
]

# jsonpath_ng ist mypy-seitig untypisiert (ignore_missing_imports), der
# kompilierte Ausdruck ist daher Any; wir rufen nur ``.find``.
CompiledFieldMap = list[tuple[str, Any]]


@lru_cache(maxsize=1024)
def _compiled(path: str) -> Any:  # noqa: ANN401 - jsonpath_ng ist untypisiert
    return jsonpath_parse(path)


def compile_path(path: str) -> Any:  # noqa: ANN401 - jsonpath_ng ist untypisiert
    """Der kompilierte jsonpath zu ``path`` (fuehrendes ``$`` optional), gecacht.

    Kompilierte Ausdruecke sind unveraenderlich und zustandslos — derselbe Ausdruck
    darf beliebig oft und von beliebig vielen Seiten benutzt werden.
    """
    return _compiled(path if path.startswith("$") else "$." + path)


def compile_field_map(fields: dict[str, str]) -> CompiledFieldMap:
    """Die Feld-Map als kompilierte Ausdruecke (fuehrendes ``$`` optional)."""
    return [(name, compile_path(path)) for name, path in fields.items()]


def apply_field_map(
    compiled: CompiledFieldMap,
    obj: object,
    transforms: Mapping[str, Sequence[str]] | None = None,
    options: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Wendet eine kompilierte Feld-Map auf ein Objekt/eine Zeile an.

    ``transforms`` gibt strukturierten Quellen (jsonld/embedded_json/xhr) dieselbe
    per-Feld-Transform-Kette wie css: der jsonpath-Rohwert wird durch die Kette
    geschickt (z. B. ``strip`` fuer den ``"Spotlight  "``-Titel des AJAX-Endpunkts).
    Ohne Eintrag bleibt der Rohwert. ``options`` sind die Optionen der Quelle
    (``date_order``), die eine Primitive wie ``parse_date`` als Keyword liest.
    """
    out: dict[str, object] = {}
    for name, expr in compiled:
        found: list[object] = [match.value for match in expr.find(obj)]
        if not found:
            continue
        value: object = found[0] if len(found) == 1 else found
        chain = transforms.get(name) if transforms is not None else None
        if chain:
            value = apply_transforms(chain, value, options)
        out[name] = value
    return out


def map_fields(
    obj: object,
    fields: dict[str, str],
    transforms: Mapping[str, Sequence[str]] | None = None,
    options: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Bequemlichkeit fuer den Einzelaufruf (jsonld: ein Objekt je Seite)."""
    return apply_field_map(compile_field_map(fields), obj, transforms, options)
