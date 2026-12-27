"""M08, Datumsvariante: ISO-Datum -> TT.MM.JJJJ (#110).

docs/07 nennt M08 zweiteilig; ohne diese Haelfte liefe der Fall gruen und pruefte
nur den Dezimaltrenner. Keine der drei Phase-1-Quellen rendert ein Datum — der
AJAX-Endpunkt von scrapethissite liefert allein ``year``. Die Variante stellt ihre
Vorbedingung deshalb selbst her (wie M02 die Hash-Klasse): aus dem Jahr jeder Zeile
entsteht ein ISO-Datum mit Uhrzeit und Offset, und das Fall-Pack deklariert dafuer
ein optionales ``datetime``-Feld mit ``[strip, parse_date]``.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

from kintsugi.classify.enums import HarnessOutcome, IncidentKind
from kintsugi.harness.catalog import evaluate
from kintsugi.harness.evidence import VALUE_DRIFT
from kintsugi.harness.mutations import registry
from kintsugi.harness.mutations.document import (
    M08_DATE,
    M08_DATE_FIELD,
    M08_DECIMAL,
    M08_TEXT,
    m08_variant,
)
from kintsugi.heal_protocol import HealerCapabilities
from kintsugi.packs.model import XhrSource
from kintsugi.packs.validate import validate_pack
from tests.mutations.conftest import SEED, SOURCE_KEYS, baseline_for

_DOTTED_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
_SOURCE = "scrapethissite_ajax"


def _case():
    return evaluate(registry.get("M08"), baseline_for(_SOURCE), seed=SEED)


def test_registry_haelt_beide_varianten_fest():
    assert registry.get("M08").variants == (M08_DECIMAL, M08_DATE)
    assert registry.get("M08").variants == ("decimal_separator", "iso_to_dotted")


def test_datumsvariante_ist_auf_mindestens_einer_quelle_anwendbar():
    variants = {key: m08_variant(baseline_for(key).pack) for key in SOURCE_KEYS}
    # Ein Zustand, in dem sie nirgends greift, liesse M08 wieder halb ungeprueft.
    assert M08_DATE in variants.values()
    assert variants == {
        "books": M08_DECIMAL,
        "quotes_js": M08_TEXT,
        "scrapethissite_ajax": M08_DATE,
    }


def test_fallpack_deklariert_ein_optionales_datetime_feld_mit_parse_date():
    base = baseline_for(_SOURCE)
    result = registry.get("M08").fn(base.pack, base.pages[0], SEED)
    pack = result.pack
    schema = pack.schema_.fields[M08_DATE_FIELD]
    assert schema.type == "datetime"
    assert schema.required is False
    source = pack.extract.sources[0]
    assert isinstance(source, XhrSource)
    assert source.transforms[M08_DATE_FIELD] == ["strip", "parse_date"]
    assert source.date_order == "dmy"
    assert validate_pack(pack) == []  # das Fall-Pack besteht die statischen Pruefungen
    assert M08_DATE_FIELD not in base.pack.schema_.fields  # das ausgelieferte bleibt, wie es ist
    assert result.detail["variant"] == M08_DATE
    assert result.target.field == M08_DATE_FIELD


def test_vorbedingung_rendert_iso_und_parst_tz_aware_utc():
    case = _case()
    assert case.reference_clean is True  # die Vorbedingung allein wirft kein Signal
    for outcome in case.reference.observation.outcomes:
        for row in json.loads(outcome.page.text):
            datetime.fromisoformat(row[M08_DATE_FIELD])  # ISO-8601 mit Offset
        for values in outcome.entities:
            moment = values[M08_DATE_FIELD]
            assert isinstance(moment, datetime)
            assert moment.tzinfo is UTC


def test_mutation_rendert_gepunktet_und_der_wert_driftet_vom_soll():
    case = _case()
    reference = case.reference.observation.outcomes
    mutated = case.assessment.observation.outcomes
    rows = 0
    for before, after in zip(reference, mutated, strict=True):
        for row in json.loads(after.page.text):
            assert _DOTTED_RE.match(row[M08_DATE_FIELD])  # TT.MM.JJJJ
        for old, new in zip(before.entities, after.entities, strict=True):
            rows += 1
            # parse_date liest auch die gepunktete Form — aber Uhrzeit und Offset
            # sind weg, der Post-Transform-Wert weicht vom Soll ab.
            assert isinstance(new[M08_DATE_FIELD], datetime)
            assert new[M08_DATE_FIELD] != old[M08_DATE_FIELD]
            # Alle ausgelieferten Felder bleiben, wie expected.json sie kennt.
            shipped = {k: v for k, v in new.items() if k != M08_DATE_FIELD}
            assert shipped == {k: v for k, v in old.items() if k != M08_DATE_FIELD}
    assert rows == len(case.reference.observation.records) > 0


def test_fall_klassifiziert_escalated_ohne_heiler():
    case = evaluate(
        registry.get("M08"),
        baseline_for(_SOURCE),
        seed=SEED,
        capabilities=HealerCapabilities.NONE,
    )
    assert case.applicable is True
    assert case.outcome is HarnessOutcome.escalated
    assert case.incident_kinds == (IncidentKind.range_violation,)
    assert [(s.id, s.field) for s in case.signals] == [(VALUE_DRIFT, M08_DATE_FIELD)]
    assert case.affected_fields == (M08_DATE_FIELD,)
    assert case.severity == "warn"
    assert registry.get("M08").expect_without_healer is HarnessOutcome.escalated
