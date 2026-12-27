"""kintsugi baseline: thresholds.json aus polars allein, das Profil nur mit Extra (I1.7.1).

Kein Netz, keine Datenbank: ``baseline.collect`` — der einzige DB-Teil — wird durch
eine Stichprobe ersetzt. Der Weg gegen ein echtes Postgres steht in
``tests/integration/test_baseline_command.py``.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest
from kintsugi.cli import app
from kintsugi.packs.loader import load_pack
from kintsugi.quality import baseline
from tests.quality.samples import (
    FIXTURES,
    PACKS,
    PROJECT_ROOT,
    books_payloads,
    golden_sample,
    make_sample,
)
from typer.testing import CliRunner

runner = CliRunner()
MODULE = PROJECT_ROOT / "kintsugi" / "quality" / "baseline.py"
PROFILING_MODULES = ("pandas", "ydata_profiling", "matplotlib")


def _books_pack():
    return load_pack("books.toscrape.com", "book", root=PACKS)


@pytest.fixture
def stichprobe(monkeypatch):
    """Ersetzt den DB-Zugriff; merkt sich, ob er ueberhaupt gerufen wurde."""
    calls: list[tuple[str, str | None]] = []

    def _collect(domain: str, entity: str | None = None):
        calls.append((domain, entity))
        return make_sample(_books_pack(), books_payloads())

    monkeypatch.setattr(baseline, "collect", _collect)
    return calls


# --------------------------------------------------------------------------
# Der Befehl
# --------------------------------------------------------------------------


def test_baseline_schreibt_thresholds_json_und_ueberspringt_das_profil(stichprobe, tmp_path):
    result = runner.invoke(
        app, ["baseline", "books.toscrape.com", "--entity", "book", "--out", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    target = tmp_path / "books.toscrape.com" / "book" / "thresholds.json"
    assert target.is_file()
    assert not target.with_name("profile.html").exists()
    # Der Hinweis auf das uebersprungene Profil, mit dem Befehl, der es nachzieht.
    assert "profile.html" in result.output
    assert stichprobe == [("books.toscrape.com", "book")]

    document = json.loads(target.read_text(encoding="utf-8"))
    assert document["domain"] == "books.toscrape.com"
    assert document["entity"] == "book"
    assert set(document["fields"]) == set(_books_pack().schema_.fields)
    assert document["fields"]["upc"]["min_fill_rate"]["sample_size"] == 200


def test_kurzform_und_derive_schreiben_dieselbe_datei(stichprobe, tmp_path):
    short, long = tmp_path / "kurz", tmp_path / "lang"
    for out, args in ((short, ["baseline"]), (long, ["baseline", "derive"])):
        result = runner.invoke(app, [*args, "books.toscrape.com", "--out", str(out)])
        assert result.exit_code == 0, result.output
    name = Path("books.toscrape.com") / "book" / "thresholds.json"
    documents = [json.loads((out / name).read_text(encoding="utf-8")) for out in (short, long)]
    for document in documents:
        del document["provenance"]["derived_at"]  # die Wanduhr des jeweiligen Aufrufs
    assert documents[0] == documents[1]


def test_profile_ohne_extra_endet_ungleich_null_und_nennt_den_befehl(
    stichprobe, tmp_path, monkeypatch
):
    monkeypatch.setattr(baseline, "profiling_available", lambda: False)
    result = runner.invoke(
        app, ["baseline", "books.toscrape.com", "--profile", "--out", str(tmp_path)]
    )
    assert result.exit_code != 0
    assert "uv sync --extra profiling" in result.output
    # Vor jeder Datenbankarbeit abgelehnt, und geschrieben ist nichts.
    assert stichprobe == []
    assert not any(tmp_path.iterdir())


def test_write_profile_html_ohne_extra_wirft_mit_dem_befehl(tmp_path, monkeypatch):
    monkeypatch.setattr(baseline, "profiling_available", lambda: False)
    sample = make_sample(_books_pack(), books_payloads(5))
    with pytest.raises(baseline.ProfilingUnavailableError, match="uv sync --extra profiling"):
        baseline.write_profile_html(sample, tmp_path / "profile.html")
    assert not (tmp_path / "profile.html").exists()


def test_ohne_erfolgreichen_lauf_exit_1_und_keine_datei(tmp_path, monkeypatch):
    def _kein_lauf(domain: str, entity: str | None = None):
        raise baseline.NoSuccessfulRunError(f"kein erfolgreicher Lauf fuer {domain}/{entity}")

    monkeypatch.setattr(baseline, "collect", _kein_lauf)
    result = runner.invoke(app, ["baseline", "books.toscrape.com", "--out", str(tmp_path)])
    assert result.exit_code == 1
    assert "kein erfolgreicher Lauf" in result.output
    assert not any(tmp_path.iterdir())


# --------------------------------------------------------------------------
# Kein Profiling-Paket auf dem Weg zu thresholds.json
# --------------------------------------------------------------------------

_INVOCATION = """
import json, sys
from typer.testing import CliRunner
from kintsugi.cli import app
from kintsugi.quality import baseline
from tests.quality.samples import golden_sample

