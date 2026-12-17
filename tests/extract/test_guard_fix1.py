"""Task 14 review fix round 1 (task-14-review.md): failing inputs as tests. Synthetic only."""

import pytest

from nicu.extract.quotes import apply_guard, guard_details
from nicu.extract.schema import NoteFacts

EMPTY = {"author_role": "nurse", "feeds": [], "brady_events": [], "measurements": [],
         "respiratory_support": None, "events": []}


def facts(**fields) -> NoteFacts:
    return NoteFacts.model_validate({**EMPTY, **fields})


def nonzero(d) -> dict:
    return {(fam, r): n for fam, c in d.reasons.items() for r, n in c.items() if n}


def brady(quote, count=1, **kw):
    base = {"count": count, "count_stated": True, "time_text": None, "event_date_text": None,
            "period_text": None, "stimulation": "not_stated", "quote": quote}
    return {**base, **kw}


def only_brady(item, note):
    return guard_details(facts(brady_events=[item]), note)


# --- C1: an ungrounded date or period drops the row; undatable quotes drop it ----------
@pytest.mark.parametrize(("item", "field"), [
    (brady("Twin A had 3 B/D events on 12/13", count=3, event_date_text="Dec 13"), "date"),
    (brady("Twin A had 3 B/D events on 12/13", count=3, event_date_text="12/13/26"), "date"),
    (brady("had 4 bradys in the past 3 days", count=4, period_text="last 72 hours"), "period"),
    (brady("2 bradycardia events overnight", count=2, period_text="past 24 hours"), "period"),
])
def test_ungrounded_date_or_period_drops_the_row(item, field):
    note = f"Note. {item['quote']}. End."
    d = only_brady(item, note)
    assert d.facts.brady_events == []
    assert nonzero(d) == {("brady", "ungrounded_qualifier"): 1}
    assert d.drops == {"brady_events": 1}


@pytest.mark.parametrize("quote", [
    "Twin A had 3 B/D events on 12/13",
    "Had 1 B/D requiring gentle stim 12-13",
    "Last recorded B/D event on Dec 13",
    "1 brady event 12/13/26 with feeds",
])
def test_date_in_quote_without_event_date_text_drops_the_row(quote):
    count = 3 if "3 B/D" in quote else 1
    d = only_brady(brady(quote, count=count), quote)
    assert d.facts.brady_events == []
    assert nonzero(d) == {("brady", "date_not_captured"): 1}


@pytest.mark.parametrize("quote", [
    "had 4 bradys in the past 3 days",
    "4 brady events this week",
    "4 bradycardia events since admission",
    "4 bradycardia events since Monday",
    "4 bradycardia events in the last 48 hours",
])
def test_long_period_in_quote_without_period_text_drops_the_row(quote):
    d = only_brady(brady(quote, count=4), quote)
    assert d.facts.brady_events == []
    assert nonzero(d) == {("brady", "period_out_of_scope"): 1}


def test_rows_whose_fields_carry_the_date_or_period_are_kept():
    note = "Had 1 B/D requiring gentle stim 12/13.\n3 events overnight, 10 since admission."
    kept, drops = apply_guard(facts(brady_events=[
        brady("Had 1 B/D requiring gentle stim 12/13", event_date_text="12/13"),
        brady("3 events overnight, 10 since admission", count=3, period_text="overnight"),
    ]), note)
    assert drops == {} and len(kept.brady_events) == 2


def test_time_text_is_still_nulled_not_dropped():
    note = "1 bradycardia event at 02:15 overnight."
    d = only_brady(brady("1 bradycardia event at 02:15 overnight", time_text="03:00"), note)
    assert len(d.facts.brady_events) == 1 and d.facts.brady_events[0].time_text is None
    assert nonzero(d) == {("brady", "ungrounded_text"): 1}


def test_clock_times_and_slashed_abbreviations_are_not_dates():
    note = "2 A/B/D's at 02:15 and 04:40, both self-resolved."
    kept, drops = apply_guard(facts(brady_events=[
        brady("2 A/B/D's at 02:15 and 04:40", count=2)]), note)
    assert drops == {} and kept.brady_events[0].count == 2


# --- I1: none_reported binds to a brady-family term -------------------------------------
def status(quote, note=None):
    return guard_details(facts(brady_status="none_reported", brady_none_quote=quote),
                         note or f"Twin A. {quote}. End.")


@pytest.mark.parametrize("quote", [
    "No episodes of emesis",
    "No events of concern with the family",
    "no new spells of crying",
    "No apnea of prematurity medications needed",
    "Allergies: None. Brady x2 overnight",
    "Desats: none; brady: 2",
    "No events overnight, mom at bedside",
    "No events",
])
def test_none_reported_rejected(quote):
    d = status(quote)
    assert d.facts.brady_status == "not_mentioned"
    assert nonzero(d) == {("brady", "status_unverified"): 1}


