"""kintsugi baseline gegen ein echtes Postgres 16 (I1.7.1).

Ein books-Lauf gegen den lokalen Fixture-Server liefert die Records; der Befehl
liest sie ueber SQLAlchemy Core auf psycopg und schreibt ``thresholds.json``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from kintsugi.cli import app
from kintsugi.config import get_settings
from kintsugi.packs.loader import load_pack
from kintsugi.quality import baseline
from kintsugi.storage.db import get_engine
from kintsugi.storage.tables import record, site_pack
from kintsugi.storage.tables import run as run_table
from sqlalchemy import Connection, func, insert, select, text, update
from typer.testing import CliRunner

pytestmark = pytest.mark.integration

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONTACT = "kintsugi-bot (+mailto:ops@example.com)"
DOMAIN, ENTITY = "books.toscrape.com", "book"
PAGES = 40
runner = CliRunner()


@pytest.fixture(scope="module")
def engine():
    eng = get_engine()
    try:
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"kein postgres erreichbar: {exc}")
    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    command.upgrade(cfg, "head")
    return eng


@pytest.fixture
def conn(engine):
    with engine.connect() as connection:
        connection.execute(text("TRUNCATE site_pack CASCADE"))
        connection.commit()
        yield connection


@pytest.fixture
def cli_env(tmp_path, monkeypatch) -> Iterator[dict[str, str]]:
    monkeypatch.setenv("KINTSUGI_CONTACT", CONTACT)
    monkeypatch.setenv("KINTSUGI_SNAPSHOT_ROOT", str(tmp_path / "bronze"))
    get_settings.cache_clear()
    yield {
        **os.environ,
        "KINTSUGI_CONTACT": CONTACT,
        "KINTSUGI_SNAPSHOT_ROOT": str(tmp_path / "bronze"),
    }
    get_settings.cache_clear()


def _activate_pack(conn: Connection, base: str) -> None:
    pack = load_pack(DOMAIN, ENTITY, root=Path("packs"))
    disc = pack.discovery.model_copy(
        update={
            "url_template": f"{base}/catalogue/page-{{n}}.html",
            "url_pattern": r"^http://127\.0\.0\.1:\d+/catalogue/[^/]+/index\.html$",
        }
    )
    fetch = pack.fetch.model_copy(update={"rate_limit_rps": 2000.0})
    quality = pack.quality.model_copy(update={"min_rows_per_run": 1})
    pack = pack.model_copy(update={"discovery": disc, "fetch": fetch, "quality": quality})
    conn.execute(
        insert(site_pack).values(
            domain=DOMAIN,
            entity=ENTITY,
            version=1,
            spec=json.loads(pack.model_dump_json(by_alias=True)),
            created_by="human:test",
            status="active",
            activated_at=func.now(),
        )
    )
    conn.commit()


def _run() -> None:
    result = runner.invoke(app, ["run", DOMAIN, "--max-urls", str(PAGES)])
    assert result.exit_code == 0, result.output
    assert "status=ok" in result.output, result.output


def _runs(conn: Connection) -> list:
    return conn.execute(
        select(run_table.c.id, run_table.c.status).order_by(run_table.c.started_at)
    ).all()


def test_baseline_nach_einem_lauf_schreibt_thresholds_json(
    conn, books_fixture_base_url, cli_env, tmp_path
):
    _activate_pack(conn, books_fixture_base_url)
    _run()
    out = tmp_path / "baselines"
    result = runner.invoke(app, ["baseline", DOMAIN, "--entity", ENTITY, "--out", str(out)])
    assert result.exit_code == 0, result.output

    document = json.loads((out / DOMAIN / ENTITY / "thresholds.json").read_text("utf-8"))
    (only,) = _runs(conn)
    assert document["provenance"]["source_run_ids"] == [str(only.id)]
    upc = document["fields"]["upc"]["min_fill_rate"]
    assert upc == {**upc, "observed": 1.0, "sample_size": PAGES, "value": 0.98}
    rows = document["quality"]["min_rows_per_run"]
    assert rows["observed"] == PAGES
    assert rows["sample_size"] == 1  # ein Lauf im Fenster
    assert rows["value"] == 28  # floor(40 * (1 - 0.30))
    assert not (out / DOMAIN / ENTITY / "profile.html").exists()


def test_entity_wird_aus_der_datenbank_aufgeloest(conn, books_fixture_base_url, cli_env, tmp_path):
    _activate_pack(conn, books_fixture_base_url)
    _run()
    result = runner.invoke(app, ["baseline", DOMAIN, "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / DOMAIN / ENTITY / "thresholds.json").is_file()


def test_ohne_erfolgreichen_lauf_exit_1(conn, books_fixture_base_url, cli_env, tmp_path):
    _activate_pack(conn, books_fixture_base_url)
    result = runner.invoke(app, ["baseline", DOMAIN, "--entity", ENTITY, "--out", str(tmp_path)])
    assert result.exit_code == 1
    assert "kein erfolgreicher Lauf" in result.output
    assert not any(tmp_path.iterdir())


def test_stichprobe_bleibt_vollstaendig_wenn_spaetere_laeufe_bestaetigen(
    conn, books_fixture_base_url, cli_env
):
    """Der juengste ok-Lauf hat nichts geschrieben, und seine Bestaetigung ist ueberschrieben.

    Lauf 1 schreibt die Records, Lauf 2 (der juengste erfolgreiche) bestaetigt sie nur,
    Lauf 3 (degradiert) ueberschreibt ``last_seen_run_id``. Weder der Snapshot noch
    die Bestaetigung zeigen dann noch auf Lauf 2 — die Stichprobe muss trotzdem alle
    Records tragen.
    """
    _activate_pack(conn, books_fixture_base_url)
    for _ in range(3):
        _run()
    first, second, third = _runs(conn)
    conn.execute(update(run_table).where(run_table.c.id == third.id).values(status="degraded"))
    conn.commit()
    owners = set(conn.execute(select(record.c.last_seen_run_id)).scalars())
    assert owners == {third.id}, "Vorbedingung: Lauf 3 hat jede Bestaetigung ueberschrieben"

    sample = baseline.load_sample(conn, DOMAIN, ENTITY)
    assert sample.run_ids[0] == second.id
    assert set(sample.run_ids) == {first.id, second.id}  # beide ok, im 14-Tage-Fenster
    assert sample.frame.height == PAGES
    assert sample.rows_considered == PAGES
    assert sample.run_rows == (PAGES, PAGES)


_INVOCATION = """
import json, sys
from typer.testing import CliRunner
from kintsugi.cli import app

