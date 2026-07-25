"""Erzeugt den offline scrapethissite.com/oscar_film-Corpus (I1.5.6, #106).

Kein Live-Abruf. Die Datenquelle ist der AJAX-Endpunkt (ein bares JSON-Array), nicht
server-gerendertes HTML — deshalb ist ``page.html.gz`` je Fixture die **rohe
JSON-Antwort** des Endpunkts (gzip). Beim Replay liefert der Corpus-Fixture-Fetcher
genau diesen Body an die xhr-Quelle zurueck (die Harness macht kein Netz), waehrend
der geparste „Baum" ungenutzt bleibt (die css-Fallback-Quelle trifft ``tr.country``
darauf nicht).

30 Fixtures: 23 Basisjahre (je 2 Filme) plus 7 Randklassen — darunter ein Jahr ohne
Filme (``var data = []`` -> null Entitaeten) und der Rand-Whitespace-Titel des
Endpunkts, den die strip-Transform glaettet.

Die expected.json wird ueber **denselben** Fixture-Fetcher wie im Replay berechnet,
damit Erwartungswert und Gate deckungsgleich sind.

Aufruf: ``uv run python tests/generate_scrapethissite_corpus.py``. Deterministisch.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "scrapethissite.com" / "oscar_film"
BASE_URL = "https://www.scrapethissite.com/pages/ajax-javascript"


def _film(
    title: str, year: int, awards: int, nominations: int, best_picture: bool | None = None
) -> dict[str, object]:
    obj: dict[str, object] = {
        "title": title,
        "year": year,
        "awards": awards,
        "nominations": nominations,
    }
    if best_picture is not None:
        obj["best_picture"] = best_picture  # nur auf Gewinner-Zeilen
    return obj


def _write_golden(
    dirname: str,
    golden_label: str,
    films: list[dict[str, object]],
    url: str,
    extra: dict[str, object],
) -> None:
    body = json.dumps(films, ensure_ascii=False).encode("utf-8")  # die rohe AJAX-Antwort
    dest = ROOT / "golden" / dirname
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "page.html.gz").write_bytes(gzip.compress(body, mtime=0))
    full = {
        "url": url,
        "fetched_at": "2026-07-24T00:00:00+00:00",
        "http_status": 200,
        "content_type": "application/json",  # der Endpunkt liefert JSON
        "content_hash": hashlib.sha256(body).hexdigest(),
        "byte_size": len(body),
        "fetcher": "httpx",
        "golden_label": golden_label,
        "synthetic": extra.get("synthetic", False),
        "derived_from": extra.get("derived_from"),
        "edit": extra.get("edit"),
    }
    (dest / "meta.json").write_text(
        json.dumps(full, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _write_taxonomy() -> None:
    """23 Basisjahre (je 2 Filme) + 7 Randklassen = 30 Verzeichnisse."""
    for n in range(1, 24):
        year = 2000 + n
        films = [
            _film(f"Film {n:02d}-A", year, n % 5, (n % 8) + 1, best_picture=True),
            _film(f"Film {n:02d}-B", year, (n + 1) % 4, (n % 6) + 1),  # kein best_picture
        ]
        _write_golden(f"baseline-{n:02d}", "baseline", films, f"{BASE_URL}/?year={year}", {})

    def edge(slug: str, films: list[dict[str, object]], edit: str) -> None:
        _write_golden(
            f"edge__{slug}",
            f"edge:{slug}",
            films,
            f"{BASE_URL}/?year=1900",
            {"synthetic": True, "derived_from": f"baseline; {edit}", "edit": edit},
        )

    edge("zero_results", [], "Jahr ohne Filme (leeres AJAX-Array)")
    edge(
        "trailing_whitespace",
        [_film("Spotlight  ", 2015, 2, 6, best_picture=True), _film("Mad Max", 2015, 6, 10)],
        "title mit Rand-Whitespace des Endpunkts (strip glaettet)",
    )
    edge(
        "missing_optional",
        [_film("Kein Sieger", 1990, 0, 3)],
        "Film ohne best_picture (optionales Feld null)",
    )
    edge(
        "special_chars",
        [_film("Cœur & Ægis: <Über> ½", 1988, 1, 2, best_picture=True)],
        "Sonderzeichen und Entitaeten im Titel",
    )
    edge(
        "very_long_value",
        [_film("Sehr langer Titel " * 15, 1995, 3, 5, best_picture=True)],
        "title auf ueber 200 Zeichen verlaengert",
    )
    edge(
        "very_short_value",
        [_film("A", 1978, 1, 1, best_picture=True)],
        "title auf ein Zeichen gekuerzt",
    )
    edge(
        "multilingual",
        [_film("日本語 café Ærø Straße Ω книга", 2001, 2, 4, best_picture=True)],
        "mehrsprachiger/Nicht-ASCII-Titel",
    )


def _json_val(value: object) -> object:
    from decimal import Decimal

    if isinstance(value, Decimal):
        return str(value)
    return value


def _write_expected_and_baseline() -> None:
    """expected.json (rows je Film) — berechnet ueber denselben Fetcher wie das Replay."""
    from kintsugi.extract.entity import extract_entities
    from kintsugi.harness.replay import _FixtureFetcher
    from kintsugi.packs.loader import load_pack
    from selectolax.lexbor import LexborHTMLParser

    pack = load_pack("scrapethissite.com", "oscar_film", root=Path("packs"))
    schema_fields = pack.schema_.fields
    key_field = pack.schema_.natural_key[0]
    optional = [name for name, fs in schema_fields.items() if not fs.required]
    optional_nonnull = dict.fromkeys(optional, 0)
    corpus_size = 0

    for meta_path in sorted((ROOT / "golden").rglob("meta.json")):
        meta = json.loads(meta_path.read_text("utf-8"))
        body = gzip.decompress((meta_path.parent / "page.html.gz").read_bytes())
        tree = LexborHTMLParser(body.decode("utf-8"))
        entities = extract_entities(
            pack, tree, fetcher=_FixtureFetcher(body, "application/json"), page_url=meta["url"]
        )
        rows: list[dict[str, object]] = []
        keys: list[object] = []
        for values, _ in entities:
            rows.append(
                {
                    name: {"value": _json_val(values.get(name)), "required": fs.required}
                    for name, fs in schema_fields.items()
                }
            )
            keys.append(_json_val(values.get(key_field)))
            corpus_size += 1
            for name in optional:
                if values.get(name) is not None:
                    optional_nonnull[name] += 1
        expected: dict[str, object] = {
            "fields": {},
            "rows": rows,
            "expected_row_count": len(entities),
            "expected_natural_keys": keys,
        }
        (meta_path.parent / "expected.json").write_text(
            json.dumps(expected, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    baseline = {
        "corpus_size": corpus_size,
        "optional_nonnull": dict(sorted(optional_nonnull.items())),
    }
    (ROOT / "baseline.json").write_text(
        json.dumps(baseline, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def main() -> None:
    golden_root = ROOT / "golden"
    if golden_root.exists():
        shutil.rmtree(golden_root)
    _write_taxonomy()
    _write_expected_and_baseline()

    from kintsugi.harness.fixtures_cli import write_index

    write_index(ROOT.parents[1])
    count = sum(1 for _ in (ROOT / "golden").iterdir())
    print(f"Scrapethissite-Corpus: {count} Golden-Fixtures.")


if __name__ == "__main__":
    main()
