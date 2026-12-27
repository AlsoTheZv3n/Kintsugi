"""baseline apply: die abgeleiteten Schwellwerte in das Pack-YAML uebernehmen (I1.7.3).

docs/02-site-packs.md §Feldsemantik und §Validierung, docs/08-roadmap.md Phase 1,
Bullet 7. Liest ``baselines/<domain>/<entity>/thresholds.json`` (I1.7.2) und das Pack
unter ``packs/`` und aendert genau vier Dinge:

- ``schema.fields[*].min_fill_rate``, ``sane_range`` und ``enum``,
- die abgeleiteten Schluessel des ``quality``-Blocks,
- ``quality.thresholds_source`` von ``provisional`` auf ``baseline``,
- den ``baseline``-Block mit ``source_run_ids`` und ``derived_at``.

``version`` steigt um eins, aber nur, wenn sich ein Schwellwert wirklich aendert: ein
zweites ``apply`` direkt nach dem ersten ist ein echter No-op, byte-identisch.

**Trockenlauf ist der Standard.** ``plan`` rechnet den neuen Text und schreibt nichts;
erst ``apply(write=True)`` fasst die Datei an, und nie in CI: der Schreibweg gehoert
an den Schreibtisch, wo jemand den Diff liest, nicht in eine Pipeline.

**Round-Trip statt Neuschreiben.** Ein Site-Pack ist ein von Menschen verfasstes
Dokument voller Begruendungen (``anchor_hint``, die F-Befunde im Kopf). PyYAML
verwuerfe sie beim Schreiben, deshalb schreibt hier ruamel.yaml im Round-Trip-Modus.
Bevor etwas geaendert wird, muss das unveraenderte Dokument byte-gleich
zurueckkommen; sonst bricht ``plan`` ab, statt neben den Schwellwerten auch die
Formatierung zu bewegen. Gelesen und geprueft wird das Ergebnis mit demselben Loader
wie ueberall (``yaml.safe_load`` plus ``validate_pack``): ein Pack, das danach nicht
mehr laedt oder Fehler-Findings traegt, wird nicht geschrieben.
"""

from __future__ import annotations

import difflib
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml as pyyaml
from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.representer import RoundTripRepresenter

from kintsugi.packs.model import SitePack
from kintsugi.packs.validate import validate_pack
from kintsugi.quality.baseline import thresholds_path

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ruamel.yaml.nodes import ScalarNode

__all__ = ["ApplyError", "ApplyResult", "CiWriteRefusedError", "apply", "plan", "resolve_entity"]

FIELD_THRESHOLDS = ("min_fill_rate", "sane_range", "enum")
QUALITY_THRESHOLDS = ("min_rows_per_run", "max_duplicate_rate")


class ApplyError(Exception):
    """Die Schwellwerte liessen sich nicht uebernehmen — die Meldung nennt den Grund."""


class CiWriteRefusedError(ApplyError):
    """``--write`` in einer CI-Umgebung: abgelehnt, bevor irgendetwas gelesen wird."""


@dataclass(frozen=True)
class ApplyResult:
    """Was ``apply`` taete (oder getan hat): alter und neuer Text plus die Aenderungen."""

    domain: str
    entity: str
    path: Path
    before: str
    after: str
    # Schluesselpfade der Schwellwerte, deren Wert sich aendert (nicht: Herkunftsblock).
    changed_thresholds: tuple[str, ...]
    version_before: int
    version_after: int
    written: bool = False

    @property
    def changed(self) -> bool:
        return self.before != self.after

    @property
    def diff(self) -> str:
        """Unified Diff mit den Labels ``a/packs/...`` und ``b/packs/...``; leer ohne Aenderung."""
        label = f"packs/{self.domain}/{self.entity}.yaml"
        return "".join(
            difflib.unified_diff(
                self.before.splitlines(keepends=True),
                self.after.splitlines(keepends=True),
                fromfile=f"a/{label}",
                tofile=f"b/{label}",
            )
        )


class _Representer(RoundTripRepresenter):
    """Eigene Klasse, damit der null-Representer nicht global in ruamel haengt."""


def _represent_null(representer: RoundTripRepresenter, data: None) -> ScalarNode:
    # ruamel schriebe ``key:`` (leer); die Packs schreiben ``key: null`` aus.
    return representer.represent_scalar("tag:yaml.org,2002:null", "null")


_Representer.add_representer(type(None), _represent_null)


def _round_trip() -> YAML:
    """Der Writer in der Formatierung der Packs: 2er-Einzug, Listen um 2 eingerueckt."""
    engine = YAML(typ="rt")
    engine.Representer = _Representer
    engine.preserve_quotes = True
    engine.indent(mapping=2, sequence=4, offset=2)
    engine.width = 4096  # nie umbrechen: ein Selektor oder eine URL bleibt auf einer Zeile
    return engine


