"""Extraction v2 guard rules (task 14a). Synthetic text only ("Twin A"/"Twin B")."""

import pytest

from nicu.extract.quotes import apply_guard, guard_details
from nicu.extract.schema import NoteFacts

EMPTY = {"author_role": "nurse", "feeds": [], "brady_events": [], "measurements": [],
         "respiratory_support": None, "events": []}


def facts(**fields) -> NoteFacts:
    return NoteFacts.model_validate({**EMPTY, **fields})


def nonzero(d) -> dict:
    return {(fam, r): n for fam, c in d.reasons.items() for r, n in c.items() if n}


def meas(value, quote, kind="weight_g"):
    return {"kind": kind, "value": value, "quote": quote}


# --- 2. weights with a parenthetical lb/oz conversion -------------------------------
@pytest.mark.parametrize(("value", "quote"), [
    (2520, "Current weight: 2.52 kg (5 lb 8.9 oz)"),
    (2520, "Twin A weighed 2520 g (5 lb 8.9 oz) today"),
    (2630, "based on today's weight 2.63 kg"),
    (1840, "Weight 1,840 g (4 lb 0.9 oz) tonight"),
])
def test_metric_weight_with_imperial_conversion_is_kept(value, quote):
    kept, drops = apply_guard(facts(measurements=[meas(value, quote)]), f"Note. {quote}. End.")
    assert drops == {} and kept.measurements[0].value == value


@pytest.mark.parametrize(("value", "quote", "reason"), [
    (5, "Current weight: 2.52 kg (5 lb 8.9 oz)", "out_of_range"),
    (2500, "Current weight: 2.52 kg (5 lb 8.9 oz)", "number_not_in_quote"),
    (5000, "Twin B weighs 5 lb 8.9 oz today", "lb_oz_unsupported"),
    (2520, "Twin B weighs 5 lb 8.9 oz today", "lb_oz_unsupported"),
])
def test_lb_oz_only_or_wrong_metric_number_stays_rejected(value, quote, reason):
    d = guard_details(facts(measurements=[meas(value, quote)]), f"Note. {quote}. End.")
    assert d.facts.measurements == []
    assert nonzero(d) == {("measurements", reason): 1}


@pytest.mark.parametrize("quote", [
    "Weight change: 0.4 kg since last week",
    "Gained 400 gm since yesterday",
    "weight loss of 0.35 kg overall",
    "she has lost about 350 g",
    "Weight change (7 day): +0.42 kg",
])
def test_weight_changes_are_never_weights(quote):
    value = 400 if "400" in quote or "0.4 " in quote else 350 if "35" in quote else 420
    d = guard_details(facts(measurements=[meas(value, quote)]), f"Note. {quote}. End.")
    assert d.facts.measurements == []
    assert nonzero(d) == {("measurements", "weight_change"): 1}


def test_current_weight_next_to_a_change_in_the_same_quote_is_kept():
    quote = "Current weight: 2.72 kg (5 lb 15.9 oz) Weight change: 0.06 kg"
    kept, drops = apply_guard(facts(measurements=[meas(2720, quote)]), quote)
    assert drops == {} and kept.measurements[0].value == 2720


def test_change_word_far_before_the_number_does_not_count():
    quote = "Weight change noted by team, current weight today is 2.72 kg"
    _kept, drops = apply_guard(facts(measurements=[meas(2720, quote)]), quote)
    assert drops == {}


# --- 3. IDFS ------------------------------------------------------------------------
RN_NOTE = ("Twin B end of shift note.\nPrimary Concern: growth\nStable on room air\n"
           "Pump feeding over 90 minutes\nMost Recent Readiness and Quality Score:\n"
           "IDFS Readiness: 2\nIDFS Quality: 3\n")


def idfs(readiness, quality, quote="IDFS Readiness: 2 IDFS Quality: 3"):
    return {"readiness": readiness, "quality": quality, "quote": quote}


def test_idfs_quote_may_span_lines_and_is_kept():
    kept, drops = apply_guard(facts(idfs=[idfs(2, 3)]), RN_NOTE)
    assert drops == {} and (kept.idfs[0].readiness, kept.idfs[0].quality) == (2, 3)


