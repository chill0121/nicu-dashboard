import logging

import pytest

from nicu.extract.quotes import apply_guard, normalize, verify
from nicu.extract.schema import NoteFacts

from .samples import INJECTION, NAME, NOTE, SENTINELS, payload


# --- normalize / verify ---
def test_normalize_collapses_space_case_quotes_and_nbsp():
    assert normalize("  Mom\u2019s  MILK\u00a0&\n\u201cdonor\u201d ") == "mom's milk & \"donor\""


def test_normalize_does_not_unescape_entities():
    # note text is already plain text (html_to_text decoded it once): no double unescape
    assert normalize("A &lt; B") == "a &lt; b"


@pytest.mark.parametrize(
    "quote, note",
    [
        ("mother’s milk by bottle", "Fed mother's milk by bottle today."),
        ("mother's milk by bottle", "Fed mother’s milk by bottle today."),
        ("24&nbsp;mL over 25 min", "Took 24 mL over 25 min."),
        ("24 mL over 25 min", "Took 24 mL over 25 min."),
        ("milk &amp; formula mix", "Plan: milk & formula mix."),
        ("“no events” overnight", 'Nurse wrote "no events" overnight.'),
        ("24 mL   over\n25 min", "Took 24 mL over 25 min."),
        ("ON NASAL CANNULA", "Remains on nasal cannula."),
        ("24 mL over 25 min.", "Took 24 mL over 25 min."),
    ],
)
def test_verify_tolerates_formatting_differences(quote, note):
    assert verify(quote, note)


def test_verify_fails_fabricated_number():
    note = "Took 24 mL over 25 min by bottle."
    assert not verify("Took 28 mL over 25 min", note)
    assert verify("Took 24 mL over 25 min", note)


def test_verify_requires_word_boundaries_for_numbers():
    # "4 mL over 25 min" is a substring of "24 mL over 25 min" but changes the value
    assert not verify("4 mL over 25 min", "Took 24 mL over 25 min.")
    assert not verify("Took 24 mL over 2", "Took 24 mL over 25 min.")


def test_verify_fails_short_quotes():
    note = "Took 24 mL over 25 min."
    assert not verify("24 mL", note)
    assert not verify("  24  mL  ", note)
    assert not verify("", note)
    assert verify("24 mL over", note)  # 10 characters


def test_verify_handles_non_strings():
    assert not verify(None, NOTE)  # type: ignore[arg-type]
    assert not verify("24 mL of fortified", None)  # type: ignore[arg-type]


# --- apply_guard ---
def test_guard_keeps_everything_when_all_quotes_match():
    facts = NoteFacts.model_validate(payload())
    kept, drops = apply_guard(facts, NOTE)
    assert kept == facts
    assert drops == {}


def test_guard_drops_bad_items_and_counts():
    bad_feed = {**payload()["feeds"][0], "quote": "28 mL of fortified maternal milk by bottle"}
    facts = NoteFacts.model_validate(
        payload(
            feeds=[payload()["feeds"][0], bad_feed],
            brady_events=[{**payload()["brady_events"][0], "quote": "Three bradycardia events overnight"}],
            events=[
                payload()["events"][0],
                {"category": "other", "needs_followup": False, "quote": "short"},
                {"category": "antibiotics", "needs_followup": True, "quote": "started ampicillin today"},
            ],
        )
    )
    kept, drops = apply_guard(facts, NOTE)
    assert drops == {"feeds": 1, "brady_events": 1, "events": 2}
    assert len(kept.feeds) == 1 and kept.feeds[0].volume_ml == 24
    assert kept.brady_events == []
    assert [e.category for e in kept.events] == ["test_planned"]
    assert kept.measurements == facts.measurements
    assert kept.respiratory_support == facts.respiratory_support
    assert kept.author_role == facts.author_role
    assert facts.feeds[1].quote.startswith("28")  # input not mutated


def test_guard_drops_respiratory_support():
    facts = NoteFacts.model_validate(
        payload(respiratory_support={"mode": "cpap", "quote": "on CPAP of 6 cm H2O"})
    )
    kept, drops = apply_guard(facts, NOTE)
    assert kept.respiratory_support is None
    assert drops == {"respiratory_support": 1}


def test_guard_drops_value_not_in_quote():
    # quote is verbatim but the extracted number is not the one the quote states
    facts = NoteFacts.model_validate(
        payload(
            feeds=[{**payload()["feeds"][0], "volume_ml": 28}],
            measurements=[
                {"kind": "weight_g", "value": 1900, "quote": "Weight today 1,850 g"},
                {"kind": "head_cm", "value": 30.5, "quote": "head circumference 30.5 cm"},
            ],
        )
    )
    kept, drops = apply_guard(facts, NOTE)
    assert drops == {"feeds": 1, "measurements": 1}
    assert [m.kind for m in kept.measurements] == ["head_cm"]


def test_guard_accepts_weight_stated_in_kg():
    note = "Weight 1.85 kg today, up 20 g."
    facts = NoteFacts.model_validate(
        payload(feeds=[], brady_events=[], events=[], respiratory_support=None,
                measurements=[{"kind": "weight_g", "value": 1850, "quote": "Weight 1.85 kg today"}])
    )
    kept, drops = apply_guard(facts, note)
    assert drops == {} and kept.measurements[0].value == 1850


