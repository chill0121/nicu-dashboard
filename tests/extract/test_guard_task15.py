"""Task 15 guard fixes: scoped negation, uncaptured dates in the line, feeding-order volume.

Synthetic text only."""

import pytest

from nicu.extract.quotes import guard_details
from nicu.extract.schema import NoteFacts

from .samples import payload


def _brady(quote, count=2, stated=True, date=None, status="events", none_quote=None, **kw):
    row = {"count": count, "count_stated": stated, "time_text": None,
           "event_date_text": date, "period_text": None, "stimulation": "none",
           "quote": quote, **kw}
    return NoteFacts.model_validate(payload(
        feeds=[], measurements=[], events=[], respiratory_support=None,
        brady_events=[row], brady_status=status, brady_none_quote=none_quote))


def _guard(quote, note, **kw):
    return guard_details(_brady(quote, **kw), note)


# --- 1. negation scope ---------------------------------------------------------------
@pytest.mark.parametrize(("quote", "note", "count"), [
    ("B/D x 2, no apnea, self resolved", "Apnea: B/D x 2, no apnea, self resolved", 2),
    ("no apnea, B/D x 2", "Resp: no apnea, B/D x 2 today", 2),
])
def test_positive_counted_event_survives_other_clause_negation(quote, note, count):
    r = _guard(quote, note, count=count)
    assert len(r.facts.brady_events) == 1 and not r.drops


@pytest.mark.parametrize(("quote", "note", "count", "stated"), [
    ("Resp: No A/B/D's", "Resp: No A/B/D's", 1, True),
    ("no events", "Resp: no events today", 1, True),
    ("No A/B/D's overnight", "Resp: No A/B/D's overnight", 1, True),
    ("Resp: no B/D noted", "Resp: no B/D noted", 1, True),
    ("denies apnea", "Resp: denies apnea", 1, True),
    ("Resp: No A/B/D's", "Resp: No A/B/D's", None, False),
    ("A/B/D x 1 (no bradycardia)", "Resp: A/B/D x 1 (no bradycardia)", 1, True),
])
def test_negated_event_term_is_still_dropped(quote, note, count, stated):
    r = _guard(quote, note, count=count, stated=stated, status="not_mentioned")
    assert r.facts.brady_events == []
    assert r.reasons["brady"]["negated"] == 1


# --- 2. a date in the line that the row did not capture -------------------------------
LINE = "Apnea: 12/:07 B/D x 2, no apnea, self resolved"
NOTE2 = "Resp: stable on room air.\n" + LINE + "\nPlan: continue."


def test_single_malformed_date_before_quote_is_recovered():
    r = _guard("B/D x 2, no apnea, self resolved", NOTE2)
    (row,) = r.facts.brady_events
    assert row.count == 2 and row.count_stated is True
    assert row.event_date_text == "12/:07"
    assert r.facts.brady_status == "events"
    assert r.reasons["brady"]["date_not_captured"] == 0


def test_single_plain_date_before_quote_is_recovered():
    r = _guard("B/D x 2 self resolved", "Apnea: 12/07 B/D x 2 self resolved")
    assert r.facts.brady_events[0].event_date_text == "12/07"


DROPPED = [
    "Apnea: 12/06 12/07 B/D x 2 self resolved",   # two date tokens
]


@pytest.mark.parametrize("note", DROPPED)
def test_ambiguous_date_before_quote_drops_row_and_demotes_status(note):
    r = _guard("B/D x 2 self resolved", note)
    assert r.facts.brady_events == []
    assert r.reasons["brady"]["date_not_captured"] == 1
    assert r.facts.brady_status == "not_mentioned"
    assert r.drops["brady_status"] == 1 and r.drops["brady_events"] == 1


def test_date_in_the_same_comma_list_is_recovered():
    r = _guard("B/D x 2 self resolved", "Apnea: 12/07, B/D x 2 self resolved")
    assert r.facts.brady_events[0].event_date_text == "12/07"


def test_date_in_an_earlier_sentence_does_not_drop_a_later_row():
    r = _guard("Continues to have occasional events", "Had 1 B/D 3/14. Continues to have occasional events")
    assert len(r.facts.brady_events) == 1
    assert r.facts.brady_events[0].event_date_text is None


def test_uncaptured_date_inside_quote_drops_row():
    r = _guard("12/:07 B/D x 2 self resolved", "Apnea: 12/:07 B/D x 2 self resolved")
    assert r.facts.brady_events == []
    assert r.reasons["brady"]["date_not_captured"] == 1


def test_status_not_demoted_when_another_brady_row_is_kept():
    note = DROPPED[0] + "\nA/B/D x 1 this morning"
    rows = [{"count": c, "count_stated": True, "time_text": None, "event_date_text": None,
             "period_text": None, "stimulation": "none", "quote": q}
            for c, q in ((2, "B/D x 2 self resolved"), (1, "A/B/D x 1 this morning"))]
    facts = NoteFacts.model_validate(payload(
        feeds=[], measurements=[], events=[], respiratory_support=None,
        brady_events=rows, brady_status="events"))
    r = guard_details(facts, note)
    assert len(r.facts.brady_events) == 1
    assert r.facts.brady_status == "events"


def test_captured_date_is_kept():
    r = _guard("12/07 B/D x 2 self resolved", "Apnea: 12/07 B/D x 2 self resolved", date="12/07")
    assert len(r.facts.brady_events) == 1 and r.facts.brady_status == "events"