@pytest.mark.parametrize("quote", [
    "Stable on room air, no A/B/D's this shift",
    "No ABD's overnight",
    "Apnea/Bradycardia: no events over night",
    "Apnea/Bradycardia: none",
    "A/B/D's: none this shift",
    "No bradycardia or apnea events in the past 24 hours",
    "No brady or desat episodes today",
    "VSS on room air, no events overnight",
    "Stable in RA - no events",
])
def test_none_reported_accepted(quote):
    d = status(quote)
    assert d.facts.brady_status == "none_reported" and d.drops == {}


# --- I2: count_stated true needs a number in the quote -----------------------------------
@pytest.mark.parametrize("quote", [
    "Continues to have occasional events",
    "Brady with a feed overnight",
    "A/B/D events are self resolved",
    "bradycardia event at 02:15, resolved on its own",
])
def test_count_without_a_number_becomes_not_stated(quote):
    d = only_brady(brady(quote, count=3), quote)
    [row] = d.facts.brady_events
    assert row.count is None and row.count_stated is False
    assert d.ungrounded_by_field["count"] == 1
    assert nonzero(d) == {("brady", "ungrounded_text"): 1}


@pytest.mark.parametrize(("quote", "count"), [
    ("B/D x1 - self-resolved", 1), ("2 B/D's overnight", 2), ("brady x 3 with cares", 3),
    ("two bradycardia events", 2), ("Brady: 2 overnight", 2), ("1 bradycardia event at 02:15", 1),
])
def test_count_with_a_number_is_kept(quote, count):
    kept, drops = apply_guard(facts(brady_events=[brady(quote, count=count)]), quote)
    assert drops == {} and kept.brady_events[0].count == count


# --- M2: bare x N / N x counts must sit with a brady-family word -------------------------
def test_dose_multiplier_is_not_a_brady_count():
    quote = "caffeine 2.5 mg/kg x1 dose, had brady events"
    d = only_brady(brady(quote, count=1), quote)
    assert d.facts.brady_events[0].count is None  # no count for the brady clause


def test_count_in_another_clause_is_not_read():
    quote = "brady overnight, desat x 3 with cares"
    kept, drops = apply_guard(facts(brady_events=[brady(quote, count=3)]), quote)
    assert drops == {}
    assert kept.brady_events[0].count == 3  # desat is a brady-family word
    quote = "brady overnight, feeds x3 today"
    kept, _ = apply_guard(facts(brady_events=[brady(quote, count=3)]), quote)
    assert kept.brady_events[0].count is None


# --- I3: IDFS scores follow their own IDFS label ------------------------------------------
TEMPLATE = ("Most Recent Readiness and Quality Score:\nIDFS Readiness: 2\nIDFS Quality: 3")
TEMPLATE_QUOTE = "Most Recent Readiness and Quality Score: IDFS Readiness: 2 IDFS Quality: 3"


def idfs(readiness, quality, quote):
    return {"readiness": readiness, "quality": quality, "quote": quote}


@pytest.mark.parametrize(("item", "note"), [
    (idfs(2, 2, TEMPLATE_QUOTE), TEMPLATE),  # quality is 3, not the readiness 2
    (idfs(2, 2, "IDFS Readiness: IDFS Quality: 2"), "IDFS Readiness: IDFS Quality: 2"),
    (idfs(5, None, "Twin B: IDFS goal 5 by discharge"), "Twin B: IDFS goal 5 by discharge."),
    (idfs(1, None, "IDFS Readiness score 1-5 scale: 4"), "IDFS Readiness score 1-5 scale: 4."),
    (idfs(4, None, "Readiness score 1-5 scale: 4"), "Readiness score 1-5 scale: 4."),
    (idfs(None, 3, "IDFS: sleep quality 3 hours of rest"), "IDFS: sleep quality 3 hours of rest."),
    (idfs(1, None, "IDFS Readiness: 3 (prev 1)"), "IDFS Readiness: 3 (prev 1)."),  # G5
])
def test_idfs_rejected(item, note):
    d = guard_details(facts(idfs=[item]), note)
    assert d.facts.idfs == []


@pytest.mark.parametrize(("item", "note"), [
    (idfs(2, 3, TEMPLATE_QUOTE), TEMPLATE),
    (idfs(None, 2, "IDFS Readiness: IDFS Quality: 2"), "IDFS Readiness: IDFS Quality: 2"),
    (idfs(3, None, "IDFS Readiness: 3 (prev 1)"), "IDFS Readiness: 3 (prev 1)."),
    (idfs(4, 2, "IDFS readiness=4, IDFS quality - 2"), "IDFS readiness=4, IDFS quality - 2."),
])
def test_idfs_accepted(item, note):
    kept, drops = apply_guard(facts(idfs=[item]), note)
    assert drops == {} and len(kept.idfs) == 1