def _dump(document: object) -> str:
    buffer = io.StringIO()
    _round_trip().dump(document, buffer)
    return buffer.getvalue()


def _first_difference(before: str, after: str) -> str:
    for number, (old, new) in enumerate(zip(before.splitlines(), after.splitlines(), strict=False)):
        if old != new:
            return f"Zeile {number + 1}: {old!r} kaeme als {new!r} zurueck"
    return "die Zeilenzahl aendert sich"


def resolve_entity(packs_root: Path, domain: str, entity: str | None) -> str:
    """Ohne ``--entity``: das eine Pack der Domain. Mehrere sind ein Bedienfehler."""
    if entity is not None:
        return entity
    entities = sorted(path.stem for path in (packs_root / domain).glob("*.yaml"))
    if not entities:
        raise ApplyError(f"kein Site-Pack unter {(packs_root / domain).as_posix()}")
    if len(entities) > 1:
        raise ApplyError(
            f"{domain} hat mehrere Entitaeten ({', '.join(entities)}); --entity angeben"
        )
    return entities[0]


def _same(current: object, wanted: object) -> bool:
    """Wertgleichheit ueber Darstellungen hinweg: ``1.0`` == 1.0, ``[0, 5]`` == [0.0, 5.0]."""
    if isinstance(wanted, list):
        return (
            isinstance(current, list)
            and len(current) == len(wanted)
            and all(_same(a, b) for a, b in zip(current, wanted, strict=True))
        )
    if isinstance(wanted, bool) or isinstance(current, bool):
        return current is wanted
    if isinstance(wanted, (int, float)) and isinstance(current, (int, float)):
        return float(current) == float(wanted)
    return current == wanted


def _set(node: CommentedMap, key: str, wanted: object) -> bool:
    """Setzt ``node[key]``, wenn der Wert abweicht. Gibt zurueck, ob er abwich.

    Ein gleicher Wert wird nicht angefasst, damit seine Schreibweise bleibt (``0.30``
    statt ``0.3``). Eine Liste wird an Ort und Stelle gefuellt, damit sie ihre
    Flow-Schreibweise ``[a, b]`` behaelt.
    """
    current = node.get(key)
    if key in node and _same(current, wanted):
        return False
    if isinstance(wanted, list) and isinstance(current, CommentedSeq):
        current.clear()
        current.extend(wanted)
    elif isinstance(wanted, list):
        sequence = CommentedSeq(wanted)
        sequence.fa.set_flow_style()
        node[key] = sequence
    else:
        node[key] = wanted
    return True


def _value(record: Mapping[str, Any], where: str) -> Any:  # noqa: ANN401 - JSON-Wert
    if not isinstance(record, dict) or "value" not in record:
        raise ApplyError(f"thresholds.json: {where} ist kein Schwellwert-Record")
    return record["value"]


def _apply_thresholds(document: CommentedMap, thresholds: Mapping[str, Any]) -> list[str]:
    changed: list[str] = []
    fields: CommentedMap = document["schema"]["fields"]
    for name, entry in thresholds.get("fields", {}).items():
        if name not in fields:
            raise ApplyError(
                f"thresholds.json nennt das Feld {name!r}, das Pack deklariert es nicht — "
                "die Baseline stammt von einer anderen Pack-Version"
            )
        for key in FIELD_THRESHOLDS:
            if key in entry and _set(fields[name], key, _value(entry[key], f"fields.{name}.{key}")):
                changed.append(f"schema.fields.{name}.{key}")
    quality: CommentedMap = document["quality"]
    for key in QUALITY_THRESHOLDS:
        record = thresholds.get("quality", {}).get(key)
        if record is not None and _set(quality, key, _value(record, f"quality.{key}")):
            changed.append(f"quality.{key}")
    return changed


def _apply_provenance(document: CommentedMap, provenance: Mapping[str, Any]) -> None:
    run_ids = [str(run_id) for run_id in provenance.get("source_run_ids", [])]
    derived_at = provenance.get("derived_at")
    if not run_ids or not derived_at:
        raise ApplyError("thresholds.json: provenance.source_run_ids oder derived_at fehlt")

    _set(document["quality"], "thresholds_source", "baseline")
    if "baseline" not in document:
        block = CommentedMap()
        block["source_run_ids"] = CommentedSeq(run_ids)
        block["derived_at"] = str(derived_at)
        # Direkt hinter quality: der Block sagt, woher dessen Zahlen stammen.
        position = list(document).index("quality") + 1
        document.insert(position, "baseline", block)
        return
    block = document["baseline"]
    if list(block.get("source_run_ids") or []) != run_ids:
        block["source_run_ids"] = CommentedSeq(run_ids)
    _set(block, "derived_at", str(derived_at))