def test_guard_accepts_feed_without_numbers():
    facts = NoteFacts.model_validate(
        payload(feeds=[{"volume_ml": None, "duration_min": None, "route": "tube", "milk": "not_stated",
                        "quote": "remainder by NG tube"}])
    )
    _, drops = apply_guard(facts, NOTE)
    assert drops == {}


def test_guard_output_never_contains_note_text(caplog):
    caplog.set_level(logging.DEBUG)
    facts = NoteFacts.model_validate(
        payload(events=[{"category": "other", "needs_followup": False, "quote": f"{NAME} {INJECTION}"},
                        {"category": "other", "needs_followup": False, "quote": f"Seen by {NAME}, MD"}])
    )
    kept, drops = apply_guard(facts, "unrelated synthetic note text about Twin B")
    assert all(isinstance(k, str) and type(v) is int for k, v in drops.items())
    assert set(drops) <= {"feeds", "brady_events", "measurements", "respiratory_support", "events"}
    rendered = repr(drops) + str(drops) + repr(kept) + caplog.text
    for s in SENTINELS + ("Twin B", "unrelated"):
        assert s not in rendered
    assert caplog.records == []


# --- grounding of displayed free-text fields ---
def test_grounded_text_fields_are_kept():
    facts = NoteFacts.model_validate(payload())
    kept, drops = apply_guard(facts, NOTE)
    assert drops == {}
    assert kept.brady_events[0].time_text == "02:15 and 04:40"
    assert kept.brady_events[0].period_text == "overnight"


def test_grounding_tolerates_formatting_but_not_partial_words():
    facts = NoteFacts.model_validate(
        payload(brady_events=[{**payload()["brady_events"][0],
                               "time_text": "02:15  AND\n04:40", "period_text": "night"}])
    )
    kept, drops = apply_guard(facts, NOTE)
    # "night" is inside "overnight" only as part of a word: not grounded, so the row is
    # dropped (an ungrounded period could move the count to another day)
    assert kept.brady_events == [] and drops == {"brady_events": 1}
    facts = NoteFacts.model_validate(
        payload(brady_events=[{**payload()["brady_events"][0], "time_text": "02:15  AND\n04:40"}]))
    kept, drops = apply_guard(facts, NOTE)
    assert kept.brady_events[0].time_text == "02:15  AND\n04:40" and drops == {}


def test_ungrounded_text_fields_are_nulled_and_counted_item_kept():
    # time_text is in the note but not inside the item's own quote: nulled, row kept
    facts = NoteFacts.model_validate(
        payload(brady_events=[{**payload()["brady_events"][0],
                               "time_text": "Respiratory: on nasal cannula"}])
    )
    kept, drops = apply_guard(facts, NOTE)
    assert len(kept.feeds) == 1 and kept.feeds[0].volume_ml == 24
    assert len(kept.brady_events) == 1 and kept.brady_events[0].count == 2
    assert kept.brady_events[0].time_text is None
    assert kept.brady_events[0].period_text == "overnight"
    assert drops == {"ungrounded_fields": 1}
    assert facts.brady_events[0].time_text == "Respiratory: on nasal cannula"  # not mutated


def test_ungrounded_date_or_period_drops_the_row():
    for extra in ({"period_text": "past 24 hours"}, {"event_date_text": "on Friday"}):
        facts = NoteFacts.model_validate(
            payload(brady_events=[{**payload()["brady_events"][0], **extra}]))
        kept, drops = apply_guard(facts, NOTE)
        assert kept.brady_events == [] and drops == {"brady_events": 1}


def test_empty_text_field_is_ungrounded():
    facts = NoteFacts.model_validate(
        payload(brady_events=[{**payload()["brady_events"][0], "event_date_text": "  "}]))
    kept, drops = apply_guard(facts, NOTE)
    assert kept.brady_events == [] and drops == {"brady_events": 1}


def test_dropped_items_are_not_also_counted_as_ungrounded():
    facts = NoteFacts.model_validate(
        payload(brady_events=[{**payload()["brady_events"][0], "quote": "fabricated brady sentence",
                               "event_date_text": "x"}])
    )
    _, drops = apply_guard(facts, NOTE)
    assert drops == {"brady_events": 1}


def test_ungrounded_text_never_reaches_counts_or_logs(caplog):
    caplog.set_level(logging.DEBUG)
    facts = NoteFacts.model_validate(
        payload(
            brady_events=[{**payload()["brady_events"][0], "time_text": NAME},
                          {**payload()["brady_events"][0], "period_text": INJECTION,
                           "event_date_text": f"{NAME} {INJECTION}", "quote": "Two bradycardia events overnight"}],
        )
    )
    kept, drops = apply_guard(facts, NOTE)
    assert drops == {"ungrounded_fields": 1, "brady_events": 1}
    rendered = repr(drops) + str(drops) + repr(kept) + str(kept) + caplog.text
    for s in SENTINELS:
        assert s not in rendered
    assert caplog.records == []
    assert all(s not in (kept.brady_events[0].event_date_text or "") for s in SENTINELS)
