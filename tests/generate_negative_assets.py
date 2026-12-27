"""Schreibt die Negativ-Assets N01-N03 nach ``fixtures/<domain>/negative/`` (I1.6.5, #114).

docs/07-test-targets.md §Mutationskatalog (Negativfaelle) und docs/04-self-healing.md
§„Vorpruefung: darf ueberhaupt geheilt werden". N01 (Consent-Wall/CAPTCHA) und N02
(Soft-404) sind handgeschriebene, vollstaendige Seiten — ``<head>``, Navigation,
Fusszeile, Inline-Skripte —, ausgeliefert mit HTTP 200. N03 (A/B-Variante) ist die
Golden-Fixture ``baseline-01`` mit permutierter Geschwisterreihenfolge und wird von
``kintsugi.harness.mutations.negative.ab_variant`` berechnet, damit der Inhalt
nachweislich identisch bleibt.

Je Quelle eine andere Erscheinungsform, weil die Vorpruefung keine davon am
Statuscode erkennt:

==================  ==============================  ==============================
Quelle              N01 (Verdikt ``blocked``)       N02 (Verdikt ``soft_404``)
==================  ==============================  ==============================
books               OneTrust-Consent-Wall           ``<title>`` nennt 404
quotes              „Are you a human?" (hCaptcha)   ``.error-404``-Container
scrapethissite      Cloudflare-Interstitial         Fliesstext „could not be found"
==================  ==============================  ==============================

Die Markup-Quelltexte stehen hier, lesbar und im Review diffbar. Aufruf:
``uv run python tests/generate_negative_assets.py``. Deterministisch.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
GOLDEN_LABEL = "baseline-01"

_NAV = """<nav class="site-nav" aria-label="Main">
<a href="/">{home}</a>
<a href="{second_href}">{second}</a>
<a href="{third_href}">{third}</a>
</nav>"""

_FOOTER = """<footer class="site-footer">
<p>{blurb}</p>
<p class="footer-note">This website is provided for educational purposes. Its content is
generated test data and does not describe real products, people or events. Automated
access is welcome as long as it stays polite: identify your client, respect the published
crawl rules and keep the request rate low.</p>
<nav aria-label="Legal">
<a href="/privacy/">Privacy policy</a>
<a href="/cookies/">Cookie policy</a>
<a href="/terms/">Terms of use</a>
<a href="/accessibility/">Accessibility</a>
<a href="/imprint/">Imprint</a>
</nav>
<p class="copyright">Last updated in December 2026.</p>
</footer>"""

# --- N01: Consent-Wall / CAPTCHA / Challenge (HTTP 200, kein Inhalt) ---------------

N01_BOOKS = (
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Books to Scrape</title>
<script>
window.dataLayer = window.dataLayer || [];
window.dataLayer.push({event: "consent_pending", region: "EU", banner: "v6.34"});
</script>
<script src="https://cdn.cookielaw.org/scripttemplates/otSDKStub.js"
  data-domain-script="0f3a9c2e-test"></script>
</head>
<body class="consent-pending no-scroll">
"""
    + _NAV.format(
        home="Books to Scrape",
        second="All books",
        second_href="/catalogue/category/books_1/index.html",
        third="Basket",
        third_href="/basket/",
    )
    + """
<div id="onetrust-consent-sdk">
<div class="onetrust-pc-dark-filter" aria-hidden="true"></div>
<div id="onetrust-banner-sdk" role="dialog" aria-modal="true" aria-label="Privacy">
<h2 id="onetrust-policy-title">We value your privacy</h2>
<p id="onetrust-policy-text">We and our partners store and access information on your device,
such as cookies, and process personal data, such as unique identifiers, to personalise
content and ads, to measure their performance and to learn more about our audience. You can
accept all cookies, reject everything that is not strictly necessary, or manage your choices
at any time in the cookie settings. This page cannot be displayed until you have made a
choice.</p>
<div class="banner-actions">
<button id="onetrust-accept-btn-handler" type="button">Accept all cookies</button>
<button id="onetrust-reject-all-handler" type="button">Reject all</button>
<button id="onetrust-pc-btn-handler" type="button">Cookie settings</button>
</div>
</div>
</div>
<main id="content" aria-hidden="true"></main>
"""
    + _FOOTER.format(blurb="Books to Scrape is a demo shop for web scraping exercises.")
    + """
<script>
function OptanonWrapper() {
  var groups = window.OnetrustActiveGroups || "";
  if (groups.indexOf("C0002") === -1) { document.body.classList.add("consent-pending"); }
}
</script>
</body>
</html>
"""
)