def test_idfs_quality_goes_up_to_five():
    note = "IDFS Readiness: 4 IDFS Quality: 5"
    kept, drops = apply_guard(facts(idfs=[idfs(4, 5, note)]), note)
    assert drops == {} and kept.idfs[0].quality == 5


def test_idfs_with_one_score_is_kept():
    kept, drops = apply_guard(facts(idfs=[idfs(2, None, "IDFS Readiness: 2")]), RN_NOTE)
    assert drops == {} and kept.idfs[0].quality is None


@pytest.mark.parametrize(("item", "reason"), [
    (idfs(3, 2), "number_not_in_quote"),  # swapped scores
    (idfs(2, 4), "number_not_in_quote"),
    (idfs(6, 3, "IDFS Readiness: 6 IDFS Quality: 3"), "out_of_range"),
    (idfs(2, 6, "IDFS Readiness: 2 IDFS Quality: 6"), "out_of_range"),
    (idfs(0, 3, "IDFS Readiness: 0 IDFS Quality: 3"), "out_of_range"),
    (idfs(None, None), "number_not_in_quote"),
    (idfs(2, None, "Pump feeding over 90 minutes, score 2"), "label_missing"),
    (idfs(2, 3, "IDFS Readiness: 2 IDFS Quality: 4"), "quote_not_in_note"),
])
def test_idfs_rejections(item, reason):
    note = (RN_NOTE + "IDFS Readiness: 6 IDFS Quality: 3. IDFS Readiness: 2 IDFS Quality: 6.\n"
            "IDFS Readiness: 0 IDFS Quality: 3.\nPump feeding over 90 minutes, score 2")
    d = guard_details(facts(idfs=[item]), note)
    assert d.facts.idfs == [] and nonzero(d) == {("idfs", reason): 1}
    assert d.drops == {"idfs": 1}


# --- 4. feeding order and feed routes ------------------------------------------------
ORDER_LINE = ("Current Diet: Maternal milk 24 Cals/oz; EBM; NG Tube; HMF; 32; Infuse Over (min): "
              "60 min; Special Instructions: hold for residuals")
PLAN = "Plan: Continue 24 cal feeds with HMF at ~150 mL/kg/day, Q3 hr via pump over 90 minutes"


def order(quote, **values):
    base = {"cal_per_oz": None, "milk": "not_stated", "fortifier": "not_stated",
            "route": "not_stated", "volume_ml_per_feed": None, "duration_min": None,
            "ml_per_kg_day": None, "interval_hours": None, "quote": quote}
    return {**base, **values}


def test_order_line_volume_is_accepted_only_in_the_exact_pattern():
    item = order(ORDER_LINE, cal_per_oz=24, milk="mother", fortifier="hmf", route="tube",
                 volume_ml_per_feed=32, duration_min=60)
    kept, drops = apply_guard(facts(feeding_order=item), ORDER_LINE)
    assert drops == {} and kept.feeding_order.volume_ml_per_feed == 32
    assert kept.feeding_order.route == "tube"


def test_plan_order_with_rates_interval_and_duration():
    item = order(PLAN, cal_per_oz=24, fortifier="hmf", ml_per_kg_day=150, interval_hours=3,
                 duration_min=90)
    kept, drops = apply_guard(facts(feeding_order=item), PLAN)
    assert drops == {} and kept.feeding_order.interval_hours == 3


