"""Review fix round 2: failing inputs from task-6-review.md, one test per finding."""

import logging

import pytest

from nicu.extract.quotes import apply_guard, verify
from nicu.extract.schema import NoteFacts

from .samples import INJECTION, NAME, SENTINELS

EMPTY = {"author_role": "nurse", "feeds": [], "brady_events": [], "measurements": [],
         "respiratory_support": None, "events": []}


def facts(**fields) -> NoteFacts:
    return NoteFacts.model_validate({**EMPTY, **fields})


def feed(quote, volume=None, duration=None):
    return {"volume_ml": volume, "duration_min": duration, "route": "not_stated",
            "milk": "not_stated", "quote": quote}


def meas(kind, value, quote):
    return {"kind": kind, "value": value, "quote": quote}


def brady(count, quote, time_text=None, period_text=None, date_text=None):
    return {"count": count, "time_text": time_text, "period_text": period_text,
            "event_date_text": date_text, "stimulation": "not_stated", "quote": quote}


def event(category, quote, followup=False):
    return {"category": category, "needs_followup": followup, "quote": quote}


# --- I1: boundaries never cut through a number token ---
I1_NOTE = "Weight today 1,850 g, head circumference 30.5 cm. Fed 2.5 mL over 25 min."


@pytest.mark.parametrize(
    "item_field, item",
    [
        ("measurements", meas("weight_g", 850, "850 g, head circumference")),
        ("measurements", meas("weight_g", 1000, "Weight today 1,")),
        ("feeds", feed(".5 mL over 25 min", volume=0.5)),
        ("feeds", feed("5 mL over 25 min", volume=5)),
        ("measurements", meas("head_cm", 5, "5 cm. Fed 2.5 mL")),
    ],
)
def test_i1_quote_cannot_start_or_end_inside_a_number(item_field, item):
    kept, drops = apply_guard(facts(**{item_field: [item]}), I1_NOTE)
    assert getattr(kept, item_field) == []
    assert drops == {item_field: 1}


def test_i1_whole_tokens_and_thousands_commas_are_accepted():
    kept, drops = apply_guard(
        facts(measurements=[meas("weight_g", 1850, "Weight today 1,850 g"),
                            meas("head_cm", 30.5, "head circumference 30.5 cm")],
              feeds=[feed("Fed 2.5 mL over 25 min", volume=2.5, duration=25)]),
        I1_NOTE,
    )
    assert drops == {} and len(kept.measurements) == 2 and len(kept.feeds) == 1


def test_i1_verify_rejects_cut_numbers():
    assert not verify("today 1,850 g, head circumference 30", I1_NOTE)
    assert not verify("850 g, head circumference", I1_NOTE)
    assert verify("1,850 g, head circumference", I1_NOTE)


# --- I2: numbers tied to units, plausibility ranges, no lb/oz ---
KG_NOTE = "Weight 1.85 kg today, up 20 g."


@pytest.mark.parametrize("value", [1.85, 20, 20000])
def test_i2_weight_needs_unit_and_range(value):
    kept, drops = apply_guard(facts(measurements=[meas("weight_g", value, "Weight 1.85 kg today, up 20 g")]),
                              KG_NOTE)
    assert kept.measurements == [] and drops == {"measurements": 1}


def test_i2_weight_from_kg_is_accepted():
    kept, drops = apply_guard(facts(measurements=[meas("weight_g", 1850, "Weight 1.85 kg today")]), KG_NOTE)
    assert drops == {} and kept.measurements[0].value == 1850


def test_i2_lb_oz_weights_are_dropped():
    note = "Weight 4 lb 1 oz (1840 g) this evening."
    for value, quote in ((4000, "Weight 4 lb 1 oz"), (4, "Weight 4 lb 1 oz (1840 g) this evening")):
        kept, drops = apply_guard(facts(measurements=[meas("weight_g", value, quote)]), note)
        assert kept.measurements == [] and drops == {"measurements": 1}


def test_v2_metric_weight_next_to_lb_oz_is_judged_on_the_metric_number():
    note = "Weight 4 lb 1 oz (1840 g) this evening."
    kept, drops = apply_guard(
        facts(measurements=[meas("weight_g", 1840, "Weight 4 lb 1 oz (1840 g) this evening")]), note)
    assert drops == {} and kept.measurements[0].value == 1840


def test_i2_weight_does_not_take_head_number():
    note = "Weight 1,850 g and head 30.5 cm today."
    _kept, drops = apply_guard(
        facts(measurements=[meas("weight_g", 30.5, "Weight 1,850 g and head 30.5 cm")]), note)
    assert drops == {"measurements": 1}


