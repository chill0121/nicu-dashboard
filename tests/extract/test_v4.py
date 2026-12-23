"""facts-v4: bradycardia kind, follow-up topic and date, oral total, crib, caffeine. Invented text."""

import json

import pytest

from nicu.extract.quotes import guard_details
from nicu.extract.schema import OUTPUT_SCHEMA, PROMPT_VERSION, NoteFacts, parse_facts

from .samples import payload

EMPTY = {"feeds": [], "brady_events": [], "measurements": [], "events": [], "respiratory_support": None}


def guarded(note, **fields):
    return guard_details(NoteFacts.model_validate(payload(**{**EMPTY, **fields})), note)


def objects(node):
    if isinstance(node, dict):
        if isinstance(node.get("properties"), dict):
            yield list(node["properties"])
        for v in node.values():
            yield from objects(v)
    elif isinstance(node, list):
        for v in node:
            yield from objects(v)


def test_every_item_starts_with_its_quote_and_ends_short():
    items = [p for p in objects(OUTPUT_SCHEMA) if "quote" in p]
    assert PROMPT_VERSION == "facts-v4" and len(items) >= 11
    assert all(p[0] == "quote" and not p[-1].endswith("_text") for p in items)


def test_v3_answers_still_parse():
    facts = parse_facts(json.dumps(payload()))
    assert facts.brady_events[0].kind == "current"
    assert (facts.events[0].topic, facts.events[0].due_text) == (None, None)
    assert facts.oral_total is None and facts.crib is None and facts.caffeine is None


def test_followup_date_must_be_in_its_quote():
    note = "Hearing screen scheduled for 11/24."
    ev = {"quote": note, "category": "test_planned", "needs_followup": True, "topic": "hearing_screen"}
    assert guarded(note, events=[{**ev, "due_text": "11/24"}]).facts.events[0].due_text == "11/24"
    d = guarded(note, events=[{**ev, "due_text": "11/25"}])
    assert d.facts.events[0].due_text is None and d.ungrounded_by_field["due_text"] == 1


@pytest.mark.parametrize(("quote", "volume", "percent", "kept"), [
    ("PO intake 86 mL (31%) in the past 24 hours", 86, 31, True),
    ("Took 40% of feeds by mouth", None, 40, True),
    ("PO intake 86 mL (31%) in the past 24 hours", 96, 31, False),
    ("PO intake 86 mL (31%) in the past 24 hours", 86, 86, False),
    ("PO intake 86 mL (31%) in the past 24 hours", None, None, False),
    ("NG intake 86 mL (31%) in the past 24 hours", 86, 31, False),
    ("Took 140% of feeds by mouth", None, 140, False),
])
def test_oral_total_needs_its_numbers_and_an_oral_word(quote, volume, percent, kept):
    item = {"quote": quote, "volume_ml": volume, "percent": percent, "period": "not_stated"}
    d = guarded(quote, oral_total=item)
    assert (d.facts.oral_total is not None) is kept
    assert d.drops == ({} if kept else {"oral_total": 1})


@pytest.mark.parametrize(("quote", "kind", "kept"), [
    ("Temps stable in open crib", "open_crib", True),
    ("Weaned to an open bassinet", "open_crib", True),
    ("Remains in isolette at 28 C", "isolette", True),
    ("Remains in isolette at 28 C", "open_crib", False),
    ("On radiant warmer", "radiant_warmer", True),
])
def test_crib_type_must_be_named(quote, kind, kept):
    d = guarded(quote, crib={"quote": quote, "type": kind})
    assert (d.facts.crib is not None) is kept


@pytest.mark.parametrize(("quote", "status", "date_text", "kept", "date"), [
    ("Caffeine discontinued 11/11", "stopped", "11/11", True, "11/11"),
    ("Caffeine discontinued 11/11", "stopped", "11/12", True, None),
    ("Continues on caffeine 10 mg/kg", "on", None, True, None),
    ("Off respiratory stimulant since 11/11", "stopped", "11/11", False, None),
])
def test_caffeine_must_be_named_and_its_date_quoted(quote, status, date_text, kept, date):
    d = guarded(quote, caffeine={"quote": quote, "status": status, "date_text": date_text})
    assert (d.facts.caffeine is not None) is kept
    assert not kept or d.facts.caffeine.date_text == date