N01_QUOTES = (
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Quotes to Scrape</title>
<script src="https://js.hcaptcha.com/1/api.js" async defer></script>
<script>
var challenge = {issued: 1767052800, ttl: 300, attempt: 1, provider: "hcaptcha"};
function onVerified(response) { document.getElementById("verify-form").submit(); }
</script>
</head>
<body class="challenge">
"""
    + _NAV.format(
        home="Quotes to Scrape",
        second="Topics",
        second_href="/tag/",
        third="Login",
        third_href="/login",
    )
    + """
<main class="challenge-box">
<h1>Are you a human?</h1>
<p>We have noticed an unusual number of requests coming from your network. Before you can
continue to the quotes, please confirm that you are not a robot by completing the check
below. This helps us keep the site available for everyone. If you believe you are seeing
this page by mistake, wait a few minutes and try again, or contact the site owner and quote
the request id shown at the bottom of this page.</p>
<form id="verify-form" method="post" action="/verify">
<div class="h-captcha" data-sitekey="10000000-ffff-ffff-ffff-000000000001"
  data-callback="onVerified"></div>
<noscript>Please enable JavaScript to complete the verification.</noscript>
<button type="submit">Continue</button>
</form>
<p class="request-id">Request id: 7f2c-41aa-b9d3</p>
<details>
<summary>Why do I have to complete this check?</summary>
<p>Completing the check proves that you are a person and gives you temporary access to the
site. Automated clients that send many requests in a short time are asked to slow down
first.</p>
</details>
</main>
"""
    + _FOOTER.format(blurb="Quotes by Goodreads. Made for people who learn web scraping.")
    + """
</body>
</html>
"""
)

N01_SCRAPETHISSITE = (
    """<!DOCTYPE html>
<html lang="en-US">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>Just a moment...</title>
<script>
(function () {
  window._cf_chl_opt = {cvId: "3", cZone: "www.scrapethissite.com", cType: "managed"};
  window._cf_chl_opt.cRay = "8a1f0c2d4e6b7a90";
  var handle = document.createElement("script");
  handle.src = "/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1?ray=8a1f0c2d4e6b7a90";
  document.getElementsByTagName("head")[0].appendChild(handle);
})();
</script>
</head>
<body class="no-js">
"""
    + _NAV.format(
        home="www.scrapethissite.com",
        second="Why am I seeing this page?",
        second_href="#why",
        third="What can I do?",
        third_href="#what",
    )
    + """
<main class="main-wrapper" role="main">
<h1 class="zone-name-title">www.scrapethissite.com</h1>
<div id="cf-wrapper">
<div class="cf-browser-verification cf-im-under-attack">
<h2 id="challenge-running">Checking if the site connection is secure</h2>
<p id="why">www.scrapethissite.com needs to review the security of your connection before
proceeding. This process is automatic. Your browser will redirect to your requested content
shortly. Please allow up to five seconds.</p>
<p id="what">Enable JavaScript and cookies to continue. If the page does not reload on its
own, your network may be sending automated requests.</p>
<noscript><p>Enable JavaScript and cookies to continue.</p></noscript>
</div>
</div>
</main>
"""
    + _FOOTER.format(
        blurb="Ray ID: 8a1f0c2d4e6b7a90. Performance and security by the edge network."
    )
    + """
</body>
</html>
"""
)

# --- N02: Soft-404 (HTTP 200, Fehlerinhalt) ------------------------------------------

N02_BOOKS = (
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>404 Not Found | Books to Scrape</title>
<link rel="stylesheet" href="/static/oscar/css/styles.css">
<script>
window.dataLayer = window.dataLayer || [];
window.dataLayer.push({event: "page_view", template: "missing", status: 200});
</script>
</head>
<body class="default">
"""
    + _NAV.format(
        home="Books to Scrape",
        second="All books",
        second_href="/catalogue/category/books_1/index.html",
        third="Basket",
        third_href="/basket/",
    )
    + """
<main class="container-fluid page">
<div class="page_inner">
<h1>Oops! We can't find that book</h1>
<p class="lead">The page you requested could not be found. It may have been moved, renamed or
taken out of the catalogue. The address you followed might also be out of date, or it may
have been typed incorrectly.</p>
<p>Here are a few things you can try instead:</p>
<ul>
<li>Go back to the <a href="/">home page</a> and browse the catalogue from there.</li>
<li>Have a look at the <a href="/catalogue/category/books_1/index.html">full list of books</a>.</li>
<li>Use the category menu on the left to find books on a similar subject.</li>
</ul>
<form class="search" method="get" action="/search/">
<label for="q">Search the catalogue</label>
<input id="q" name="q" type="search" placeholder="Title or author">
<button type="submit">Search</button>
</form>
</div>
</main>
"""
    + _FOOTER.format(blurb="Books to Scrape is a demo shop for web scraping exercises.")
    + """
</body>
</html>
"""
)