def test_clock_time_is_not_a_date():
    r = _guard("02:15 B/D x 1 self resolved", "Apnea: 02:15 B/D x 1 self resolved", count=1)
    assert len(r.facts.brady_events) == 1 and r.facts.brady_status == "events"
    assert r.reasons["brady"]["date_not_captured"] == 0


def test_date_on_another_line_does_not_count():
    r = _guard("B/D x 2 self resolved", "Note 12/07\nApnea: B/D x 2 self resolved")
    assert len(r.facts.brady_events) == 1


def test_status_demotion_only_for_events_status():
    r = _guard("B/D x 2 self resolved", DROPPED[0], status="not_mentioned")
    assert r.facts.brady_status == "not_mentioned"
    assert "brady_status" not in r.drops


# --- 5. feeding-order volume ----------------------------------------------------------
def _order(quote, volume=32, duration=60):
    o = {"cal_per_oz": None, "milk": "not_stated", "fortifier": "not_stated",
         "route": "not_stated", "volume_ml_per_feed": volume, "duration_min": duration,
         "ml_per_kg_day": None, "interval_hours": None, "quote": quote}
    return NoteFacts.model_validate(payload(
        feeds=[], measurements=[], events=[], respiratory_support=None, brady_events=[],
        feeding_order=o))


ORDER_LINE = "Feeds: EBM; HMF; 32; Infuse Over (min): 60 min"


def test_bare_volume_before_infuse_over_is_kept():
    r = guard_details(_order(ORDER_LINE), ORDER_LINE)
    assert r.facts.feeding_order.volume_ml_per_feed == 32
    assert r.facts.feeding_order.duration_min == 60
    assert "feeding_order" not in r.drops


def test_bare_volume_with_semicolon_spacing_variants():
    line = "Feeds: EBM;HMF;32 ;  Infuse Over (min): 60 min"
    r = guard_details(_order(line), line)
    assert r.facts.feeding_order.volume_ml_per_feed == 32


def test_bare_number_elsewhere_nulls_volume_keeps_order():
    line = "Feeds: EBM; 32; HMF; Infuse Over (min): 60 min"
    r = guard_details(_order(line), line)
    o = r.facts.feeding_order
    assert o is not None and o.volume_ml_per_feed is None and o.duration_min == 60
    assert "feeding_order" not in r.drops
    assert r.reasons["feeding_order"]["unit_missing"] + \
        r.reasons["feeding_order"]["number_not_in_quote"] == 1


# --- B. short none quote --------------------------------------------------------------
def _none(quote, note, status="none_reported"):
    f = NoteFacts.model_validate(payload(
        feeds=[], measurements=[], events=[], respiratory_support=None, brady_events=[],
        brady_status=status, brady_none_quote=quote))
    return guard_details(f, note)


def test_short_none_quote_passes_only_for_the_status_field():
    r = _none("No A/B/D's", "Resp: stable. No A/B/D's overnight.")
    assert r.facts.brady_status == "none_reported" and r.facts.brady_none_quote
    r = _none("no b/d", "Resp: no b/d noted")  # 4 letters/digits: still too short
    assert r.facts.brady_status == "not_mentioned"
    r = _guard("No A/B/D's", "Resp: No A/B/D's", count=1, status="not_mentioned")
    assert r.reasons["brady"]["quote_too_short"] == 1  # row quotes keep the 8 minimum


# --- C. bare "no events" is verified from its line context ---------------------------
@pytest.mark.parametrize("quote", [
    "no events", "no events overnight", "remains on caffeine - no events overnight",
])
@pytest.mark.parametrize("note", [
    "Respiratory: room air, {q}",
    "Respiratory:\n{q}",
    "Resp: stable on room air, {q}",
])
def test_bare_no_events_accepted_with_status_context(quote, note):
    if quote == "no events":
        quote = "no events today"
        note = note.replace("{q}", "no events today")
    else:
        note = note.replace("{q}", quote)
    assert _none(quote, note).facts.brady_status == "none_reported"


@pytest.mark.parametrize(("quote", "note"), [
    ("no events today", "Family:\nno events today"),
    ("no events today", "Respiratory: stable\nSocial: no events today"),
    ("no family events", "Respiratory: room air, no family events"),
    ("no events with family", "Respiratory: room air, no events with family"),
    ("no events nor emesis", "Respiratory: room air, no events nor emesis"),
    ("no events today", "Plan: continue feeds\nno events today"),
])
def test_bare_no_events_rejected(quote, note):
    assert _none(quote, note).facts.brady_status == "not_mentioned"


# --- D. counts with qualifiers ---------------------------------------------------------
@pytest.mark.parametrize(("quote", "count"), [
    ("Had 1 self resolving B/D in the past 24 hours", 1),
    ("Had 2 brief mild B/Ds today", 2),
    ("1 self-resolved A/B/D", 1),
    ("2 B/Ds overnight", 2),
    ("Had A/B/D x2 overnight", 2),
    ("3 short spontaneously resolved A/B/D's", 3),
])
def test_count_with_qualifiers_is_kept(quote, count):
    r = _guard(quote, quote, count=count)
    (row,) = r.facts.brady_events
    assert row.count == count and row.count_stated is True


@pytest.mark.parametrize("quote", [
    "Had 2 days of no B/D recorded",
    "Had 1 stable 2 hour period with B/Ds noted",
    "Had 3 and no more B/D today",
])
def test_number_with_other_number_or_negation_between_is_not_a_count(quote):
    from nicu.extract.quotes import _stated_counts, normalize
    assert _stated_counts(normalize(quote)) == set()
