"""Kommandozeilenoberflaeche von Kintsugi.

Die Definition of Done von Phase 0 lautet woertlich
``uv run kintsugi run books.toscrape.com``. Der Konsolen-Einstiegspunkt existiert
deshalb vor der Pipeline, die er spaeter startet — vorerst als No-op.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from typer.core import TyperGroup

from kintsugi import __version__

app = typer.Typer(
    name="kintsugi",
    help="Web-Daten, die sich selbst reparieren, und melden, wenn sie es nicht koennen.",
    no_args_is_help=True,
    add_completion=False,
)

pack_app = typer.Typer(
    name="pack",
    help="Site-Packs pruefen, syncen, Schema ausgeben.",
    no_args_is_help=True,
)
app.add_typer(pack_app)


@pack_app.command("validate")
def pack_validate(
    domain: Annotated[str, typer.Argument()],
    entity: Annotated[str, typer.Argument()],
) -> None:
    """Laedt ein Pack und faehrt die fuenf statischen Pruefungen. Exit 1 bei Fehlern."""
    from kintsugi.packs.loader import PackLoadError, load_pack
    from kintsugi.packs.validate import validate_pack

    try:
        pack = load_pack(domain, entity)
    except PackLoadError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc

    findings = validate_pack(pack)
    for f in findings:
        typer.echo(f"{f.severity.upper()} {f.check_id} {f.key_path}: {f.message}", err=True)
    if any(f.severity == "error" for f in findings):
        raise typer.Exit(1)
    typer.echo(f"{domain}/{entity}: ok, keine Fehler")


@pack_app.command("sync")
def pack_sync(
    domain: Annotated[str, typer.Argument()],
    entity: Annotated[str, typer.Argument()],
    activate: Annotated[bool, typer.Option("--activate")] = False,
) -> None:
    """Schreibt das Pack als neue Version in die Datenbank; optional aktivieren."""
    from kintsugi.packs.loader import load_pack
    from kintsugi.packs.validate import validate_pack
    from kintsugi.storage.db import transaction
    from kintsugi.storage.packs_repo import activate as activate_pack
    from kintsugi.storage.packs_repo import upsert_pack

    pack = load_pack(domain, entity)
    if any(f.severity == "error" for f in validate_pack(pack)):
        typer.echo("Pack hat Fehler-Findings; nicht synchronisiert.", err=True)
        raise typer.Exit(1)

    with transaction() as conn:
        pack_id = upsert_pack(conn, pack)
        if activate:
            activate_pack(conn, pack_id)
    suffix = " und aktiviert" if activate else ""
    typer.echo(f"{domain}/{entity}: synchronisiert{suffix} ({pack_id})")


@pack_app.command("schema")
def pack_schema() -> None:
    """Gibt das generierte JSON-Schema auf stdout aus."""
    from kintsugi.packs.jsonschema import generate

    typer.echo(json.dumps(generate(), indent=2, sort_keys=True, ensure_ascii=False))


fixtures_app = typer.Typer(
    name="fixtures",
    help="Offline-Fixtures ueber den HttpFetcher aufnehmen.",
    no_args_is_help=True,
)
app.add_typer(fixtures_app)


@fixtures_app.command("capture")
def fixtures_capture(
    domain: Annotated[str, typer.Argument(help="Quelle, muss in der Allowlist stehen")],
    entity: Annotated[str, typer.Option("--entity")],
    label: Annotated[str, typer.Option("--label", help="baseline | edge:<slug> | corpus")],
    url: Annotated[str, typer.Option("--url", help="Abzurufende URL")],
    root: Annotated[Path, typer.Option("--root")] = Path("fixtures"),
) -> None:
    """Nimmt eine Fixture auf — ausschliesslich ueber den HttpFetcher."""
    from kintsugi.harness.fixtures_cli import (
        DomainNotAllowed,
        capture_corpus,
        capture_golden,
        guard_domain,
        write_index,
    )

    # Das Gate steht vor jedem HTTP-Verkehr: eine verbotene Domain kostet null
    # Anfragen (F4).
    try:
        guard_domain(domain)
    except DomainNotAllowed as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc

    from kintsugi.fetch.http import HttpFetcher

    with HttpFetcher() as fetcher:
        if label == "corpus":
            capture_corpus(root, domain=domain, entity=entity, urls=[url], fetcher=fetcher)
        else:
            capture_golden(
                root, domain=domain, entity=entity, label=label, url=url, fetcher=fetcher
            )
    write_index(root)
    typer.echo(f"{domain}/{entity}: Fixture '{label}' aufgenommen.")


@fixtures_app.command("import")
def fixtures_import(
    domain: Annotated[str, typer.Argument(help="Quelle mit aktivem Pack in der DB")],
    entity: Annotated[str, typer.Option("--entity")] = "book",
    root: Annotated[Path, typer.Option("--root")] = Path("fixtures"),
) -> None:
    """Spielt die Golden-Fixtures als is_golden-Snapshots ein (idempotent).

    Verweigert mit Exit 3, wenn das aktive Pack ``personal_data=true`` traegt —
    Golden-Snapshots sind fuer immer retention-befreit (COMPLIANCE.md).
    """
    from sqlalchemy import select

    from kintsugi.config import get_settings
    from kintsugi.harness.fixtures_cli import import_golden
    from kintsugi.packs.model import SitePack
    from kintsugi.storage.db import get_engine
    from kintsugi.storage.snapshots import FilesystemSnapshotStore
    from kintsugi.storage.tables import site_pack

    settings = get_settings()
    store = FilesystemSnapshotStore(settings.snapshot_root)
    with get_engine(settings).connect() as conn:
        row = conn.execute(
            select(site_pack.c.id, site_pack.c.spec).where(
                site_pack.c.domain == domain,
                site_pack.c.entity == entity,
                site_pack.c.status == "active",
            )
        ).one_or_none()
        if row is None:
            typer.echo(f"no active site pack: {domain}/{entity}", err=True)
            raise typer.Exit(2)
        pack = SitePack.model_validate(row.spec)
        if pack.compliance.personal_data:
            typer.echo(
                f"Golden-Import verweigert: {domain}/{entity} traegt personal_data=true", err=True
            )
            raise typer.Exit(3)
        count = import_golden(
            conn, site_pack_id=row.id, domain=domain, entity=entity, root=root, store=store
        )
    typer.echo(f"{count} Golden-Snapshots importiert.")


@app.command()
def run(
    domain: Annotated[str, typer.Argument(help="Domain der Quelle, z. B. books.toscrape.com")],
    entity: Annotated[str | None, typer.Option("--entity")] = None,
    limit: Annotated[int | None, typer.Option("--limit")] = None,
    max_urls: Annotated[int | None, typer.Option("--max-urls")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Qualitaetsprofil als rohes JSON")
    ] = False,
) -> None:
    """Fuehrt einen Lauf fuer die angegebene Domain aus.

    Exit-Codes: 0 fuer ok und degraded (mit Warnzeile), 1 fuer failed, 2 fuer
    Bedien-/Konfigurationsfehler wie ein fehlendes aktives Pack.
    """
    from kintsugi.runner import NoActivePackError
    from kintsugi.runner import run as run_pipeline

    try:
        result = run_pipeline(
            domain, entity=entity, limit=limit, max_urls=max_urls, dry_run=dry_run
        )
    except NoActivePackError as exc:
        typer.echo(f"no active site pack: {exc}", err=True)
        raise typer.Exit(2) from exc

    c = result.counters
    typer.echo(
        f"run {result.run_id} status={result.status} "
        f"rows_considered={c.rows_considered} rows_extracted={c.rows_extracted} "
        f"rows_valid={c.rows_valid} rows_inserted={c.rows_inserted} "
        f"rows_versioned={c.rows_versioned} rows_unchanged={c.rows_unchanged}"
    )
    if result.profile is not None:
        if as_json:
            typer.echo(result.profile.model_dump_json(indent=2))
        else:
            prof = result.profile
            typer.echo("  Qualitaetsprofil:")
            for field_name, rate in sorted(prof.fill_rate.items()):
                typer.echo(f"    fill_rate {field_name}: {rate:.4f}")
            typer.echo(f"    duplicate_rate: {prof.duplicate_rate:.4f}")
            typer.echo(
                f"    row_count: actual={prof.row_count.actual} "
                f"median_14d={prof.row_count.median_14d}"
            )
            if prof.enum_violations:
                typer.echo(f"    enum_violations: {prof.enum_violations}")
    if result.status == "failed":
        typer.echo(f"FAILED: {result.error}", err=True)
        raise typer.Exit(1)
    if result.status == "degraded":
        typer.echo(f"WARN: Lauf degraded ({result.error or 'Teilausfall'})", err=True)
    raise typer.Exit(0)


harness_app = typer.Typer(
    name="harness",
    help="Mutations-Harness: Bewertungstabelle ausgeben und Berichte schreiben.",
    no_args_is_help=True,
)
app.add_typer(harness_app)


@harness_app.command("report")
def harness_report(
    out: Annotated[Path, typer.Option("--out", help="Zielverzeichnis der Berichte")] = Path(
        "reports"
    ),
    check: Annotated[
        bool, typer.Option("--check/--no-check", help="Exit 1 bei Abweichung vom Soll")
    ] = True,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Wertet den Mutationskatalog aus und schreibt ``harness.json`` und ``harness.md``.

    Offline, ohne Datenbank. Exit 1, wenn ein Fall von seinem deklarierten Outcome
    (``expect_without_healer``) abweicht — der Bericht wird trotzdem geschrieben.
    """
    from kintsugi.harness.report import (
        build_report,
        evaluate_catalog,
        render_terminal,
        write_reports,
    )

    report = build_report(evaluate_catalog())
    json_path, markdown_path = write_reports(report, out)
    if as_json:
        typer.echo(report.model_dump_json(indent=2))
    else:
        for line in render_terminal(report):
            typer.echo(line)
        typer.echo("")
        typer.echo(f"Berichte: {json_path} · {markdown_path}")
    if report.deviations:
        ids = ", ".join(f"{row.mutation_id}-{row.source}" for row in report.deviations)
        typer.echo(f"Abweichung vom deklarierten Outcome: {ids}", err=True)
        if check:
            raise typer.Exit(1)


