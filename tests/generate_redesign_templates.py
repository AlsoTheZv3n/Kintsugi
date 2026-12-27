"""Schreibt die handgeschriebenen M12-Redesign-Templates nach ``fixtures/`` (I1.6.3b, #112).

docs/07-test-targets.md §Mutationskatalog (M12, „vollstaendiges Redesign", Zielstufe
LLM) und docs/04-self-healing.md §Reparaturstufen, Stufe 3. Je Quelle **eine**
komplett neu gesetzte Seite, die dieselben Werte traegt wie ihre Golden-Fixture
``baseline-01`` — unter anderen Tags, ohne einen gemeinsamen Klassennamen, in
anderer Verschachtelungstiefe und ohne die Attributnamen des Originals. Das Soll
(``expected.json``) ist das der Golden-Fixture: der Fall wird an der **Wertgleichheit**
gemessen, nicht daran, ob ein Selektor ueberlebt.

Die Seiten sind bewusst vollstaendig (``<head>``, Navigation, Fusszeile): Phase 4
reicht den DOM-Diff-Teilbaum genau dieser Seiten an die LLM-Stufe. Ein
Drei-Elemente-Stummel machte jenen Test hohl.

Die Markup-Quelltexte stehen **hier**, lesbar und im Review diffbar; unter
``fixtures/`` liegen sie wie jede andere Fixture als ``page.html.gz`` mit
``meta.json`` und ``expected.json`` und haengen damit im Checksummen-Manifest
(``fixtures/index.json``).

Aufruf: ``uv run python tests/generate_redesign_templates.py``. Deterministisch; ein
erneuter Lauf auf unveraendertem Baum laesst ``git diff`` leer.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
GOLDEN_LABEL = "baseline-01"

# --- books.toscrape.com ----------------------------------------------------------
# Original: <div class="product_main"><h1>, <p class="price_color">, <p class="…
# availability">, <table class="table table-striped">. Hier: Microdata auf <section>,
# eine Definitionsliste, <data>/<output>/<code> als Werttraeger.
BOOKS = """<!DOCTYPE html>
<html>
<head>
<meta http-equiv="Content-Type" content="text/html; charset=utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Baseline Book 01 | Books to Scrape</title>
<link rel="canonical" href="https://books.toscrape.com/catalogue/baseline-book-01_8001/index.html">
<link rel="stylesheet" href="/static/build/shop.7c1f2a.css">
</head>
<body data-view="product">
<header role="banner">
<a rel="home" href="/">Books to Scrape</a>
<nav aria-label="Main">
<ul>
<li><a href="/catalogue/category/books_1/index.html">All books</a></li>
<li><a href="/catalogue/category/books/travel_2/index.html">Travel</a></li>
<li><a href="/catalogue/category/books/mystery_3/index.html">Mystery</a></li>
<li><a href="/catalogue/category/books/poetry_23/index.html">Poetry</a></li>
<li><a href="/basket/">Basket</a></li>
</ul>
</nav>
</header>
<main>
<nav aria-label="Breadcrumb">
<ol>
<li><a href="/">Home</a></li>
<li><a href="/catalogue/category/books_1/index.html">Books</a></li>
<li aria-current="page">Baseline Book 01</li>
</ol>
</nav>
<section itemscope itemtype="https://schema.org/Book" data-block="product">
<header>
<h2 itemprop="name">Baseline Book 01</h2>
</header>
<dl data-block="offer" itemprop="offers" itemscope itemtype="https://schema.org/Offer">
<dt>Price</dt>
<dd><data itemprop="price" value="11.01">11.01</data> <abbr itemprop="priceCurrency">GBP</abbr></dd>
<dt>Stock</dt>
<dd><output data-role="stock-level">2</output> copies ready to ship</dd>
<dt>Product code</dt>
<dd><code itemprop="sku">ebfc44510f46a454</code></dd>
<dt>Price before tax</dt>
<dd>11.01 GBP</dd>
</dl>
<article data-block="summary">
<h3>About this book</h3>
<blockquote>Baseline Book 01 is a compelling volume in the Kintsugi offline test corpus. This
synthetic product description exists so the rendered detail page carries well over two hundred
bytes of visible text, keeping the block detector's empty-page floor satisfied for a genuine
content page.</blockquote>
</article>
<aside aria-label="Delivery">
<h3>Delivery and returns</h3>
<ul>
<li>Dispatched within two working days.</li>
<li>Free returns for thirty days after delivery.</li>
</ul>
</aside>
</section>
</main>
<footer role="contentinfo">
<small>Books to Scrape is a demo shop for web scraping exercises. Prices and ratings are
randomly assigned and have no real meaning.</small>
<nav aria-label="Legal">
<a href="/about/">About</a>
<a href="/terms/">Terms</a>
<a href="/privacy/">Privacy</a>
</nav>
</footer>
</body>
</html>
"""

# --- quotes.toscrape.com/js --------------------------------------------------------
# Original: `var data = [...]` auf einem <script>, <div class="container"> drumherum;
# die klassische Variante setzt <div class="quote"><span class="text"><small class=
# "author">. Hier: server-gerenderte <figure>/<blockquote>-Karten in einer Liste,
# kein Skript mit den Daten.
QUOTES = """<!DOCTYPE html>
<html>
<head>
<meta http-equiv="Content-Type" content="text/html; charset=utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Quotes to Scrape</title>
<link rel="canonical" href="https://quotes.toscrape.com/js/page/1/">
<link rel="stylesheet" href="/static/build/quotes.41d0e9.css">
</head>
<body data-view="quote-list">
<header role="banner">
<a rel="home" href="/">Quotes to Scrape</a>
<nav aria-label="Main">
<ul>
<li><a href="/">Latest</a></li>
<li><a href="/tag/">Topics</a></li>
<li><a href="/authors/">Authors</a></li>
<li><a href="/login">Login</a></li>
</ul>
</nav>
</header>
<main>
<h2>Latest quotes</h2>
<ol data-list="quotes">
<li>
<figure itemscope itemtype="https://schema.org/Quotation">
<blockquote itemprop="text">Zitat 01-A ueber das Leben und die Wahrheit.</blockquote>
<figcaption>
<a rel="author" itemprop="creator" href="/author/autor-01-alpha">Autor 01 Alpha</a>
<ul aria-label="Topics">
<li><a rel="tag" href="/tag/leben/">leben</a></li>
<li><a rel="tag" href="/tag/wahrheit/">wahrheit</a></li>
</ul>
</figcaption>
</figure>
</li>
<li>
<figure itemscope itemtype="https://schema.org/Quotation">
<blockquote itemprop="text">Zitat 01-B ueber Mut und Zeit.</blockquote>
<figcaption>
<a rel="author" itemprop="creator" href="/author/autor-01-beta">Autor 01 Beta</a>
<ul aria-label="Topics">
<li><a rel="tag" href="/tag/mut/">mut</a></li>
</ul>
</figcaption>
</figure>
</li>
</ol>
<nav aria-label="Pagination">
<a rel="next" href="/js/page/2/">Older quotes</a>
</nav>
<aside aria-label="Popular topics">
<h3>Popular topics</h3>
<ul>
<li><a rel="tag" href="/tag/liebe/">liebe</a></li>
<li><a rel="tag" href="/tag/inspiration/">inspiration</a></li>
<li><a rel="tag" href="/tag/humor/">humor</a></li>
</ul>
</aside>
</main>
<footer role="contentinfo">
<small>Quotes by Goodreads. Made for people who learn web scraping; the quotes on this
page are test data and carry no editorial meaning.</small>
<nav aria-label="Legal">
<a href="/about/">About</a>
<a href="/terms/">Terms</a>
</nav>
</footer>
<script src="/static/build/quotes.41d0e9.js" defer></script>
</body>
</html>
"""

# --- scrapethissite.com ------------------------------------------------------------
# Original: der AJAX-Endpunkt liefert ein bares JSON-Array mit den Schluesseln title,
# year, awards, nominations, best_picture. Hier: die Filme stehen server-gerendert in
# der Seite, als <article>-Karten mit Definitionslisten; den JSON-Endpunkt gibt es
# nicht mehr, unter seiner Adresse antwortet diese HTML-Seite.
SCRAPETHISSITE = """<!DOCTYPE html>
<html>
<head>
<meta http-equiv="Content-Type" content="text/html; charset=utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Oscar Winning Films 2001 | Scrape This Site</title>
<link rel="canonical" href="https://www.scrapethissite.com/pages/ajax-javascript/?year=2001">
<link rel="stylesheet" href="/static/build/site.9b3e77.css">
</head>
<body data-view="film-list">
<header role="banner">
<a rel="home" href="/">Scrape This Site</a>
<nav aria-label="Main">
<ul>
<li><a href="/pages/">Sandbox</a></li>
<li><a href="/lessons/">Lessons</a></li>
<li><a href="/faq/">FAQ</a></li>
<li><a href="/login/">Login</a></li>
</ul>
</nav>
</header>
<main>
<h2>Oscar Winning Films</h2>
<nav aria-label="Ceremony">
<a href="?season=2000">2000</a>
<a aria-current="page" href="?season=2001">2001</a>
<a href="?season=2002">2002</a>
</nav>
<section data-season="2001">
<article itemscope itemtype="https://schema.org/Movie">
<h4 itemprop="name">Film 01-A</h4>
<dl>
<dt>Ceremony</dt>
<dd><time itemprop="dateCreated" datetime="2001">2001</time></dd>
<dt>Oscars won</dt>
<dd><data itemprop="award" value="1">1</data></dd>
<dt>Times nominated</dt>
<dd><data data-role="nominated" value="2">2</data></dd>
<dt>Top prize</dt>
<dd><data data-role="top-prize" value="true">Best Picture winner</data></dd>
</dl>
</article>
<article itemscope itemtype="https://schema.org/Movie">
<h4 itemprop="name">Film 01-B</h4>
<dl>
<dt>Ceremony</dt>
<dd><time itemprop="dateCreated" datetime="2001">2001</time></dd>
<dt>Oscars won</dt>
<dd><data itemprop="award" value="2">2</data></dd>
<dt>Times nominated</dt>
<dd><data data-role="nominated" value="2">2</data></dd>
</dl>
</article>
</section>
<aside aria-label="About this list">
<h3>About this list</h3>
<blockquote>The list shows the films honoured at the Academy Awards ceremony of the selected
season, with the number of Oscars each of them won and how often it was nominated.</blockquote>
</aside>
</main>
<footer role="contentinfo">
<small>Scrape This Site is a public sandbox for learning web scraping. The films on this
page are test data.</small>
<nav aria-label="Legal">
<a href="/about/">About</a>
<a href="/terms/">Terms</a>
</nav>
</footer>
</body>
</html>
"""

TEMPLATES: dict[tuple[str, str], str] = {
    ("books.toscrape.com", "book"): BOOKS,
    ("quotes.toscrape.com", "quote"): QUOTES,
    ("scrapethissite.com", "oscar_film"): SCRAPETHISSITE,
}


def _write(fixtures: Path, domain: str, entity: str, html: str) -> Path:
    golden = fixtures / domain / entity / "golden" / GOLDEN_LABEL
    golden_meta = json.loads((golden / "meta.json").read_text(encoding="utf-8"))
    body = html.encode("utf-8")

    dest = fixtures / domain / entity / "redesign" / GOLDEN_LABEL
    if dest.parent.exists():
        shutil.rmtree(dest.parent)
    dest.mkdir(parents=True)
    (dest / "page.html.gz").write_bytes(gzip.compress(body, mtime=0))
    # Dasselbe Soll wie die Golden-Fixture: Wertgleichheit, nicht Selektor-Ueberleben.
    (dest / "expected.json").write_bytes((golden / "expected.json").read_bytes())
    meta = {
        "url": golden_meta["url"],
        "fetched_at": "2026-12-27T00:00:00+00:00",
        "http_status": 200,
        "content_type": "text/html",
        "content_hash": hashlib.sha256(body).hexdigest(),
        "byte_size": len(body),
        "fetcher": "hand-authored",
        "golden_label": "edge:redesign",
        "synthetic": True,
        "derived_from": f"golden/{GOLDEN_LABEL}; handgeschriebenes Redesign (M12)",
        "edit": "dieselben Werte, andere Tags, keine gemeinsamen Klassen- oder Attributnamen",
    }
    (dest / "meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    return dest


def build(fixtures: Path = FIXTURES) -> list[Path]:
    """Schreibt alle Templates unter ``fixtures`` und gibt ihre Verzeichnisse zurueck."""
    return [_write(fixtures, domain, entity, html) for (domain, entity), html in TEMPLATES.items()]


def main() -> None:
    for dest in build(FIXTURES):
        print(dest.relative_to(FIXTURES).as_posix())

    from kintsugi.harness.fixtures_cli import write_index

    write_index(FIXTURES)


if __name__ == "__main__":
    main()