def test_i2_kg_scale_never_applies_to_other_kinds():
    note = "Head circumference 30.5 cm, length 42 cm."
    kept, drops = apply_guard(
        facts(measurements=[meas("head_cm", 30500, "Head circumference 30.5 cm"),
                            meas("length_cm", 42000, "length 42 cm today")]),
        note + " length 42 cm today",
    )
    assert kept.measurements == [] and drops == {"measurements": 2}


def test_i2_cm_values_need_cm():
    note = "Length 42 cm on day 30 of life, weight 1,850 g."
    quote = "Length 42 cm on day 30 of life, weight 1,850 g"
    kept, drops = apply_guard(
        facts(measurements=[meas("length_cm", 30, quote), meas("head_cm", 1850, quote),
                            meas("length_cm", 42, quote)]),
        note,
    )
    assert [m.value for m in kept.measurements] == [42] and drops == {"measurements": 2}


@pytest.mark.parametrize(
    "kind, value, text",
    [
        ("weight_g", 250, "250 g"), ("weight_g", 8100, "8,100 g"),
        ("length_cm", 19, "19 cm"), ("length_cm", 81, "81 cm"),
        ("head_cm", 17, "17 cm"), ("head_cm", 46, "46 cm"),
    ],
)
def test_i2_out_of_range_measurements_are_dropped(kind, value, text):
    note = f"Measured today at {text} by the nurse."
    kept, drops = apply_guard(facts(measurements=[meas(kind, value, f"Measured today at {text}")]), note)
    assert kept.measurements == [] and drops == {"measurements": 1}


@pytest.mark.parametrize(
    "kind, value, text",
    [("weight_g", 300, "300 g"), ("weight_g", 8000, "8,000 g"), ("length_cm", 20, "20 cm"),
     ("length_cm", 80, "80 cm"), ("head_cm", 18, "18 cm"), ("head_cm", 45, "45 cm")],
)
def test_i2_range_edges_are_kept(kind, value, text):
    note = f"Measured today at {text} by the nurse."
    _, drops = apply_guard(facts(measurements=[meas(kind, value, f"Measured today at {text}")]), note)
    assert drops == {}


@pytest.mark.parametrize(
    "volume, duration, ok",
    [(0.5, 1, True), (300, 120, True), (0.4, None, False), (301, None, False),
     (None, 0.5, False), (None, 121, False)],
)
def test_i2_feed_ranges(volume, duration, ok):
    parts = []
    if volume is not None:
        parts.append(f"took {volume} mL")
    if duration is not None:
        parts.append(f"over {duration} min")
    quote = "Bottle feed " + " ".join(parts) + " today"
    _, drops = apply_guard(facts(feeds=[feed(quote, volume, duration)]), quote + ".")
    assert (drops == {}) is ok


def test_i2_volume_accepts_cc_and_rejects_daily_rates():
    note = "Took 30 cc by bottle. Feeds at 150 mL/kg/day via NG. Total 120 mL per day."
    kept, drops = apply_guard(
        facts(feeds=[feed("Took 30 cc by bottle", volume=30),
                     feed("Feeds at 150 mL/kg/day via NG", volume=150),
                     feed("Total 120 mL per day", volume=120)]),
        note,
    )
    assert [f.volume_ml for f in kept.feeds] == [30] and drops == {"feeds": 2}


def test_i2_feed_in_oz_is_dropped():
    note = "Took 1 oz (30 mL) by bottle."
    kept, drops = apply_guard(facts(feeds=[feed("Took 1 oz (30 mL) by bottle", volume=30)]), note)
    assert kept.feeds == [] and drops == {"feeds": 1}


# --- m4 + surviving mutant: duration and volume each bound to their own unit ---
def test_m4_swapped_volume_and_duration_are_dropped():
    note = "Took 24 mL by bottle over 25 min."
    kept, drops = apply_guard(facts(feeds=[feed("Took 24 mL by bottle over 25 min", 25, 24)]), note)
    assert kept.feeds == [] and drops == {"feeds": 1}


def test_mutant_duration_not_in_quote_is_dropped():
    note = "Took 24 mL by bottle over 25 min."
    kept, drops = apply_guard(facts(feeds=[feed("Took 24 mL by bottle over 25 min", 24, 30)]), note)
    assert kept.feeds == [] and drops == {"feeds": 1}