class _BaselineGroup(TyperGroup):
    """``kintsugi baseline <domain>`` ist die Kurzform von ``kintsugi baseline derive <domain>``.

    Die Roadmap nennt den Befehl ohne Unterkommando, I1.7.3 haengt ``apply`` daneben.
    Eine Gruppe mit eigenem Positionsargument laese ``apply`` als Domain; deshalb
    wird das Standard-Unterkommando eingesetzt, sobald das erste Wort keines ist.
    """

    default_command = "derive"

    def parse_args(self, ctx: object, args: list[str]) -> list[str]:
        if args and args[0] not in self.commands and args[0] not in ("--help", "-h"):
            args = [self.default_command, *args]
        return super().parse_args(ctx, args)  # type: ignore[arg-type]


baseline_app = typer.Typer(
    name="baseline",
    cls=_BaselineGroup,
    help="Schwellwerte aus einem Baseline-Lauf ableiten.",
    no_args_is_help=True,
)
app.add_typer(baseline_app)


@baseline_app.command("derive")
def baseline_derive(
    domain: Annotated[str, typer.Argument(help="Domain der Quelle, z. B. books.toscrape.com")],
    entity: Annotated[str | None, typer.Option("--entity")] = None,
    profile: Annotated[
        bool, typer.Option("--profile", help="zusaetzlich profile.html (Profiling-Extra)")
    ] = False,
    out: Annotated[Path, typer.Option("--out", help="Wurzel der Baselines")] = Path("baselines"),
    fixtures: Annotated[
        Path, typer.Option("--fixtures", help="Golden-Fixtures fuer die Widerspruchspruefung")
    ] = Path("fixtures"),
) -> None:
    """Schreibt ``baselines/<domain>/<entity>/thresholds.json`` aus dem juengsten ok-Lauf.

    Exit-Codes: 0 bei Erfolg, 1 wenn es keinen erfolgreichen Lauf gibt, 2 wenn
    ``--profile`` verlangt ist und das Profiling-Extra fehlt, 3 wenn ein
    abgeleiteter Wert einem Golden-Sollwert widerspricht (dann wird nichts
    geschrieben).
    """
    from kintsugi.quality import baseline

    # Vor jeder Datenbankarbeit: wer --profile verlangt und das Extra nicht hat,
    # soll das erfahren, bevor irgendetwas geschrieben ist.
    if profile and not baseline.profiling_available():
        typer.echo(f"--profile braucht das Profiling-Extra: {baseline.PROFILING_HINT}", err=True)
        raise typer.Exit(2)

    try:
        sample = baseline.collect(domain, entity)
        document = baseline.derive(sample, fixtures_root=fixtures)
    except baseline.ContradictionError as exc:
        # Jedes betroffene Feld auf einer eigenen Zeile; geschrieben ist nichts.
        for item in exc.contradictions:
            typer.echo(f"WIDERSPRUCH {item.field}: {item.message}", err=True)
        raise typer.Exit(3) from exc
    except baseline.BaselineError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    path = baseline.write_thresholds(document, out)
    typer.echo(
        f"{sample.domain}/{sample.entity}: {path.as_posix()} "
        f"({sample.frame.height} Records aus Lauf {sample.run_ids[0]})"
    )
    if profile:
        html = baseline.write_profile_html(sample, path.with_name("profile.html"))
        typer.echo(f"Profil: {html.as_posix()}")
    else:
        typer.echo(
            f"profile.html uebersprungen: nur mit --profile (und {baseline.PROFILING_HINT}).",
            err=True,
        )


