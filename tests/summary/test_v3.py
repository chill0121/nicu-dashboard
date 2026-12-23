"""summary-v3: what changed since the last summary, currency, stored drops. Invented data."""

import json
from datetime import timedelta

import pytest

from nicu.summary import guard, store
from nicu.summary.inputs import build_inputs
from nicu.summary.prompt import PROMPT_VERSION, SYSTEM_PROMPT, build_request
from nicu.summary.runner import summarize_patient
from nicu.summary.schema import OUTPUT_SCHEMA, SummaryFacts, SummaryItem, parse_summary
from nicu.summary.timeline import build_timeline

from .helpers import NOW, TZ, add_note, add_weight, make_db
from .test_runner import FakeClient, cfg, reply

EMPTY = {"whats_new": [], "progress": [], "concerns": [], "goals": [], "questions_for_team": []}


@pytest.fixture
def conn(tmp_path):
    c = make_db(tmp_path)
    add_note(c, "a", "first", "2026-11-28T18:00:00+00:00", "Expect discharge around week 36.")
    add_note(c, "a", "old", "2026-12-08T18:00:00+00:00", "Feeds 24 cal.")
    add_note(c, "a", "new", "2026-12-10T16:00:00+00:00", "Feeds changed to 22 cal.")
    add_weight(c, "a", "2026-11-30T14:00:00+00:00", 1200)
    add_weight(c, "a", "2026-12-09T14:00:00+00:00", 1500)
    add_weight(c, "a", "2026-12-10T14:00:00+00:00", 1530)
    return c


def event(conn, doc, at, quote):
    conn.execute("INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote)"
                 " VALUES ('a',?,?,'test_planned',1,?)", (doc, at, quote))
    conn.commit()


def inputs(conn, since=NOW - timedelta(days=1)):
    return build_inputs(conn, "a", TZ, NOW, 3, since=since)


def guarded(conn, section, text, refs):
    facts = SummaryFacts(**{**EMPTY, section: [SummaryItem(text=text, refs=refs)]})
    out, drops = guard.apply(facts, inputs(conn))
    return bool(getattr(out, section)), drops


def test_schema_leads_with_whats_new_and_old_summaries_still_parse():
    assert OUTPUT_SCHEMA["required"][0] == "whats_new" and "default" not in json.dumps(OUTPUT_SCHEMA)
    old = {k: v for k, v in EMPTY.items() if k != "whats_new"}
    assert parse_summary(json.dumps(old)).whats_new == []


def test_new_and_current_sources_are_told_apart(conn):
    event(conn, "old", "2026-12-01T18:00:00+00:00", "Eye exam to be booked")
    event(conn, "new", "2026-12-10T16:00:00+00:00", "Eye exam to be booked")  # still repeated
    event(conn, "old", "2026-12-01T18:00:00+00:00", "Head ultrasound to be booked")  # not repeated
    i = inputs(conn)
    assert {"note:new", "wt:2026-12-10"} <= i.new_refs
    assert not {"note:old", "note:first", "wt:2026-12-09"} & i.new_refs
    events = {t.text: t.ref for t in i.timeline if t.kind == "event"}
    eye = next(r for t, r in events.items() if "Eye exam" in t)
    head = next(r for t, r in events.items() if "ultrasound" in t)
    assert eye in i.current_refs and eye not in i.new_refs and head not in i.current_refs
    assert "note:first" not in i.current_refs and "wt:2026-11-30" not in i.current_refs


def test_request_marks_each_source(conn):
    content = build_request("m", inputs(conn))["messages"][0]["content"]
    assert "wt:2026-12-10 | 2026-12-10 | new | " in content
    assert "wt:2026-12-09 | 2026-12-09 | current | " in content
    assert "wt:2026-11-30 | 2026-11-30 | earlier | " in content
    assert '<note ref="note:new" status="new"' in content
    assert '<note ref="note:first" status="earlier"' in content


@pytest.mark.parametrize(("section", "refs", "kept", "reason"), [
    ("whats_new", ["note:new"], True, None),
    ("whats_new", ["note:new", "note:old"], True, None),  # what it changed from may be cited too
    ("whats_new", ["note:old"], False, "not_new"),
    ("goals", ["note:first"], False, "not_current"),
    ("concerns", ["note:first"], False, "not_current"),
    ("questions_for_team", ["note:first"], False, "not_current"),
    ("goals", ["note:first", "note:new"], True, None),
    ("progress", ["note:first"], True, None),  # history belongs in progress
])
def test_guard_enforces_new_and_current(conn, section, refs, kept, reason):
    ok, drops = guarded(conn, section, "Something the notes state.", refs)
    assert ok is kept and (reason is None or drops[reason] == 1)