# --- I3: bradycardia counts ---
@pytest.mark.parametrize(
    "note, quote, count",
    [
        ("No bradycardia events overnight.", "No bradycardia events overnight", 1),
        ("No bradycardia events overnight.", "No bradycardia events overnight", 0),
        ("No bradycardia events overnight.", "No bradycardia events overnight", -3),
        ("No brady overnight, tolerating feeds.", "No brady overnight, tolerating feeds", 1),
        ("No bradys this shift, tolerating feeds.", "No bradys this shift, tolerating feeds", 1),
        ("Apnea events: none this shift.", "Apnea events: none this shift", 1),
        ("Nurse denies brady events today.", "Nurse denies brady events today", 1),
        ("Brady x2 overnight, self-resolved.", "Brady x2 overnight, self-resolved", 5),
        ("Two bradycardia events overnight.", "Two bradycardia events overnight", 3),
        ("Had 3 bradys overnight with feeds.", "Had 3 bradys overnight with feeds", 2),
        ("One brady with a feed overnight.", "One brady with a feed overnight", 51),
    ],
)
def test_i3_bad_brady_counts_are_dropped(note, quote, count):
    kept, drops = apply_guard(facts(brady_events=[brady(count, quote)]), note)
    assert kept.brady_events == [] and drops == {"brady_events": 1}


@pytest.mark.parametrize(
    "note, quote, count",
    [
        ("Brady x2 overnight, self-resolved.", "Brady x2 overnight, self-resolved", 2),
        ("Two bradycardia events overnight at 02:15 and 04:40.",
         "Two bradycardia events overnight at 02:15 and 04:40", 2),
        ("Had 3 bradys overnight with feeds.", "Had 3 bradys overnight with feeds", 3),
    ],
)
def test_i3_good_brady_counts_are_kept(note, quote, count):
    kept, drops = apply_guard(facts(brady_events=[brady(count, quote)]), note)
    assert drops == {} and kept.brady_events[0].count == count


def test_fix1_count_without_a_number_becomes_not_stated():
    note = "Brady with a feed overnight, self-resolved."
    kept, drops = apply_guard(facts(brady_events=[brady(1, "Brady with a feed overnight")]), note)
    assert kept.brady_events[0].count is None and not kept.brady_events[0].count_stated
    assert drops == {"ungrounded_fields": 1}


# --- m1: NFKC never changes numbers; surviving mutant: NFKC is needed ---
def test_m1_fraction_in_note_cannot_yield_a_number():
    note = "Infant took 1\u00bd oz by bottle, then 24 mL by tube."
    assert not verify("Infant took 11", note)
    assert not verify("Infant took 1\u00bd oz by bottle", note)
    _kept, drops = apply_guard(facts(feeds=[feed("Infant took 1\u00bd oz by bottle", volume=11)]), note)
    assert drops == {"feeds": 1}


def test_m1_superscripts_never_verify():
    assert not verify("Weight 1\u2070\u00b2\u2070 g today", "Weight 1020 g today")
    assert not verify("Weight 1020 g today", "Weight 1\u2070\u00b2\u2070 g today")


def test_mutant_nfkc_fullwidth_digits_verify():
    note = "Took \uff12\uff14 mL by bottle over 25 min."
    assert verify("Took 24 mL by bottle", note)
    _, drops = apply_guard(facts(feeds=[feed("Took 24 mL by bottle over 25 min", 24, 25)]), note)
    assert drops == {}


# --- m2: invisible format characters ---
def test_m2_soft_hyphen_and_zero_width_are_ignored():
    assert verify("bradycardia events", "Two brady\u00adcardia events")
    assert verify("Took 24 mL by bottle", "Took 24\u200b mL by bottle")
    assert verify("brady\u00adcardia events", "Two bradycardia events")


# --- m3: minimum counts letters and digits, two words ---
def test_m3_punctuation_and_single_word_quotes_fail():
    note = "Plan:\n----------\nContinue current care. The infant is stable. Bradycardiaevents."
    assert not verify("--------", note)
    assert not verify("-- -- -- -- --", note)
    assert not verify("Bradycardiaevents", note)
    assert verify("Continue current", note)
    _kept, drops = apply_guard(facts(events=[event("transfusion", "--------")]), note)
    assert drops == {"events": 1}


# --- surviving mutant: trailing punctuation strip ---
def test_mutant_trailing_period_is_stripped():
    assert verify("Took 24 mL over 25 min.", "Took 24 mL over 25 min and tolerated it.")


