"""Guard drop reasons (task 13): fixed vocabulary, counts only, never change acceptance.

guard_golden.json holds apply_guard inputs and outputs recorded from the test suite
before reason counting was added (synthetic data only). The outputs must stay identical.
"""

import json
import logging
from pathlib import Path

import pytest

from nicu.extract.quotes import (
    DUPLICATES,
    FAMILIES,
    NULLING_REASONS,
    REASONS,
    STATUS,
    UNGROUNDED,
    UNGROUNDED_FIELDS,
    apply_guard,
    guard_details,
)
from nicu.extract.schema import NoteFacts

from .samples import INJECTION, NAME, NOTE, SENTINELS, payload

GOLDEN = json.loads((Path(__file__).parent / "guard_golden.json").read_text())["cases"]
FIELD_OF = {"measurements": "measurements", "feeds": "feeds", "brady": "brady_events",
            "events": "events", "resp": "respiratory_support", "idfs": "idfs",
            "feeding_order": "feeding_order", "intakes": "intakes"}


def _facts(**overrides) -> NoteFacts:
    return NoteFacts.model_validate(payload(**overrides))


def _only(field, item, note=NOTE):
    empty = {"feeds": [], "brady_events": [], "measurements": [], "events": [],
             "respiratory_support": None}
    empty[field] = item if field == "respiratory_support" else [item]
    return guard_details(_facts(**empty), note)


def _nonzero(reasons: dict) -> dict:
    return {(fam, r): n for fam, d in reasons.items() for r, n in d.items() if n}


# --- the existing corpus is unchanged -----------------------------------------------
def test_golden_corpus_is_large_enough():
    assert len(GOLDEN) >= 100
    assert sum(bool(c["drops"]) for c in GOLDEN) >= 50


@pytest.mark.parametrize("case", GOLDEN, ids=[str(i) for i in range(len(GOLDEN))])
def test_guard_outputs_identical_to_before(case):
    facts = NoteFacts.model_validate(case["facts"])
    kept, drops = apply_guard(facts, case["note"])
    assert kept == NoteFacts.model_validate(case["out"])  # recorded before facts-v4: new fields default
    assert drops == case["drops"]
    detail = guard_details(facts, case["note"])
    assert detail.facts == kept and detail.drops == drops


@pytest.mark.parametrize("case", GOLDEN, ids=[str(i) for i in range(len(GOLDEN))])
def test_reasons_add_up_to_the_drop_counts(case):
    d = guard_details(NoteFacts.model_validate(case["facts"]), case["note"])
    for fam, field in FIELD_OF.items():
        item_reasons = sum(n for r, n in d.reasons[fam].items()
                           if r not in (*NULLING_REASONS, "status_unverified"))
        assert item_reasons == d.drops.get(field, 0), fam
    assert d.reasons["brady"]["status_unverified"] == d.drops.get(STATUS, 0)
    ungrounded = sum(d.reasons[fam][r] for fam in FAMILIES for r in NULLING_REASONS)
    assert ungrounded == d.drops.get(UNGROUNDED, 0) == sum(d.ungrounded_by_field.values())


# --- fixed shape ----------------------------------------------------------------------
def test_reason_vocabulary_is_fixed():
    assert FAMILIES == ("measurements", "feeds", "brady", "events", "resp", "idfs",
                        "feeding_order", "intakes", "oral_total", "crib", "caffeine")
    assert REASONS == (
        "quote_not_in_note", "quote_too_short", "number_not_in_quote", "unit_missing",
        "unit_mismatch", "out_of_range", "lb_oz_unsupported", "negated", "count_mismatch",
        "period_out_of_scope", "ungrounded_text", "weight_change", "label_missing",
        "pair_mismatch", "status_unverified", "period_not_time_span", "ungrounded_qualifier",
        "date_not_captured", "row_span",
    )
    assert NULLING_REASONS == ("ungrounded_text", "period_not_time_span")
    assert UNGROUNDED_FIELDS == ("time_text", "event_date_text", "period_text", "route", "count",
                                 "due_text", "date_text")
    d = guard_details(_facts(), NOTE)
    assert list(d.reasons) == list(FAMILIES)
    for fam in FAMILIES:
        assert list(d.reasons[fam]) == list(REASONS)
    assert list(d.ungrounded_by_field) == list(UNGROUNDED_FIELDS)
    assert _nonzero(d.reasons) == {} and d.drops == {}