@baseline_app.command("apply")
def baseline_apply(
    domain: Annotated[str, typer.Argument(help="Domain der Quelle, z. B. books.toscrape.com")],
    entity: Annotated[str | None, typer.Option("--entity")] = None,
    write: Annotated[
        bool, typer.Option("--write", help="das Pack aendern; ohne: nur den Diff zeigen")
    ] = False,
    baselines: Annotated[Path, typer.Option("--baselines", help="Wurzel der Baselines")] = Path(
        "baselines"
    ),
    packs: Annotated[
        Path | None, typer.Option("--packs", help="Wurzel der Packs (Standard: KINTSUGI_PACKS_DIR)")
    ] = None,
) -> None:
    """Uebernimmt ``thresholds.json`` in das Pack-YAML. Ohne ``--write`` nur als Diff.

    Der Diff geht nach stdout, die Statuszeile nach stderr. Exit-Codes: 0 bei Erfolg
    (auch ohne Aenderung), 1 wenn die Uebernahme nicht moeglich ist, 2 wenn ``--write``
    in einer CI-Umgebung verlangt wird.
    """
    from kintsugi.config import get_settings, running_in_ci
    from kintsugi.quality import baseline_apply

    packs_root = packs if packs is not None else get_settings().packs_dir
    try:
        resolved = baseline_apply.resolve_entity(packs_root, domain, entity)
        result = baseline_apply.apply(
            domain,
            resolved,
            packs_root=packs_root,
            baselines_root=baselines,
            write=write,
            in_ci=running_in_ci(),
        )
    except baseline_apply.CiWriteRefusedError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except baseline_apply.ApplyError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    typer.echo(result.diff, nl=False)
    target = f"{result.domain}/{result.entity}"
    if not result.changed:
        typer.echo(f"{target}: keine Aenderung, das Pack traegt die Baseline schon.", err=True)
    elif result.written:
        typer.echo(
            f"{target}: geschrieben nach {result.path.as_posix()} "
            f"(Version {result.version_before} -> {result.version_after}, "
            f"{len(result.changed_thresholds)} Schwellwerte geaendert)",
            err=True,
        )
    else:
        typer.echo(
            f"{target}: Trockenlauf, nichts geschrieben "
            f"({len(result.changed_thresholds)} Schwellwerte wuerden sich aendern); "
            "mit --write uebernehmen.",
            err=True,
        )