def _separate_baseline_block(text: str) -> str:
    """Eine Leerzeile hinter dem ``baseline``-Block, wie zwischen allen Bloecken des Packs.

    ruamel haengt die Leerzeile hinter ``quality`` an dessen letzten Schluessel; ein
    neu eingefuegter Block stuende sonst direkt auf dem naechsten.
    """
    lines = text.splitlines(keepends=True)
    try:
        start = lines.index("baseline:\n")
    except ValueError:
        return text
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line.strip() == "":
            return text  # schon getrennt
        if not line.startswith((" ", "#")):
            lines.insert(index, "\n")
            return "".join(lines)
    return text


def _load_thresholds(baselines_root: Path, domain: str, entity: str) -> Mapping[str, Any]:
    path = thresholds_path(baselines_root, domain, entity)
    if not path.is_file():
        raise ApplyError(
            f"{path.as_posix()} fehlt: erst `kintsugi baseline {domain} --entity {entity}`"
        )
    thresholds: Mapping[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    if thresholds.get("domain") != domain or thresholds.get("entity") != entity:
        raise ApplyError(
            f"{path.as_posix()} gehoert zu {thresholds.get('domain')}/{thresholds.get('entity')}, "
            f"nicht zu {domain}/{entity}"
        )
    return thresholds


def _check_result(path: Path, text: str) -> None:
    """Das Ergebnis muss laden und die statischen Pruefungen bestehen."""
    try:
        pack = SitePack.model_validate(pyyaml.safe_load(text))
    except ValidationError as exc:
        raise ApplyError(f"{path.as_posix()} laedt nach der Uebernahme nicht mehr: {exc}") from exc
    errors = [finding for finding in validate_pack(pack) if finding.severity == "error"]
    if errors:
        lines = [f"{finding.check_id} {finding.key_path}: {finding.message}" for finding in errors]
        raise ApplyError(
            f"{path.as_posix()} besteht die statische Pruefung nach der Uebernahme nicht:\n"
            + "\n".join(lines)
        )


def plan(domain: str, entity: str, *, packs_root: Path, baselines_root: Path) -> ApplyResult:
    """Rechnet den neuen Pack-Text. Liest zwei Dateien, schreibt keine."""
    thresholds = _load_thresholds(baselines_root, domain, entity)
    path = packs_root / domain / f"{entity}.yaml"
    if not path.is_file():
        raise ApplyError(f"kein Site-Pack unter {path.as_posix()}")
    # newline="": die Bytes der Datei, nicht die Zeilenenden der Plattform.
    with path.open(encoding="utf-8", newline="") as handle:
        before = handle.read()

    unchanged = _dump(_round_trip().load(before))
    if unchanged != before:
        raise ApplyError(
            f"{path.as_posix()} laesst sich nicht verlustfrei zurueckschreiben "
            f"({_first_difference(before, unchanged)}); nichts geaendert"
        )

    document: CommentedMap = _round_trip().load(before)
    changed = _apply_thresholds(document, thresholds)
    _apply_provenance(document, thresholds.get("provenance", {}))
    version_before = int(document["version"])
    if changed:
        document["version"] = version_before + 1
    after = _separate_baseline_block(_dump(document))
    if after != before:
        _check_result(path, after)
    return ApplyResult(
        domain=domain,
        entity=entity,
        path=path,
        before=before,
        after=after,
        changed_thresholds=tuple(changed),
        version_before=version_before,
        version_after=int(document["version"]),
    )


def apply(
    domain: str,
    entity: str,
    *,
    packs_root: Path,
    baselines_root: Path,
    write: bool = False,
    in_ci: bool = False,
) -> ApplyResult:
    """Trockenlauf (Standard) oder, mit ``write``, die Uebernahme in die Datei."""
    if write and in_ci:
        raise CiWriteRefusedError(
            "baseline apply --write laeuft nicht in CI (Umgebungsvariable CI ist gesetzt): "
            "Schwellwerte werden lokal uebernommen und als Diff reviewt"
        )
    result = plan(domain, entity, packs_root=packs_root, baselines_root=baselines_root)
    if not write or not result.changed:
        return result
    with result.path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(result.after)
    return ApplyResult(
        domain=result.domain,
        entity=result.entity,
        path=result.path,
        before=result.before,
        after=result.after,
        changed_thresholds=result.changed_thresholds,
        version_before=result.version_before,
        version_after=result.version_after,
        written=True,
    )