@pytest.mark.parametrize(("quote", "values", "reason"), [
    ("Plan: feeds 24; 32; every 3 hours", {"volume_ml_per_feed": 32}, "unit_missing"),
    (ORDER_LINE, {"volume_ml_per_feed": 60}, "unit_mismatch"),  # the minutes, not the volume
    ("Plan: feeds 24; 32; every 3 hours", {"cal_per_oz": 24}, "unit_missing"),
    (ORDER_LINE, {"cal_per_oz": 36}, "out_of_range"),
    (PLAN, {"ml_per_kg_day": 300}, "out_of_range"),
    (PLAN, {"ml_per_kg_day": 24}, "unit_mismatch"),
    (PLAN, {"interval_hours": 24}, "out_of_range"),
    (PLAN, {"interval_hours": 4}, "number_not_in_quote"),
    (PLAN, {"duration_min": 250}, "out_of_range"),
    (PLAN, {"duration_min": 60}, "number_not_in_quote"),
])
def test_order_numbers_need_their_unit_or_pattern(quote, values, reason):
    note = f"{quote}. Order: HMF; 32; Infuse Over: 60 min. Plan: feeds 24; 32; every 3 hours."
    d = guard_details(facts(feeding_order=order(quote, **values)), note)
    if "volume_ml_per_feed" in values:  # task 15: only the volume is nulled, the order stays
        assert d.facts.feeding_order is not None
        assert d.facts.feeding_order.volume_ml_per_feed is None and d.drops == {}
    else:
        assert d.facts.feeding_order is None and d.drops == {"feeding_order": 1}
    assert nonzero(d) == {("feeding_order", reason): 1}


def test_orders_are_never_feeds_and_feeds_unchanged():
    kept, _ = apply_guard(facts(feeding_order=order(PLAN, cal_per_oz=24)), PLAN)
    assert kept.feeds == [] and kept.feeding_order is not None


@pytest.mark.parametrize(("route", "quote", "kept_route"), [
    ("tube", "Pump feeding over 90 minutes", "not_stated"),
    ("tube", "Gavage/NG feeds over 60 minutes", "tube"),
    ("tube", "OG feeds over 60 minutes", "tube"),
    ("tube", "feeds via tube over 60 minutes", "tube"),
    ("bottle", "Took 20 mL by bottle over 15 min", "bottle"),
    ("bottle", "Took 20 mL over 15 min", "not_stated"),
    ("breast", "Breastfed for 15 min with support", "breast"),
    ("mixed", "Breastfed for 15 min then NG top-up", "mixed"),
    ("mixed", "Breastfed for 15 min then rested", "not_stated"),
    ("bottle", "Took 20 mL by NG over 15 min", "not_stated"),  # named route differs
])
def test_feed_route_must_be_named_in_the_quote(route, quote, kept_route):
    item = {"volume_ml": None, "duration_min": None, "route": route, "milk": "not_stated",
            "quote": quote}
    d = guard_details(facts(feeds=[item]), quote)
    assert d.facts.feeds[0].route == kept_route
    changed = kept_route != route
    assert d.ungrounded_by_field["route"] == changed
    assert d.drops == ({"ungrounded_fields": 1} if changed else {})


def test_order_route_also_needs_a_route_word():
    quote = "Plan: Continue 24 cal feeds with HMF over 90 minutes"
    d = guard_details(facts(feeding_order=order(quote, cal_per_oz=24, route="tube")), quote)
    assert d.facts.feeding_order.route == "not_stated"
    assert nonzero(d) == {("feeding_order", "ungrounded_text"): 1}


# --- 5. intake table ------------------------------------------------------------------
IO = ("Intake\nNG Day | 128(84.2)\nNG Night | 128(84.2)\n24 Hour Total | 256(168.4) | 128(84.2)\n"
      "Output | 128(84.2)")
IO_QUOTE = "24 Hour Total | 256(168.4) | 128(84.2)"


def intake(total, per_kg, quote=IO_QUOTE):
    return {"total_ml_24h": total, "ml_per_kg_24h": per_kg, "quote": quote}


def test_intake_pair_from_the_table_is_kept():
    kept, drops = apply_guard(facts(intakes=[intake(256, 168.4)]), IO)
    assert drops == {} and kept.intakes[0].total_ml_24h == 256


@pytest.mark.parametrize(("item", "reason"), [
    (intake(128, 84.2), "pair_mismatch"),  # not the pair right after the label
    (intake(128, 168.4), "pair_mismatch"),
    (intake(168.4, 256), "pair_mismatch"),
    (intake(2000, None), "out_of_range"),
    (intake(256, 400), "out_of_range"),
    (intake(300, None), "number_not_in_quote"),
    (intake(None, None), "number_not_in_quote"),
    (intake(128, 84.2, "NG Night | 128(84.2)"), "pair_mismatch"),  # one shift cell
    (intake(128, 84.2, "Output | 128(84.2)"), "label_missing"),
])
def test_intake_rejections(item, reason):
    d = guard_details(facts(intakes=[item]), IO)
    assert d.facts.intakes == [] and nonzero(d) == {("intakes", reason): 1}