N02_QUOTES = (
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Quotes to Scrape</title>
<link rel="stylesheet" href="/static/bootstrap.min.css">
<link rel="stylesheet" href="/static/main.css">
<script>
var page = {template: "error", requested: "/js/page/99/", served: 200};
</script>
</head>
<body>
"""
    + _NAV.format(
        home="Quotes to Scrape",
        second="Topics",
        second_href="/tag/",
        third="Login",
        third_href="/login",
    )
    + """
<main class="container">
<section class="error-404 not-found">
<h1>Nothing to see here</h1>
<p>There are no quotes at this address. The list you were reading may have become shorter
since you opened it, or the link that brought you here points past the last page. Quotes are
added and removed from time to time, so page numbers do not stay the same for ever.</p>
<p>You could start again from the <a href="/">first page</a>, pick one of the
<a href="/tag/">topics</a>, or look up an author you already know.</p>
<p>If you followed a link from another website, the link is probably out of date. You are
welcome to tell the owner of that website about it.</p>
<ul class="suggestions">
<li><a href="/tag/love/">love</a></li>
<li><a href="/tag/inspirational/">inspirational</a></li>
<li><a href="/tag/life/">life</a></li>
<li><a href="/tag/humor/">humor</a></li>
</ul>
</section>
</main>
"""
    + _FOOTER.format(blurb="Quotes by Goodreads. Made for people who learn web scraping.")
    + """
</body>
</html>
"""
)

N02_SCRAPETHISSITE = (
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Scrape This Site | A public sandbox for learning web scraping</title>
<link rel="stylesheet" href="/static/css/styles.css">
<script>
var analytics = {page: "missing", endpoint: "/pages/ajax-javascript/", ajax: true, status: 200};
</script>
</head>
<body>
"""
    + _NAV.format(
        home="Scrape This Site",
        second="Sandbox",
        second_href="/pages/",
        third="Lessons",
        third_href="/lessons/",
    )
    + """
<main class="container">
<div class="row">
<div class="col-md-12">
<h1>Something went missing</h1>
<p class="lead">Sorry, the page you were looking for could not be found. The sandbox has been
reorganised and some of its exercises now live at a different address.</p>
<p>The Oscar winning films exercise is still part of the sandbox. Open the list of pages to
find its current location, or go back to the start page and follow the links from there. If
you arrived here from a bookmark, please update it.</p>
<p>Looking for something else? The lessons explain how each exercise is built, and the
frequently asked questions cover the most common problems people run into while they learn
to collect data from web pages.</p>
<p><a class="btn btn-primary" href="/pages/">Browse the sandbox</a>
<a class="btn btn-default" href="/">Back to the start page</a></p>
</div>
</div>
</main>
"""
    + _FOOTER.format(blurb="Scrape This Site is a public sandbox for learning web scraping.")
    + """
</body>
</html>
"""
)