def test_new_facts_reach_their_tables(tmp_path):
    from nicu.extract.facts import rebuild_fact_tables
    from nicu.store.db import connect

    from .test_facts import add_facts, add_note, dump

    conn = connect(tmp_path)
    text = ("PO total past 24 hours 118 mL (37%). Moved to open crib. Caffeine discontinued 11/11. "
            "Hearing screen scheduled for 11/24. Continues to have occasional events.")
    add_note(conn, "d1", text=text)
    add_facts(conn, "d1", payload(**{**EMPTY, 
        "oral_total": {"quote": "PO total past 24 hours 118 mL (37%)", "volume_ml": 118, "percent": 37,
                       "period": "24h"},
        "crib": {"quote": "Moved to open crib", "type": "open_crib"},
        "caffeine": {"quote": "Caffeine discontinued 11/11", "status": "stopped", "date_text": "11/11"},
        "events": [{"quote": "Hearing screen scheduled for 11/24", "category": "test_planned",
                    "needs_followup": True, "due_text": "11/24", "topic": "hearing_screen"}],
        "brady_status": "events",
        "brady_events": [{"quote": "Continues to have occasional events", "count": None,
                          "count_stated": False, "time_text": None, "event_date_text": None,
                          "period_text": None, "stimulation": "not_stated", "kind": "standing"}]}))
    assert rebuild_fact_tables(conn, "twin_a")["invalid_facts"] == 0
    (o,) = dump(conn, "oral_totals")
    assert (o["volume_ml"], o["percent"], o["period"]) == (118, 37, "24h")
    assert [(r["kind"], r["value"], r["date_text"]) for r in dump(conn, "care_status")] == [
        ("crib", "open_crib", None), ("caffeine", "stopped", "11/11")]
    (e,) = dump(conn, "note_events")
    assert (e["due_text"], e["topic"]) == ("11/24", "hearing_screen")
    assert dump(conn, "brady_events")[0]["kind"] == "standing"


# --- intake and output tables: the "24 Hour Total" column (layout only; numbers invented) ---
def table(po="P.O.(mL/kg) | 12(6) | | 24(12) | 36(18) | 11(5.5) | | | 11(5.5)",
          shift="Shift Total(mL/kg) | 80(40) | 80(40) | 250(125) | 70(35) | | | 70(35)", first=True):
    full = "Shift | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total"
    trimmed = "Shift | 1500-2259 | 2300-0659 | 24 Hour Total"
    today = " | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total"
    return f"I&O:\n{full if first else trimmed}{today}\nINTAKE\n{po if first else shift}\nOUTPUT\n"


def test_po_row_total_is_accepted_from_its_column():
    q = "P.O.(mL/kg) | 12(6) | | 24(12) | 36(18)"
    d = guarded(table(), oral_total={"quote": q, "volume_ml": 36, "percent": None, "period": "24h"})
    assert d.facts.oral_total.volume_ml == 36


@pytest.mark.parametrize(("volume", "quote", "period"), [
    (24, "P.O.(mL/kg) | 12(6) | | 24(12) | 36(18)", "24h"),  # one shift's cell
    (11, "P.O.(mL/kg) | 12(6) | | 24(12) | 36(18) | 11(5.5) | | | 11(5.5)", "24h"),  # today, unfinished
    (36, "P.O.(mL/kg) | 12(6) | | 24(12) | 36(18)", "shift"),  # a day total is not a shift
])
def test_other_po_cells_are_not_a_day_total(volume, quote, period):
    d = guarded(table(), oral_total={"quote": quote, "volume_ml": volume, "percent": None, "period": period})
    assert d.facts.oral_total is None


def test_intake_total_with_a_shift_cut_off_is_accepted_from_its_column():
    q = "Shift Total(mL/kg) | 80(40) | 80(40) | 250(125)"
    ok = {"quote": q, "total_ml_24h": 250, "ml_per_kg_24h": 125}
    assert guarded(table(first=False), intakes=[ok]).facts.intakes[0].total_ml_24h == 250
    assert guarded(table(first=False), intakes=[{**ok, "total_ml_24h": 80, "ml_per_kg_24h": 40}]).facts.intakes == []
    assert guarded(table(first=False).replace("Shift | 15", "Hours | 15"), intakes=[ok]).facts.intakes == []


def test_a_single_unfinished_day_column_is_not_a_total():
    note = ("Shift | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total\n"
            "P.O.(mL/kg) | 11(5.5) | | | 11(5.5)\n")
    d = guarded(note, oral_total={"quote": "P.O.(mL/kg) | 11(5.5) | | | 11(5.5)", "volume_ml": 11,
                                  "percent": None, "period": "24h"})
    assert d.facts.oral_total is None