def test_since_is_the_last_summary_of_an_earlier_day(conn):
    body = json.dumps({**EMPTY, "whats_new": [{"text": "Feeds changed.", "refs": ["note:new"]}],
                       "progress": [{"text": "Growing.", "refs": ["note:old"]}]})
    c = FakeClient(reply(body))
    first = summarize_patient(conn, c, cfg(), "a", NOW - timedelta(days=1))  # Dec 9
    assert first.drops["unknown_ref"] == 1  # note:new was not written yet
    assert summarize_patient(conn, c, cfg(), "a", NOW).status == "ok"
    got = store.latest(conn, "a")
    assert got.row.since_at == "2026-12-08T18:00:00+00:00"  # through_note_at of Dec 9's summary
    summarize_patient(conn, c, cfg(), "a", NOW + timedelta(hours=2), force=True)
    assert store.latest(conn, "a").row.since_at == "2026-12-08T18:00:00+00:00"  # same day: same start


def test_first_summary_looks_back_one_day_and_drops_are_stored(conn):
    body = json.dumps({**EMPTY, "progress": [{"text": "Growing.", "refs": ["note:old"]},
                                             {"text": "Weighs 99 g.", "refs": ["note:old"]}]})
    summarize_patient(conn, FakeClient(reply(body)), cfg(), "a", NOW)
    row = store.latest(conn, "a").row
    assert row.since_at == (NOW - timedelta(days=1)).isoformat()
    assert json.loads(row.drops_json) == {"number_not_in_source": 1}


def test_schema_failure_stop_is_invalid(conn):
    good = json.dumps({**EMPTY, "progress": [{"text": "Growing.", "refs": ["note:old"]}]})
    r = summarize_patient(conn, FakeClient(reply(good, stop="schema_enforcement_failed")), cfg(), "a", NOW)
    assert r.status == "invalid"


def test_path_home_facts_reach_the_timeline_as_changes(conn):
    conn.executemany("INSERT INTO visits (patient_key, doc_id, at, role) VALUES ('a',?,?,?)",
                     [("d1", "2026-12-08T18:00:00Z", "nurse"), ("d2", "2026-12-09T18:00:00Z", "nurse"),
                      ("d3", "2026-12-10T17:00:00Z", "speech_therapy")])
    conn.executemany("INSERT INTO care_status (patient_key, doc_id, at, kind, value, date_text, quote)"
                     " VALUES ('a',?,?,?,?,NULL,'q')", [
                         ("d1", "2026-12-08T18:00:00Z", "crib", "isolette"),
                         ("d2", "2026-12-09T18:00:00Z", "crib", "open_crib"),
                         ("d3", "2026-12-10T17:00:00Z", "crib", "isolette"),  # copied background
                         ("d1", "2026-12-08T18:00:00Z", "caffeine", "on"),
                         ("d2", "2026-12-09T18:00:00Z", "caffeine", "on")])
    conn.execute("INSERT INTO oral_totals VALUES ('a','d2','2026-12-09T18:00:00Z',54,18,'24h','q')")
    conn.execute("INSERT INTO oral_totals VALUES ('a','d3','2026-12-10T17:00:00Z',20,40,'shift','q')")
    conn.commit()
    text = {t.ref: t.text for t in build_timeline(conn, "a", TZ, NOW)}
    assert text["bed:2026-12-09"] == "Bed: open crib" and "bed:2026-12-10" not in text
    assert text["caffeine:2026-12-08"] == "Caffeine: on" and "caffeine:2026-12-09" not in text
    assert text["oral:2026-12-09"] == "By mouth: 18%, 54 mL in 24 h" and "oral:2026-12-10" not in text


def test_prompt_rules():
    t = " ".join(SYSTEM_PROMPT.split())
    assert PROMPT_VERSION == "summary-v3.1"
    for phrase in ("whats_new", "status new", "why", "repeated from earlier", "still in force",
                   "discharge", "empty list"):
        assert phrase in t