# (Pack-Verzeichnis, Entitaet) -> {Asset-id -> (HTML, Label, erwartetes Verdikt, Edit-Notiz)}
ASSETS: dict[tuple[str, str], dict[str, tuple[str, str, str, str]]] = {
    ("books.toscrape.com", "book"): {
        "N01": (N01_BOOKS, "edge:consent_wall", "blocked", "OneTrust-Consent-Wall statt Inhalt"),
        "N02": (N02_BOOKS, "edge:soft_404", "soft_404", "Fehlerseite, <title> nennt 404"),
    },
    ("quotes.toscrape.com", "quote"): {
        "N01": (N01_QUOTES, "edge:consent_wall", "blocked", "hCaptcha-Abfrage statt Inhalt"),
        "N02": (N02_QUOTES, "edge:soft_404", "soft_404", "Fehlerseite im .error-404-Container"),
    },
    ("scrapethissite.com", "oscar_film"): {
        "N01": (
            N01_SCRAPETHISSITE,
            "edge:consent_wall",
            "blocked",
            "Cloudflare-Interstitial statt der JSON-Antwort",
        ),
        "N02": (
            N02_SCRAPETHISSITE,
            "edge:soft_404",
            "soft_404",
            "Fehlerseite (Fliesstext) statt der JSON-Antwort",
        ),
    },
}


def _write(
    dest: Path,
    body: bytes,
    *,
    url: str,
    content_type: str,
    label: str,
    verdict: str,
    edit: str,
    fetcher: str,
) -> None:
    dest.mkdir(parents=True)
    (dest / "page.html.gz").write_bytes(gzip.compress(body, mtime=0))
    meta = {
        "url": url,
        "fetched_at": "2026-12-27T00:00:00+00:00",
        "http_status": 200,
        "content_type": content_type,
        "content_hash": hashlib.sha256(body).hexdigest(),
        "byte_size": len(body),
        "fetcher": fetcher,
        "golden_label": label,
        "synthetic": True,
        "derived_from": f"golden/{GOLDEN_LABEL}; {edit}",
        "edit": edit,
        "expected_precheck_verdict": verdict,
    }
    (dest / "meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )


def build(fixtures: Path = FIXTURES) -> list[Path]:
    """Schreibt alle neun Assets unter ``fixtures`` und gibt ihre Verzeichnisse zurueck."""
    from kintsugi.harness.mutations.negative import ab_variant
    from kintsugi.harness.pages import Page
    from kintsugi.packs.loader import load_pack

    written: list[Path] = []
    for (domain, entity), assets in ASSETS.items():
        golden = fixtures / domain / entity / "golden" / GOLDEN_LABEL
        golden_meta = json.loads((golden / "meta.json").read_text(encoding="utf-8"))
        root = fixtures / domain / "negative"
        if root.exists():
            shutil.rmtree(root)

        for asset_id, (html, label, verdict, edit) in assets.items():
            _write(
                root / asset_id,
                html.encode("utf-8"),
                url=golden_meta["url"],
                content_type="text/html",
                label=label,
                verdict=verdict,
                edit=edit,
                fetcher="hand-authored",
            )
            written.append(root / asset_id)

        # N03: die Golden-Seite selbst, nur anders angeordnet.
        pack = load_pack(domain, entity)
        page = Page(
            url=golden_meta["url"],
            body=gzip.decompress((golden / "page.html.gz").read_bytes()),
            content_type=golden_meta["content_type"],
            label=GOLDEN_LABEL,
        )
        _write(
            root / "N03",
            ab_variant(pack, page).body,
            url=golden_meta["url"],
            content_type=golden_meta["content_type"],
            label="edge:ab_variant",
            verdict="ok",
            edit="A/B-Variante: Inhalt identisch, Geschwisterreihenfolge permutiert",
            fetcher="derived",
        )
        written.append(root / "N03")
    return written


def main() -> None:
    for dest in build(FIXTURES):
        print(dest.relative_to(FIXTURES).as_posix())

    from kintsugi.harness.fixtures_cli import write_index

    write_index(FIXTURES)


if __name__ == "__main__":
    main()