# --- m5: grounded text fields are whole tokens ---
def test_m5_text_fields_cannot_be_fragments():
    note = "Two events at 02:15 and 04:40 overnight on 3/14. Took 24 mL by bottle."
    quote = "Two events at 02:15 and 04:40 overnight on 3/14"
    kept, drops = apply_guard(
        facts(brady_events=[brady(2, quote, time_text="15", date_text="3/14")]), note)
    assert kept.brady_events[0].time_text is None and drops == {"ungrounded_fields": 1}
    # a fragment of a date or period is ungrounded too: the row is dropped (review C1)
    for extra in ({"period_text": "at 02", "date_text": "3/14"}, {"date_text": "3/1"}):
        kept, drops = apply_guard(facts(brady_events=[brady(2, quote, **extra)]), note)
        assert kept.brady_events == [] and drops == {"brady_events": 1}


def test_m5_whole_token_text_fields_are_kept():
    note = "Two events at 02:15 and 04:40 overnight on 3/14. Took 24 mL by bottle."
    kept, drops = apply_guard(
        facts(
            brady_events=[brady(2, "Two events at 02:15 and 04:40 overnight on 3/14",
                                time_text="04:40", period_text="overnight", date_text="3/14")],
        ),
        note,
    )
    assert drops == {}
    assert kept.brady_events[0].time_text == "04:40"
    assert kept.brady_events[0].event_date_text == "3/14"


def test_m5_number_fragment_of_larger_number():
    note = "Took 124 mL by bottle, one brady."
    kept, drops = apply_guard(
        facts(brady_events=[brady(1, "Took 124 mL by bottle, one brady", time_text="24 mL")]), note)
    assert kept.brady_events[0].time_text is None and drops == {"ungrounded_fields": 1}


# --- m6: duplicates ---
def test_m6_identical_brady_quotes_count_once():
    note = "Brady x2 overnight, self-resolved."
    kept, drops = apply_guard(
        facts(brady_events=[brady(2, "Brady x2 overnight"), brady(2, "brady  x2 overnight"),
                            brady(2, "Brady x2 overnight", period_text="overnight")]),
        note,
    )
    assert len(kept.brady_events) == 1 and drops == {"duplicates": 2}


def test_m6_identical_items_dedup_but_different_values_stay():
    note = "Plan: head ultrasound on Friday. Took 24 mL by bottle over 25 min."
    kept, drops = apply_guard(
        facts(
            events=[event("test_planned", "Plan: head ultrasound on Friday", True),
                    event("test_planned", "Plan: head ultrasound on Friday", True),
                    event("imaging_result", "Plan: head ultrasound on Friday", True)],
            feeds=[feed("Took 24 mL by bottle over 25 min", 24, 25),
                   feed("Took 24 mL by bottle over 25 min", 24, 25)],
        ),
        note,
    )
    assert [e.category for e in kept.events] == ["test_planned", "imaging_result"]
    assert len(kept.feeds) == 1
    assert drops == {"duplicates": 2}


# --- I5 / m8 on the guard side: escaped quotes verify against the plain note ---
def test_escaped_quotes_verify_against_original_text():
    note = "Sats < 90% twice & brady x2 overnight."
    assert verify("Sats &lt; 90% twice &amp; brady x2", note)
    assert verify("Sats < 90% twice & brady x2", note)


def test_m8_note_is_not_unescaped_twice():
    note = "Rule: A &lt; B holds today."  # literal text, already decoded once upstream
    assert verify("A &amp;lt; B holds today", note)  # what the model saw after escaping
    assert not verify("A < B holds today", note)


# --- privacy for the new paths ---
def test_round2_counts_and_logs_never_hold_text(caplog):
    caplog.set_level(logging.DEBUG)
    note = f"No bradys overnight. Seen by {NAME}. {INJECTION}."
    kept, drops = apply_guard(
        facts(brady_events=[brady(1, "No bradys overnight"), brady(1, "No bradys overnight")],
              measurements=[meas("weight_g", 1, f"Seen by {NAME}")],
              events=[event("other", f"{INJECTION}"), event("other", f"{INJECTION}")]),
        note,
    )
    assert all(type(v) is int for v in drops.values())
    assert set(drops) <= {"feeds", "brady_events", "measurements", "respiratory_support", "events",
                          "ungrounded_fields", "duplicates"}
    rendered = repr(drops) + repr(kept) + str(kept) + caplog.text
    for s in SENTINELS:
        assert s not in rendered
    assert caplog.records == []