baseline.collect = lambda domain, entity=None: golden_sample(domain, entity or "book")
result = CliRunner().invoke(
    app, ["baseline", "books.toscrape.com", "--entity", "book", "--out", sys.argv[1]]
)
watched = ("pandas", "ydata_profiling", "matplotlib")
loaded = sorted(name for name in sys.modules if name.split(".")[0] in watched)
print(json.dumps({"exit": result.exit_code, "loaded": loaded, "output": result.output}))
"""


def test_volle_invocation_laedt_weder_pandas_noch_profiling_noch_matplotlib(tmp_path):
    """Eigener Prozess, damit kein anderer Test ``sys.modules`` vorbelegt hat.

    Die drei Pakete liegen als leere Attrappen auf dem Pfad. Ohne sie waere die
    Pruefung dort wertlos, wo das Extra fehlt (in CI immer): ein ``import pandas``
    scheiterte dann, statt in ``sys.modules`` aufzufallen.
    """
    stubs = tmp_path / "stubs"
    for name in PROFILING_MODULES:
        (stubs / name).mkdir(parents=True)
        (stubs / name / "__init__.py").write_text("", encoding="utf-8")
    out = tmp_path / "baselines"
    proc = subprocess.run(
        [sys.executable, "-c", _INVOCATION, str(out)],
        cwd=str(PROJECT_ROOT),
        env={**_clean_env(), "PYTHONPATH": os.pathsep.join([str(stubs), str(PROJECT_ROOT)])},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    assert report["exit"] == 0, report["output"]
    assert report["loaded"] == []
    assert (out / "books.toscrape.com" / "book" / "thresholds.json").is_file()


def test_die_attrappen_wuerden_einen_import_sichtbar_machen(tmp_path):
    """Gegenprobe: mit denselben Attrappen faellt ein ``import pandas`` auf."""
    stubs = tmp_path / "stubs"
    (stubs / "pandas").mkdir(parents=True)
    (stubs / "pandas" / "__init__.py").write_text("", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-c", "import pandas, sys; print('pandas' in sys.modules)"],
        env={**_clean_env(), "PYTHONPATH": str(stubs)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.stdout.strip() == "True", proc.stderr


def _clean_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}


def test_modul_importiert_das_extra_nirgends_auf_modulebene():
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    top_level: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            top_level |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_level.add(node.module.split(".")[0])
    assert top_level.isdisjoint(PROFILING_MODULES)
    assert {"polars", "sqlalchemy"} <= top_level


def test_modul_nutzt_sqlalchemy_core_und_nennt_keinen_async_treiber():
    source = MODULE.read_text(encoding="utf-8")
    assert "asyncpg" not in source
    assert "from sqlalchemy import" in source
    assert "kintsugi.storage.tables" in source  # Core-Tabellen, kein ORM-Modell
    assert "Session" not in source


# --------------------------------------------------------------------------
# Frame und Beobachtung
# --------------------------------------------------------------------------


def test_frame_hat_je_schema_feld_eine_typisierte_spalte():
    pack = _books_pack()
    frame = baseline.frame_from_payloads(pack, [{"upc": "a" * 16, "price": "51.77"}])
    assert frame.columns == list(pack.schema_.fields)
    assert frame.schema["price"] == pl.Float64
    assert frame.schema["availability"] == pl.Int64
    assert frame["price"].to_list() == [51.77]
    # Ein Feld, das kein Record traegt, ist eine null-Spalte, keine fehlende.
    assert frame["title"].null_count() == 1


def test_fill_rate_teilt_durch_die_betrachteten_zeilen_nicht_durch_die_records():
    """N05 in klein: 100 Records aus 125 versuchten Seiten sind 0.8, nicht 1.0."""
    sample = make_sample(_books_pack(), books_payloads(100), rows_considered=125)
    observed = baseline.observe(sample)["observed"]
    assert observed["fields"]["upc"]["fill_rate"] == 0.8
    assert observed["fields"]["upc"]["filled"] == 100


def test_beobachtung_traegt_quantile_nur_fuer_zahlenfelder_und_werte_nur_fuer_enums():
    observed = baseline.observe(golden_sample("books.toscrape.com", "book"))["observed"]["fields"]
    assert {"p01", "p99", "min", "max"} <= set(observed["price"])
    assert "p01" not in observed["title"]
    assert observed["currency"]["distinct"] == ["GBP"]
    assert "distinct" not in observed["title"]


def test_serialisierung_ist_deterministisch_und_endet_mit_einem_lf(tmp_path):
    sample = make_sample(_books_pack(), books_payloads())
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    document = baseline.derive(sample, fixtures_root=FIXTURES, now=now)
    first = baseline.render(document)
    assert first == baseline.render(baseline.derive(sample, fixtures_root=FIXTURES, now=now))
    assert first.endswith("}\n")
    path = baseline.write_thresholds(document, tmp_path)
    raw = path.read_bytes()
    assert b"\r\n" not in raw
    assert raw.decode("utf-8") == first
    assert (
        json.dumps(json.loads(first), indent=2, sort_keys=True, ensure_ascii=False) + "\n" == first
    )


# --------------------------------------------------------------------------
# Ablage und Paketierung
# --------------------------------------------------------------------------


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    if shutil.which("git") is None:
        pytest.skip("git nicht im PATH")
    return subprocess.run(
        ["git", *args], cwd=str(PROJECT_ROOT), capture_output=True, text=True, check=False
    )


def test_gitkeep_ist_getrackt_profil_ignoriert_schwellwerte_nicht():
    assert _git("ls-files", "--error-unmatch", "baselines/.gitkeep").returncode == 0
    base = "baselines/books.toscrape.com/book"
    assert _git("check-ignore", "-q", f"{base}/profile.html").returncode == 0
    assert _git("check-ignore", "-q", f"{base}/thresholds.json").returncode == 1


def test_profiling_ist_ein_extra_und_steht_weder_im_kern_noch_in_dev():
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = project["project"]["optional-dependencies"]
    assert any(req.startswith("ydata-profiling") for req in extras["profiling"])
    core = project["project"]["dependencies"]
    dev = [req for group in project["dependency-groups"].values() for req in group]
    assert not [req for req in (*core, *dev) if "profiling" in req or req.startswith("pandas")]


def test_lockfile_kennt_das_extra_ohne_dass_der_kern_es_zieht():
    """``uv lock`` loest alle Extras auf; installiert wird das Extra nur auf Wunsch."""
    lock = tomllib.loads((PROJECT_ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages = {package["name"]: package for package in lock["package"]}
    assert "ydata-profiling" in packages
    kintsugi = packages["kintsugi"]
    core = {dep["name"] for dep in kintsugi["dependencies"]}
    assert "ydata-profiling" not in core
    assert "ydata-profiling" in {
        dep["name"] for dep in kintsugi["optional-dependencies"]["profiling"]
    }