def test_guard_json_payload_is_counts_only():
    d = guard_details(_facts(), NOTE)
    payload_ = d.reason_payload()
    assert set(payload_) == {"reasons", "ungrounded_by_field"}
    for fam in payload_["reasons"].values():
        assert all(type(n) is int for n in fam.values())


# --- one reason per dropped item ------------------------------------------------------
FEED = payload()["feeds"][0]
BRADY = payload()["brady_events"][0]


@pytest.mark.parametrize(("field", "item", "note", "expected"), [
    # quotes
    ("events", {"category": "other", "needs_followup": False, "quote": "short"}, NOTE,
     ("events", "quote_too_short")),
    ("events", {"category": "other", "needs_followup": False, "quote": "MRI planned next week"},
     NOTE, ("events", "quote_not_in_note")),
    ("events", {"category": "other", "needs_followup": False, "quote": "Took 1½ ounces well"},
     "Took 1½ ounces well.", ("events", "quote_not_in_note")),  # poisoned characters
    ("respiratory_support", {"mode": "cpap", "quote": "on CPAP of 6 overnight"}, NOTE,
     ("resp", "quote_not_in_note")),
    ("respiratory_support", {"mode": "cpap", "quote": "CPAP"}, NOTE, ("resp", "quote_too_short")),
    # feeds
    ("feeds", {**FEED, "quote": "28 mL of fortified maternal milk by bottle"}, NOTE,
     ("feeds", "quote_not_in_note")),
    ("feeds", {**FEED, "volume_ml": 30}, NOTE, ("feeds", "number_not_in_quote")),
    ("feeds", {**FEED, "duration_min": 20}, NOTE, ("feeds", "number_not_in_quote")),
    ("feeds", {**FEED, "volume_ml": 400}, NOTE, ("feeds", "out_of_range")),
    ("feeds", {**FEED, "volume_ml": 24, "duration_min": None,
               "quote": "Feeds advanced to 24 every 3 hours"},
     "Feeds advanced to 24 every 3 hours.", ("feeds", "unit_missing")),
    ("feeds", {**FEED, "volume_ml": 150, "duration_min": None,
               "quote": "Total fluids 150 mL/kg/day by tube"},
     "Total fluids 150 mL/kg/day by tube.", ("feeds", "unit_mismatch")),
    ("feeds", {**FEED, "volume_ml": 25, "duration_min": None, "route": "not_stated",
               "quote": "Took 24 mL over 25 min"},
     "Took 24 mL over 25 min.", ("feeds", "unit_mismatch")),
    ("feeds", {**FEED, "volume_ml": 30, "duration_min": None,
               "quote": "Took 1 oz (30 mL) by bottle"},
     "Took 1 oz (30 mL) by bottle.", ("feeds", "lb_oz_unsupported")),
    # measurements
    ("measurements", {"kind": "weight_g", "value": 1850, "quote": "Weight today 1,850"}, NOTE,
     ("measurements", "unit_missing")),
    ("measurements", {"kind": "weight_g", "value": 1900, "quote": "Weight today 1,850 g"}, NOTE,
     ("measurements", "number_not_in_quote")),
    ("measurements", {"kind": "weight_g", "value": 100, "quote": "Weight today 100 g"},
     "Weight today 100 g.", ("measurements", "out_of_range")),
    ("measurements", {"kind": "weight_g", "value": 4, "quote": "Weight 4 lb 1 oz today"},
     "Weight 4 lb 1 oz today.", ("measurements", "lb_oz_unsupported")),
    ("measurements", {"kind": "head_cm", "value": 30.5, "quote": "head circumference 30.5 mm"},
     "head circumference 30.5 mm.", ("measurements", "unit_mismatch")),
    ("measurements", {"kind": "weight_g", "value": 1850, "quote": "Weight 1.85 kg (1850 g/kg) x"},
     "Weight 1.85 kg (1850 g/kg) x.", None),  # kg x 1000 is accepted
    ("measurements", {"kind": "weight_g", "value": 1900, "quote": "Weight today 1.85 kg"},
     "Weight today 1.85 kg.", ("measurements", "number_not_in_quote")),
    ("measurements", {"kind": "weight_g", "value": 20, "quote": "Gained 20 g/day this week"},
     "Gained 20 g/day this week.", ("measurements", "out_of_range")),
    ("measurements", {"kind": "weight_g", "value": 1850, "quote": "Weight gain 1850 g/day wow"},
     "Weight gain 1850 g/day wow.", ("measurements", "unit_mismatch")),
    # brady
    ("brady_events", {**BRADY, "count": 0}, NOTE, ("brady", "out_of_range")),
    ("brady_events", {**BRADY, "count": 3}, NOTE, ("brady", "count_mismatch")),
    ("brady_events", {**BRADY, "count": 1, "time_text": None, "period_text": None,
                      "quote": "No bradycardia events overnight at all"},
     "No bradycardia events overnight at all.", ("brady", "negated")),
])
def test_each_drop_has_one_reason(field, item, note, expected):
    d = _only(field, item, note)
    got = _nonzero(d.reasons)
    if expected is None:
        assert got == {} and d.drops == {}
    else:
        assert got == {expected: 1}
        assert d.drops == {FIELD_OF[expected[0]]: 1}