result = CliRunner().invoke(
    app, ["baseline", "books.toscrape.com", "--entity", "book", "--out", sys.argv[1]]
)
watched = ("pandas", "ydata_profiling", "matplotlib")
loaded = sorted(name for name in sys.modules if name.split(".")[0] in watched)
print(json.dumps({"exit": result.exit_code, "loaded": loaded, "output": result.output}))
"""


def test_volle_invocation_gegen_postgres_laedt_kein_profiling_paket(
    conn, books_fixture_base_url, cli_env, tmp_path
):
    """Der ganze Weg — Datenbank, polars, Datei — in einem frischen Prozess."""
    _activate_pack(conn, books_fixture_base_url)
    _run()
    stubs = tmp_path / "stubs"
    for name in ("pandas", "ydata_profiling", "matplotlib"):
        (stubs / name).mkdir(parents=True)
        (stubs / name / "__init__.py").write_text("", encoding="utf-8")
    out = tmp_path / "baselines"
    proc = subprocess.run(
        [sys.executable, "-c", _INVOCATION, str(out)],
        cwd=str(PROJECT_ROOT),
        env={**cli_env, "PYTHONPATH": os.pathsep.join([str(stubs), str(PROJECT_ROOT)])},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    assert report["exit"] == 0, report["output"]
    assert report["loaded"] == []
    assert (out / DOMAIN / ENTITY / "thresholds.json").is_file()


def _local_pack_yaml(base: str) -> str:
    """Das ausgelieferte books-Pack als Text, auf den lokalen Fixture-Server gedreht."""
    text = (PROJECT_ROOT / "packs" / DOMAIN / f"{ENTITY}.yaml").read_text("utf-8")
    replacements = {
        "url_template: https://books.toscrape.com/catalogue/page-{n}.html": (
            f"url_template: {base}/catalogue/page-{{n}}.html"
        ),
        r"url_pattern: '^https://books\.toscrape\.com/catalogue/[^/]+/index\.html$'": (
            r"url_pattern: '^http://127\.0\.0\.1:\d+/catalogue/[^/]+/index\.html$'"
        ),
        "rate_limit_rps: 0.5": "rate_limit_rps: 2000.0",
        "min_rows_per_run: 200": "min_rows_per_run: 1",
    }
    for old, new in replacements.items():
        assert old in text, old
        text = text.replace(old, new)
    return text


def test_lauf_baseline_apply_sync_lauf_schliesst_den_kreis(
    conn, books_fixture_base_url, cli_env, tmp_path, monkeypatch
):
    """Der ganze Weg einmal durch: die abgeleiteten Schwellwerte tragen den naechsten Lauf.

    Lauf mit provisorischen Schwellwerten -> ``baseline`` -> ``baseline apply --write``
    -> ``pack sync --activate`` -> zweiter Lauf. Der zweite Lauf prueft gegen die
    abgeleiteten Zahlen und muss ``ok`` bleiben; das aktive Pack in der Datenbank
    nennt den ersten Lauf als Herkunft.
    """
    monkeypatch.delenv("CI", raising=False)  # sonst lehnte --write auf dem CI-Runner ab
    packs = tmp_path / "packs"
    (packs / DOMAIN).mkdir(parents=True)
    pack_file = packs / DOMAIN / f"{ENTITY}.yaml"
    pack_file.write_text(_local_pack_yaml(books_fixture_base_url), encoding="utf-8")
    monkeypatch.setenv("KINTSUGI_PACKS_DIR", str(packs))
    get_settings.cache_clear()
    baselines = tmp_path / "baselines"

    def invoke(*args: str) -> str:
        result = runner.invoke(app, list(args))
        assert result.exit_code == 0, result.output
        return result.output

    invoke("pack", "sync", DOMAIN, ENTITY, "--activate")
    _run()
    invoke("baseline", DOMAIN, "--out", str(baselines))
    applied = invoke("baseline", "apply", DOMAIN, "--baselines", str(baselines), "--write")
    assert "+  thresholds_source: baseline" in applied
    invoke("pack", "sync", DOMAIN, ENTITY, "--activate")
    _run()

    first, second = _runs(conn)
    assert (first.status, second.status) == ("ok", "ok")
    active = conn.execute(
        select(site_pack.c.version, site_pack.c.spec).where(site_pack.c.status == "active")
    ).one()
    assert active.version == 2
    assert active.spec["quality"]["thresholds_source"] == "baseline"
    assert active.spec["baseline"]["source_run_ids"] == [str(first.id)]
    assert active.spec["quality"]["min_rows_per_run"] == 28  # floor(40 * (1 - 0.30))
    assert active.spec["schema"]["fields"]["upc"]["min_fill_rate"] == 0.98