# --- I4: intake pair right after its 24 hour total label, on one line ----------------------
HEADER_TABLE = "Intake | Day | Night | 24 Hour Total\nNG | 150(59.5) | 250(99.2) | 400(158.73)"
ROW_TABLE = "Intake\n24 Hour Total | 400(158.73)\nNG Night | 250(99.2)\nOutput | 3 voids"


def intake(total, per_kg, quote):
    return {"total_ml_24h": total, "ml_per_kg_24h": per_kg, "quote": quote}


def test_intake_row_label_followed_by_its_pair_is_kept():
    for label in ("24 Hour Total", "24 hr total"):
        note = ROW_TABLE.replace("24 Hour Total", label)
        kept, drops = apply_guard(facts(intakes=[intake(400, 158.73, f"{label} | 400(158.73)")]),
                                  note)
        assert drops == {} and kept.intakes[0].ml_per_kg_24h == 158.73


@pytest.mark.parametrize(("item", "note", "reason"), [
    # a shift cell from the data row shown as the 24 h total (header layout)
    (intake(150, 59.5, "Intake | Day | Night | 24 Hour Total NG | 150(59.5) | 250(99.2) | "
            "400(158.73)"), HEADER_TABLE, "row_span"),
    # an NG data row, but not three shift pairs summing to the last: no total is proven
    (intake(400, 158.73, "NG | 150(59.5) | 250(99.2) | 400(158.73)"), HEADER_TABLE,
     "pair_mismatch"),
    # a "row" stitched from two rows
    (intake(250, 99.2, "24 Hour Total | 400(158.73) NG Night | 250(99.2)"), ROW_TABLE, "row_span"),
    (intake(250, 99.2, "24 Hour Total | 400(158.73) | 250(99.2)"),
     "24 Hour Total | 400(158.73) | 250(99.2)", "pair_mismatch"),
    (intake(400, 99.2, "24 Hour Total | 400(158.73)"), ROW_TABLE, "number_not_in_quote"),
    (intake(400, 99.2, "24 Hour Total | 400(158.73) | 400(99.2)"),
     "24 Hour Total | 400(158.73) | 400(99.2)", "pair_mismatch"),
])
def test_intake_rejections(item, note, reason):
    d = guard_details(facts(intakes=[item]), note)
    assert d.facts.intakes == [] and nonzero(d) == {("intakes", reason): 1}


# --- I5, M8, G11: weights that are not current ---------------------------------------------
def meas(value, quote):
    return {"kind": "weight_g", "value": value, "quote": quote}


@pytest.mark.parametrize(("value", "quote"), [
    (2080, "Twin A Birth weight 2080 g (4 lb 9.4 oz)"),
    (1950, "BW: 1.95 kg, current 2.4 kg"),
    (400, "now up 400 g this week"),
    (450, "weight increased by 450 g"),
    (2100, "dosing weight 2.1 kg"),
    (350, "weight decreased by 350 g overall"),
    (300, "Twin B down 300 g since birth"),
    (1840, "Wt 1.85 kg, previously 1840 g"),
])
def test_not_current_weights_are_dropped(value, quote):
    d = guard_details(facts(measurements=[meas(value, quote)]), quote)
    assert d.facts.measurements == []
    assert nonzero(d) == {("measurements", "weight_change"): 1}


@pytest.mark.parametrize(("value", "quote"), [
    (2400, "BW: 1.95 kg, current 2.4 kg"),
    (2330, "Twin A Gained 30 gm, weighs 2330 g"),
    (1200, "Weight 1,200 g today, gained 1200 g since birth"),  # G11: one clean match keeps it
    (2520, "Current weight: 2.52 kg (5 lb 8.9 oz)"),
])
def test_current_weights_beside_changes_are_kept(value, quote):
    kept, drops = apply_guard(facts(measurements=[meas(value, quote)]), quote)
    assert drops == {} and kept.measurements[0].value == value


# --- M3, G3: feeding order numbers ----------------------------------------------------------
def order(quote, **values):
    base = {"cal_per_oz": None, "milk": "not_stated", "fortifier": "not_stated",
            "route": "not_stated", "volume_ml_per_feed": None, "duration_min": None,
            "ml_per_kg_day": None, "interval_hours": None, "quote": quote}
    return {**base, **values}


def test_bare_none_takes_its_status_word_from_the_line():  # task 15 C (was rejected)
    d = status("VSS on room air. No events overnight")
    assert d.facts.brady_status == "none_reported"


