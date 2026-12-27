"""Der Runner ueber die Mehrzeilen-Packs: quotes und scrapethissite (#129).

books traegt eine Entitaet je Seite; die beiden anderen Phase-1-Quellen tragen N.
Diese Tests fahren beide Packs end to end gegen Postgres und einen lokalen Server:
jede Zeile jeder Seite wird geschrieben, die Nenner zaehlen Zeilen statt Seiten, und
die AJAX-Antwort — nicht die Huelle, die sie nachlaedt — ist der Beleg der Zeilen.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from kintsugi.config import Settings
from kintsugi.fetch.http import HttpFetcher
from kintsugi.fetch.ratelimit import DomainLimiter
from kintsugi.harness.pages import load_baseline
from kintsugi.packs.loader import load_pack
from kintsugi.packs.model import SitePack
from kintsugi.runner import RunResult, run
from kintsugi.storage.db import get_engine
from kintsugi.storage.tables import record, site_pack, snapshot
from kintsugi.storage.tables import run as run_table
from sqlalchemy import Connection, func, insert, select, text

from tests.fixture_server import Route, SiteServer, quotes_routes, scrapethissite_routes

pytestmark = pytest.mark.integration

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONTACT = "kintsugi-bot (+mailto:ops@example.com)"
AJAX = "/pages/ajax-javascript/"
CONSENT_WALL = (
    b'<html><head><title>Consent</title></head><body><div id="onetrust-consent-sdk">'
    b"We value your privacy</div><p>Please accept to continue.</p></body></html>"
)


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
def quotes_site():
    with SiteServer(quotes_routes()) as server:
        yield server


@pytest.fixture
def films_site():
    with SiteServer(scrapethissite_routes()) as server:
        yield server


def _expected_rows(source_key: str) -> int:
    return sum(item.expected.expected_row_count for item in load_baseline(source_key).golden)


def _activate(conn: Connection, pack: SitePack) -> UUID:
    pack_id: UUID = conn.execute(
        insert(site_pack)
        .values(
            domain=pack.domain,
            entity=pack.entity,
            version=1,
            spec=json.loads(pack.model_dump_json(by_alias=True)),
            created_by="human:test",
            status="active",
            activated_at=func.now(),
        )
        .returning(site_pack.c.id)
    ).scalar_one()
    conn.commit()  # die separate run()-Connection muss das aktive Pack sehen
    return pack_id


def _quotes_pack(base: str) -> SitePack:
    pack = load_pack("quotes.toscrape.com", "quote", root=Path("packs"))
    pages = len(load_baseline("quotes_js").pages)
    return pack.model_copy(
        update={
            "discovery": pack.discovery.model_copy(
                update={"url_template": f"{base}/js/page/{{n}}/", "page_stop": pages}
            ),
            "fetch": pack.fetch.model_copy(update={"rate_limit_rps": 2000.0}),
        }
    )


def _films_pack(base: str) -> SitePack:
    pack = load_pack("scrapethissite.com", "oscar_film", root=Path("packs"))
    years = [page.url.rsplit("=", 1)[1] for page in load_baseline("scrapethissite_ajax").pages]
    xhr, *rest = pack.extract.sources
    endpoint = f"{base}{AJAX}?ajax=true&year={{year}}"
    return pack.model_copy(
        update={
            "discovery": pack.discovery.model_copy(
                update={
                    "seeds": [f"{base}{AJAX}?year={year}" for year in years],
                    "max_urls_per_run": 50,
                }
            ),
            "fetch": pack.fetch.model_copy(update={"rate_limit_rps": 2000.0}),
            "extract": pack.extract.model_copy(
                update={"sources": [xhr.model_copy(update={"endpoint": endpoint}), *rest]}
            ),
        }
    )


def _run(domain: str, tmp_path, **kwargs) -> RunResult:
    fetcher = HttpFetcher(
        Settings(contact=CONTACT), limiter=DomainLimiter(2000.0, 4), respect_robots=True
    )
    settings = Settings(contact=CONTACT, snapshot_root=tmp_path / "bronze")
    return run(domain, fetcher=fetcher, settings=settings, **kwargs)


def _count(conn: Connection, table, *where) -> int:
    return conn.execute(select(func.count()).select_from(table).where(*where)).scalar_one()


def _fill_rates(conn: Connection, run_id: UUID) -> dict[str, float]:
    metrics = conn.execute(select(run_table.c.metrics).where(run_table.c.id == run_id)).scalar_one()
    rates: dict[str, float] = metrics["quality"]["fill_rate"]
    return rates


def _open_incidents(conn: Connection) -> list[tuple[str, str]]:
    return [
        (row.kind, row.severity)
        for row in conn.execute(
            text("select kind, severity from incident where closed_at is null order by kind")
        )
    ]


# --- quotes: N Zitate je Seite, die Listen-Seite ist die Datenseite ------------------


def test_quotes_jedes_zitat_jeder_seite_wird_geschrieben(conn, quotes_site, tmp_path):
    _activate(conn, _quotes_pack(quotes_site.base_url))
    pages = len(load_baseline("quotes_js").pages)
    rows = _expected_rows("quotes_js")
    assert rows > pages  # sonst unterschiede der Test Zeilen nicht von Seiten

    result = _run("quotes.toscrape.com", tmp_path)

    assert result.status == "ok", result.error
    assert _count(conn, record, record.c.valid_to.is_(None)) == rows
    assert result.counters.rows_extracted == rows
    assert result.counters.rows_valid == rows
    assert result.counters.rows_considered == rows  # je Entitaet, nicht je Seite
    assert result.counters.urls_discovered == pages
    assert _count(conn, snapshot) == pages
    assert _open_incidents(conn) == []


def test_quotes_jede_seite_wird_genau_einmal_geholt(conn, quotes_site, tmp_path):
    """``emit: pages`` zaehlt die Seiten nur auf — geholt wird jede einmal, vom Runner."""
    _activate(conn, _quotes_pack(quotes_site.base_url))
    _run("quotes.toscrape.com", tmp_path)
    for n in range(1, len(load_baseline("quotes_js").pages) + 1):
        assert quotes_site.hits(f"/js/page/{n}/") == 1


def test_quotes_fill_rates_liegen_in_null_bis_eins(conn, quotes_site, tmp_path):
    _activate(conn, _quotes_pack(quotes_site.base_url))
    result = _run("quotes.toscrape.com", tmp_path)
    rates = _fill_rates(conn, result.run_id)
    assert rates
    assert all(0.0 <= rate <= 1.0 for rate in rates.values()), rates
    assert rates["quote_id"] == 1.0


def test_quotes_zweiter_lauf_zaehlt_unveraenderte_zeilen_nicht_seiten(conn, quotes_site, tmp_path):
    _activate(conn, _quotes_pack(quotes_site.base_url))
    rows = _expected_rows("quotes_js")
    _run("quotes.toscrape.com", tmp_path)

    second = _run("quotes.toscrape.com", tmp_path)

    assert second.status == "ok", second.error
    assert second.counters.rows_extracted == 0  # jede Seite versionsbewusst unveraendert
    assert second.counters.rows_unchanged == rows
    assert second.counters.rows_considered == rows
    assert second.counters.meets_min_rows(rows)
    assert _count(conn, record) == rows  # keine neue Version
    assert _open_incidents(conn) == []


def test_quotes_ausgefallene_seite_belegt_einen_platz_und_ist_degraded(conn, quotes_site, tmp_path):
    _activate(conn, _quotes_pack(quotes_site.base_url))
    rows = _expected_rows("quotes_js")
    lost = load_baseline("quotes_js").golden[2].expected.expected_row_count
    quotes_site.routes["/js/page/3/"] = Route(b"", status=503)

    result = _run("quotes.toscrape.com", tmp_path)

    assert result.status == "degraded"
    assert _count(conn, record) == rows - lost
    assert result.counters.rows_considered == rows - lost + 1  # die Seite: ein Platz
    rates = _fill_rates(conn, result.run_id)
    assert all(0.0 < rate < 1.0 for rate in rates.values()), rates
    # Der Incident wird geoeffnet (die Daten sind unvollstaendig), auf warn.
    assert set(_open_incidents(conn)) == {("fill_rate_drop", "warn")}


# --- scrapethissite: die Zeilen kommen aus dem AJAX-Endpunkt der Seite ---------------


def test_filme_end_to_end_ok_und_jede_ajax_antwort_ist_ein_snapshot(conn, films_site, tmp_path):
    _activate(conn, _films_pack(films_site.base_url))
    pages = len(load_baseline("scrapethissite_ajax").pages)
    rows = _expected_rows("scrapethissite_ajax")

    result = _run("scrapethissite.com", tmp_path)

    assert result.status == "ok", result.error
    assert _count(conn, record, record.c.valid_to.is_(None)) == rows
    assert result.counters.rows_considered == rows
    # Je Jahr zwei Snapshots: die Huelle und die AJAX-Antwort.
    assert _count(conn, snapshot, snapshot.c.content_type == "application/json") == pages
    assert _count(conn, snapshot, snapshot.c.content_type == "text/html") == pages
    assert _open_incidents(conn) == []


def test_filme_zeigen_auf_die_ajax_antwort_nicht_auf_die_huelle(conn, films_site, tmp_path):
    _activate(conn, _films_pack(films_site.base_url))
    _run("scrapethissite.com", tmp_path)
    kinds = conn.execute(
        select(snapshot.c.content_type, func.count())
        .select_from(record.join(snapshot, snapshot.c.id == record.c.snapshot_id))
        .group_by(snapshot.c.content_type)
    ).all()
    assert [tuple(row) for row in kinds] == [
        ("application/json", _expected_rows("scrapethissite_ajax"))
    ]
    urls = conn.execute(
        select(snapshot.c.url)
        .select_from(record.join(snapshot, snapshot.c.id == record.c.snapshot_id))
        .distinct()
    ).scalars()
    assert all("ajax=true" in url for url in urls)


def test_filme_endpunkt_wird_mit_dem_deklarierten_header_geholt(conn, films_site, tmp_path):
    _activate(conn, _films_pack(films_site.base_url))
    _run("scrapethissite.com", tmp_path)
    ajax = [headers for path, headers in films_site.requests if "ajax=true" in path]
    assert len(ajax) == len(load_baseline("scrapethissite_ajax").pages)
    assert all(headers.get("x-requested-with") == "XMLHttpRequest" for headers in ajax)
    assert all("kintsugi" in headers.get("user-agent", "") for headers in ajax)


def test_filme_fill_rates_liegen_in_null_bis_eins(conn, films_site, tmp_path):
    _activate(conn, _films_pack(films_site.base_url))
    result = _run("scrapethissite.com", tmp_path)
    rates = _fill_rates(conn, result.run_id)
    assert rates
    assert all(0.0 <= rate <= 1.0 for rate in rates.values()), rates
    assert rates["film_id"] == rates["title"] == 1.0


def test_filme_unveraenderte_huelle_verdeckt_keine_geaenderten_daten(conn, films_site, tmp_path):
    """Die Huelle aendert sich nie; die Daten dahinter schon. Kein Kurzschluss."""
    _activate(conn, _films_pack(films_site.base_url))
    rows = _expected_rows("scrapethissite_ajax")
    _run("scrapethissite.com", tmp_path)

    second = _run("scrapethissite.com", tmp_path)
    assert second.status == "ok", second.error
    assert second.counters.rows_extracted == rows  # wieder extrahiert, nichts uebersprungen
    assert second.counters.rows_unchanged == 0
    assert _count(conn, record) == rows  # payload-gleich: keine neue Version

    path = next(key for key in films_site.routes if "ajax=true" in key)
    films = json.loads(films_site.routes[path].body)
    films[0]["awards"] = int(films[0]["awards"]) + 1
    films_site.routes[path] = Route(json.dumps(films).encode("utf-8"), "application/json")

    third = _run("scrapethissite.com", tmp_path)
    assert third.status == "ok", third.error
    assert third.counters.rows_versioned == 1
    assert _count(conn, record) == rows + 1
    assert _count(conn, record, record.c.valid_to.is_(None)) == rows


def test_filme_ausgefallener_endpunkt_ist_ein_teilausfall(conn, films_site, tmp_path):
    _activate(conn, _films_pack(films_site.base_url))
    rows = _expected_rows("scrapethissite_ajax")
    path = next(key for key in films_site.routes if "ajax=true" in key)
    lost = len(json.loads(films_site.routes[path].body))
    films_site.routes[path] = Route(b"", "text/plain", status=503)

    result = _run("scrapethissite.com", tmp_path)

    assert result.status == "degraded"
    assert _count(conn, record) == rows - lost
    assert result.counters.rows_considered == rows - lost + 1
    assert result.counters.http.get(503) == 1


def test_filme_consent_wall_statt_json_bricht_die_domain_ab(conn, films_site, tmp_path):
    _activate(conn, _films_pack(films_site.base_url))
    for path in [key for key in films_site.routes if "ajax=true" in key]:
        films_site.routes[path] = Route(CONSENT_WALL)

    result = _run("scrapethissite.com", tmp_path)

    assert result.status == "degraded"
    assert _open_incidents(conn) == [("blocked", "warn")]
    assert _count(conn, record) == 0
    # Abbruch beim ersten Treffer: genau eine AJAX-Anfrage ging hinaus.
    assert sum(1 for path, _ in films_site.requests if "ajax=true" in path) == 1