@app.command()
def replay(
    domain: Annotated[str, typer.Argument(help="Quelle mit einem Pack unter packs/")],
    entity: Annotated[str, typer.Option("--entity")] = "book",
    root: Annotated[Path, typer.Option("--root")] = Path("fixtures"),
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Faehrt das Pack gegen die Golden-Fixtures; Exit 0 bei Pass, 1 bei Durchfall.

    Derselbe Codepfad wie das kuenftige Freigabe-Gate — das Gate ist nie eine
    zweite Implementierung.
    """
    from kintsugi.harness.replay import Corpus
    from kintsugi.harness.replay import replay as run_replay
    from kintsugi.packs.loader import load_pack

    pack = load_pack(domain, entity)
    report = run_replay(pack, Corpus(root, domain, entity))
    if as_json:
        typer.echo(report.model_dump_json(indent=2))
    else:
        for fixture in report.fixtures:
            for field_result in fixture.fields:
                mark = "ok  " if field_result.ok else "FAIL"
                typer.echo(
                    f"  {mark} {fixture.label} {field_result.field}: "
                    f"expected={field_result.expected!r} actual={field_result.actual!r}"
                )
        typer.echo(f"optional_counts={report.optional_counts} baseline={report.baseline}")
    typer.echo(f"passed={report.passed}")
    raise typer.Exit(0 if report.passed else 1)


@app.command()
def sources() -> None:
    """Listet je (domain, entity): aktive Version, letzter Lauf, aktuelle Records."""
    from sqlalchemy import func, select, true

    from kintsugi.storage.db import transaction
    from kintsugi.storage.tables import record, site_pack
    from kintsugi.storage.tables import run as run_t

    # Der juengste Lauf je aktivem Pack ueber einen Lateral-Join.
    latest = (
        select(
            run_t.c.status.label("status"),
            run_t.c.started_at.label("started_at"),
        )
        .where(run_t.c.site_pack_id == site_pack.c.id)
        .order_by(run_t.c.started_at.desc())
        .limit(1)
        .lateral("lr")
    )
    with transaction() as conn:
        rows = conn.execute(
            select(
                site_pack.c.domain,
                site_pack.c.entity,
                site_pack.c.version,
                latest.c.started_at,
                latest.c.status,
            )
            .select_from(site_pack.outerjoin(latest, true()))
            .where(site_pack.c.status == "active")
            .order_by(site_pack.c.domain, site_pack.c.entity)
        ).all()
        count_rows = conn.execute(
            select(record.c.entity, func.count().label("n"))
            .where(record.c.valid_to.is_(None))
            .group_by(record.c.entity)
        ).all()
        counts: dict[str, int] = {row.entity: row.n for row in count_rows}
    if not rows:
        typer.echo("keine aktiven Packs.")
        return
    for r in rows:
        typer.echo(
            f"{r.domain}/{r.entity} v{r.version} "
            f"last_run={r.started_at} status={r.status} records={counts.get(r.entity, 0)}"
        )


@app.command()
def version() -> None:
    """Gibt die Version aus."""
    typer.echo(__version__)


def main() -> None:
    """Einstiegspunkt des Konsolenskripts ``kintsugi``."""
    app()


if __name__ == "__main__":
    main()