def test_previous_calories_are_rejected():
    quote = "feeds 22 cal; previously 24 cal"
    d = guard_details(facts(feeding_order=order(quote, cal_per_oz=24)), quote)
    assert d.facts.feeding_order is None
    kept, drops = apply_guard(facts(feeding_order=order(quote, cal_per_oz=22)), quote)
    assert drops == {} and kept.feeding_order.cal_per_oz == 22
    for word in ("prior", "was", "from"):
        q = f"feeds 22 cal, {word} 24 cal"
        assert guard_details(facts(feeding_order=order(q, cal_per_oz=24)), q).facts.feeding_order is None


def test_order_volume_bare_number_before_infuse_over():  # task 15 (was: dropped as unit_missing)
    quote = "Plan: goal 150; Infuse Over (min): 60 min"
    d = guard_details(facts(feeding_order=order(quote, volume_ml_per_feed=150)), quote)
    assert d.facts.feeding_order.volume_ml_per_feed == 150 and nonzero(d) == {}


def test_intake_pair_must_be_the_cell_right_after_the_label():
    note = "24 Hour Total | 5 voids | 250(99.2)"
    d = guard_details(facts(intakes=[intake(250, 99.2, note)]), note)
    assert d.facts.intakes == [] and nonzero(d) == {("intakes", "pair_mismatch"): 1}


@pytest.mark.parametrize("quote", [
    "Stable on room air, no events of concern with feeds",
    "VSS, no episodes of emesis",
    "Stable, no events, mom at bedside",
])
def test_bare_none_with_a_status_word_but_about_other_things_is_rejected(quote):
    assert status(quote).facts.brady_status == "not_mentioned"


# --- intake, second layout: one shift data row whose last pair is the 24 h total ---------
SHIFT_TABLE = ("Shift | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total | Goal\n"
               "NG/GT(mL/kg) | 100(39.68) | 150(59.52) | 150(59.52) | 400(158.73) | 160\n"
               "Output | 2 voids | 1 void | 2 voids | 5 voids |")
SHIFT_ROW = "NG/GT(mL/kg) | 100(39.68) | 150(59.52) | 150(59.52) | 400(158.73)"


@pytest.mark.parametrize("label", ["NG/GT(mL/kg)", "PO intake", "Intake", "mL/kg", "NG"])
def test_shift_data_row_with_summed_total_is_kept(label):
    row = SHIFT_ROW.replace("NG/GT(mL/kg)", label)
    note = SHIFT_TABLE.replace("NG/GT(mL/kg)", label)
    kept, drops = apply_guard(facts(intakes=[intake(400, 158.73, row)]), note)
    assert drops == {} and (kept.intakes[0].total_ml_24h, kept.intakes[0].ml_per_kg_24h) == (400, 158.73)


def test_shift_sum_tolerates_one_ml():
    note = "NG | 100.4(39.8) | 150(59.5) | 150(59.5) | 401(159.1)"
    _kept, drops = apply_guard(facts(intakes=[intake(401, 159.1, note)]), note)
    assert drops == {}
    note = "NG | 100.4(39.8) | 150(59.5) | 150(59.5) | 402(159.5)"  # 1.6 mL off: rejected
    d = guard_details(facts(intakes=[intake(402, 159.5, note)]), note)
    assert d.facts.intakes == [] and nonzero(d) == {("intakes", "pair_mismatch"): 1}


@pytest.mark.parametrize(("item", "note", "reason"), [
    # the last pair is not the sum of the shifts
    (intake(450, 178.6, "NG | 100(39.68) | 150(59.52) | 150(59.52) | 450(178.6)"),
     "NG | 100(39.68) | 150(59.52) | 150(59.52) | 450(178.6)", "pair_mismatch"),
    # a shift value given as the total
    (intake(150, 59.52, SHIFT_ROW), SHIFT_TABLE, "pair_mismatch"),
    # per kg from another cell
    (intake(400, 59.52, SHIFT_ROW), SHIFT_TABLE, "pair_mismatch"),
    # header plus data row in one quote: spans two lines
    (intake(400, 158.73, "Shift | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total | Goal "
            + SHIFT_ROW), SHIFT_TABLE, "row_span"),
    (intake(400, 158.73, SHIFT_ROW + " | 160 Output | 2 voids"), SHIFT_TABLE, "row_span"),
    # the row label is not an intake
    (intake(400, 158.73, "Stool count | 100(39.68) | 150(59.52) | 150(59.52) | 400(158.73)"),
     "Stool count | 100(39.68) | 150(59.52) | 150(59.52) | 400(158.73)", "label_missing"),
])
def test_shift_data_row_rejections(item, note, reason):
    d = guard_details(facts(intakes=[item]), note)
    assert d.facts.intakes == [] and nonzero(d) == {("intakes", reason): 1}