# --- 6. bradycardia -------------------------------------------------------------------
def brady(quote, count=1, **kw):
    base = {"count": count, "count_stated": True, "time_text": None, "event_date_text": None,
            "period_text": None, "stimulation": "not_stated", "quote": quote}
    return {**base, **kw}


@pytest.mark.parametrize("quote", [
    "Stable on room air, no A/B/D's this shift",
    "No ABD's overnight, tolerating feeds",
    "Apnea/Bradycardia: no events over night",
    "No bradycardia or apnea events overnight",
    "No brady or desat episodes today",
    "A/B/D events: none this shift",
])
def test_none_reported_needs_a_verified_negation(quote):
    kept, drops = apply_guard(
        facts(brady_status="none_reported", brady_none_quote=quote), f"Twin A. {quote}. End.")
    assert drops == {} and kept.brady_status == "none_reported"
    assert kept.brady_none_quote == quote


@pytest.mark.parametrize(("note", "quote"), [
    ("Stable on room air. Pump feeding over 90 minutes.", None),
    ("Stable on room air. Pump feeding over 90 minutes.", "Stable on room air"),
    ("Allergies: none known. Stable.", "Allergies: none known"),  # "none" not about events
    ("Twin A had 2 B/D events this shift.", "no A/B/D's this shift"),  # not in the note
    ("Abdomen soft, no abdominal distension.", "no abdominal distension"),
])
def test_unverified_none_reported_becomes_not_mentioned(note, quote):
    d = guard_details(facts(brady_status="none_reported", brady_none_quote=quote), note)
    assert d.facts.brady_status == "not_mentioned" and d.facts.brady_none_quote is None
    assert nonzero(d) == {("brady", "status_unverified"): 1} and d.drops == {"brady_status": 1}


def test_none_quote_is_dropped_for_other_statuses():
    note = "No A/B/D's this shift."
    kept, drops = apply_guard(
        facts(brady_status="events", brady_none_quote="No A/B/D's this shift"), note)
    assert kept.brady_status == "events" and kept.brady_none_quote is None and drops == {}
    kept, _ = apply_guard(facts(), note)
    assert kept.brady_status == "not_mentioned"


def test_occasional_events_without_count():
    quote = "Continues to have occasional events, self-resolved"
    item = brady(quote, count=None, count_stated=False)
    kept, drops = apply_guard(facts(brady_status="events", brady_events=[item]), quote)
    assert drops == {} and kept.brady_events[0].count is None
    kept, drops = apply_guard(facts(brady_status="events", brady_events=[]), quote)
    assert drops == {} and kept.brady_status == "events"


@pytest.mark.parametrize(("item", "reason"), [
    (brady("Continues to have occasional events", count=None, count_stated=True), "count_mismatch"),
    (brady("No A/B/D's this shift", count=None, count_stated=False), "negated"),
    (brady("No A/B/D's this shift", count=1), "negated"),
    (brady("B/D x1 - self-resolved", count=2), "count_mismatch"),
])
def test_brady_count_rules(item, reason):
    note = "Continues to have occasional events. No A/B/D's this shift. B/D x1 - self-resolved."
    d = guard_details(facts(brady_events=[item]), note)
    assert d.facts.brady_events == [] and nonzero(d) == {("brady", reason): 1}


def test_abbreviated_counts_are_read():
    note = "Had 1 B/D requiring gentle stim 3/14.\nB/D x1 - self-resolved."
    kept, drops = apply_guard(facts(brady_events=[
        brady("Had 1 B/D requiring gentle stim 3/14", event_date_text="3/14", stimulation="tactile"),
        brady("B/D x1 - self-resolved"),
    ]), note)
    assert drops == {} and kept.brady_events[0].event_date_text == "3/14"


