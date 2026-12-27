"""Strukturbelege aus dem Vergleich Basislauf gegen gebrochenen Lauf (E1.6)."""

from __future__ import annotations

from kintsugi.classify.enums import IncidentKind
from kintsugi.harness.evidence import (
    FIELD_REMOVED,
    FILL_RATE_BELOW_BASELINE,
    UNDECLARED_CONTENT,
    VALUE_DRIFT,
    structural_evidence,
)
from kintsugi.harness.pages import Page
from kintsugi.harness.simulate import observe
from kintsugi.packs.model import SitePack

_FILLER = "<p>" + "Beschreibung der Sache, lang genug fuer den Text-Floor. " * 6 + "</p>"


def _pack() -> SitePack:
    return SitePack.model_validate(
        {
            "apiVersion": "kintsugi/v1",
            "domain": "example.test",
            "entity": "thing",
            "version": 1,
            "discovery": {"strategy": "seed_list", "seeds": ["https://example.test/1"]},
            "extract": {
                "sources": [
                    {
                        "kind": "css",
                        "fields": {
                            "upc": {"selector": "p.upc", "transform": ["strip"]},
                            "name": {"selector": "h1.name", "transform": ["strip"]},
                            "note": {"selector": "p.note", "transform": ["strip"]},
                        },
                    }
                ]
            },
            "schema": {
                "natural_key": ["upc"],
                "fields": {
                    "upc": {"type": "string", "required": True},
                    "name": {"type": "string", "required": True},
                    "note": {"type": "string", "required": False},
                },
            },
            "compliance": {
                "tos_url": "https://example.test/",
                "tos_verdict": "permits",
                "tos_reviewed_at": "2026-07-21",
                "reviewed_by": "human:sven",
                "robots_checked_at": "2026-07-21",
                "public_content": True,
                "personal_data": False,
            },
        }
    )


def _page(index: int, *, note: str = "<p class='note'>Notiz {i}</p>", extra: str = "") -> Page:
    html = (
        "<html><head><title>t</title></head><body>"
        f"<h1 class='name'>Sache {index}</h1><p class='upc'>upc-{index}</p>"
        f"{note.format(i=index)}{extra.format(i=index)}{_FILLER}</body></html>"
    )
    return Page(url=f"https://example.test/{index}", body=html.encode("utf-8"))


def _evidence(mutated: list[Page], reference: list[Page] | None = None):
    pack = _pack()
    reference = reference or [_page(i) for i in range(1, len(mutated) + 1)]
    return structural_evidence(observe(pack, reference), observe(pack, mutated))


def _ids(signals) -> list[tuple[str, str | None, IncidentKind]]:
    return [(s.id, s.field, s.incident_kind) for s in signals]


def test_identische_laeufe_liefern_keinen_beleg():
    assert _evidence([_page(1), _page(2), _page(3)]) == []


def test_entferntes_feld_ist_field_removed_nicht_fill_rate():
    signals = _evidence([_page(i, note="") for i in (1, 2, 3)])
    assert _ids(signals) == [(FIELD_REMOVED, "note", IncidentKind.field_removed)]


def test_gewandertes_feld_ist_fill_rate_unter_basisniveau():
    moved = [_page(i, note="<p class='note-v2'>Notiz {i}</p>") for i in (1, 2, 3)]
    signals = _evidence(moved)
    # Der Wert steht noch im Dokument (neues Blatt) -> Selektorbruch, kein entferntes Feld.
    assert _ids(signals) == [(FILL_RATE_BELOW_BASELINE, "note", IncidentKind.fill_rate_drop)]
    assert signals[0].observed == 0.0
    assert signals[0].threshold == 1.0


def test_anderer_wert_ist_value_drift():
    drifted = [_page(i, note="<p class='note'>ANDERS {i}</p>") for i in (1, 2, 3)]
    signals = _evidence(drifted)
    assert _ids(signals) == [(VALUE_DRIFT, "note", IncidentKind.range_violation)]
    assert signals[0].observed == 3.0


def test_neuer_inhalt_auf_jeder_seite_ist_undeclared_content():
    grown = [_page(i, extra="<p class='isbn'>ISBN {i}</p>") for i in (1, 2, 3)]
    signals = _evidence(grown)
    assert _ids(signals) == [(UNDECLARED_CONTENT, "p.isbn", IncidentKind.schema_change)]


def test_neuer_inhalt_auf_nur_einer_seite_ist_kein_beleg():
    grown = [_page(1, extra="<p class='isbn'>ISBN {i}</p>"), _page(2), _page(3)]
    assert _evidence(grown) == []


def test_geleerter_natural_key_ist_kein_field_removed():
    """Der Schluessel hat sein eigenes, staerkeres Signal (natural_key_broken)."""
    pack = _pack()
    reference = [_page(i) for i in (1, 2, 3)]
    blanked = [
        Page(url=p.url, body=p.body.replace(f"upc-{i}".encode(), b""))
        for i, p in enumerate(reference, 1)
    ]
    mutated = observe(pack, blanked)
    assert mutated.profile.natural_key_missing == 3
    signals = structural_evidence(observe(pack, reference), mutated)
    assert all(s.field != "upc" for s in signals)
    assert all(s.incident_kind is not IncidentKind.field_removed for s in signals)


def test_ungleiche_seitenmengen_liefern_keinen_beleg():
    assert _evidence([_page(1)], reference=[_page(1), _page(2)]) == []


def test_ausgefallene_seite_im_gebrochenen_lauf_liefert_keinen_beleg():
    """Ein Feld „unter Basisniveau" waere hier der Ausfall selbst (N05), kein Befund."""
    down = Page(url="https://example.test/2", body=b"", http_status=503)
    assert _evidence([_page(1), down, _page(3)]) == []
    silent = Page(url="https://example.test/2", body=b"", http_status=None)
    assert _evidence([_page(1), silent, _page(3)]) == []