def test_ungrounded_brady_time_text_is_nulled_and_split_by_field():
    d = _only("brady_events", {**BRADY, "time_text": "03:00"})
    assert _nonzero(d.reasons) == {("brady", "ungrounded_text"): 1}
    assert d.ungrounded_by_field == {"time_text": 1, "event_date_text": 0, "period_text": 0,
                                     "route": 0, "count": 0, "due_text": 0, "date_text": 0}
    assert d.drops == {UNGROUNDED: 1}


@pytest.mark.parametrize("item", [{**BRADY, "period_text": "last night"},
                                  {**BRADY, "event_date_text": "3/14"}])
def test_ungrounded_brady_qualifier_drops_the_row(item):
    d = _only("brady_events", item)
    assert _nonzero(d.reasons) == {("brady", "ungrounded_qualifier"): 1}
    assert d.drops == {"brady_events": 1}


def test_unnamed_route_counts_under_feeds():
    d = _only("feeds", {**FEED, "route": "breast"})
    assert _nonzero(d.reasons) == {("feeds", "ungrounded_text"): 1}
    assert d.ungrounded_by_field["route"] == 1
    assert d.facts.feeds[0].route == "not_stated"


def test_duplicates_are_not_reasons():
    facts = _facts(events=[payload()["events"][0]] * 2)
    d = guard_details(facts, NOTE)
    assert d.drops == {DUPLICATES: 1} and _nonzero(d.reasons) == {}


def test_reasons_never_hold_text_and_nothing_is_logged(caplog):
    evil = f"{NAME} {INJECTION}"
    facts = _facts(
        feeds=[{**FEED, "volume_ml": 31, "quote": f"{evil} 31 mL"}],
        brady_events=[{**BRADY, "time_text": evil, "period_text": evil, "event_date_text": evil}],
        idfs=[{"readiness": 2, "quality": None, "quote": evil}],
        brady_status="none_reported", brady_none_quote=evil,
        events=[{"category": "other", "needs_followup": False, "quote": evil}],
    )
    with caplog.at_level(logging.DEBUG):
        d = guard_details(facts, NOTE)
    rendered = json.dumps(d.reason_payload()) + repr(d) + str(d) + caplog.text
    for s in SENTINELS:
        assert s not in rendered