def test_event_date_text_must_be_in_the_quote():
    note = "Had 1 B/D requiring gentle stim 3/14. Seen 3/15."
    d = guard_details(facts(brady_events=[
        brady("Had 1 B/D requiring gentle stim 3/14", event_date_text="3/15")]), note)
    assert d.facts.brady_events == []  # review C1: an ungrounded date drops the row
    assert nonzero(d) == {("brady", "ungrounded_qualifier"): 1}


@pytest.mark.parametrize("period", ["past 48 hours", "past 7 days", "this week", "since admission",
                                    "last 3 days", "since Monday", "since 3/10"])
def test_period_longer_than_24_hours_drops_the_row(period):
    quote = f"3 bradycardia events {period}"
    d = guard_details(facts(brady_events=[brady(quote, count=3, period_text=period)]), quote)
    assert d.facts.brady_events == [] and nonzero(d) == {("brady", "period_out_of_scope"): 1}


@pytest.mark.parametrize("period", ["with gavage feedings", "Last recorded B/D event",
                                    "during cares"])
def test_period_that_is_not_a_time_span_is_nulled_and_the_row_kept(period):
    quote = f"1 B/D event {period}"
    d = guard_details(facts(brady_events=[brady(quote, period_text=period)]), quote)
    assert d.facts.brady_events[0].period_text is None and d.facts.brady_events[0].count == 1
    assert nonzero(d) == {("brady", "period_not_time_span"): 1}
    assert d.ungrounded_by_field["period_text"] == 1 and d.drops == {"ungrounded_fields": 1}


@pytest.mark.parametrize("period", ["past 24 hours", "overnight", "this shift", "today",
                                    "last night", "yesterday", "day shift"])
def test_time_span_periods_are_kept(period):
    quote = f"1 B/D event {period}"
    kept, drops = apply_guard(facts(brady_events=[brady(quote, period_text=period)]), quote)
    assert drops == {} and kept.brady_events[0].period_text == period


EVERY_LINE = ("Breast Milk 24 Cals/oz; Orogastric Tube; HMF; 41; Every 3 Hrs; Infuse Over (min): "
              "90 min; Specify Advance Instructions: none")


def test_order_line_volume_with_an_interval_before_infuse_over():
    item = order(EVERY_LINE, cal_per_oz=24, volume_ml_per_feed=41, duration_min=90,
                 interval_hours=3)
    kept, drops = apply_guard(facts(feeding_order=item), EVERY_LINE)
    assert drops == {} and kept.feeding_order.volume_ml_per_feed == 41


def test_order_line_interval_is_not_a_volume():
    item = order(EVERY_LINE, volume_ml_per_feed=3)
    d = guard_details(facts(feeding_order=item), EVERY_LINE)
    assert d.facts.feeding_order.volume_ml_per_feed is None


def test_unstated_count_is_blanked_and_the_event_kept():
    note = "Brady at 02:15 to 68, self-resolved."
    row = {"count": 1, "count_stated": False, "time_text": "02:15", "event_date_text": None,
           "period_text": None, "stimulation": "none", "quote": note}
    d = guard_details(facts(brady_events=[row], brady_status="events"), note)
    (kept,) = d.facts.brady_events
    assert (kept.count, kept.count_stated, kept.time_text) == (None, False, "02:15")
    assert "brady_events" not in d.drops  # blanking is still counted under ungrounded fields


def test_invented_count_on_a_standing_phrase_never_survives():
    quote = "Continues to have occasional events"
    d = guard_details(facts(brady_events=[brady(quote, count=2, count_stated=False)]), quote)
    assert [e.count for e in d.facts.brady_events] == [None]


def test_unstated_count_on_a_negated_row_is_still_dropped():
    note = "No bradycardia at 02:15 care."
    row = {"count": 1, "count_stated": False, "time_text": None, "event_date_text": None,
           "period_text": None, "stimulation": "not_stated", "quote": note}
    d = guard_details(facts(brady_events=[row]), note)
    assert d.facts.brady_events == []
