"""rebuild_fact_tables: FACT_DERIVED and source='note' measurements from ok note_facts."""

import json
from datetime import UTC, datetime

import pytest

from nicu.extract.facts import rebuild_fact_tables
from nicu.extract.schema import PROMPT_VERSION
from nicu.normalize import rebuild_normalized
from nicu.store.db import FACT_DERIVED, RAW_DERIVED, connect

from .samples import NOTE, payload

T1 = datetime(2026, 2, 1, 12, tzinfo=UTC)
AT = "2026-02-01T08:00:00Z"


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path)


def add_note(conn, doc_id, version="v1", key="twin_a", written_at=AT, text=NOTE, status="ok"):
    with conn:
        conn.execute(
            "INSERT INTO notes (patient_key, doc_id, doc_version, written_at, status, text)"
            " VALUES (?,?,?,?,?,?) ON CONFLICT (patient_key, doc_id) DO UPDATE SET"
            " doc_version=excluded.doc_version, text=excluded.text, status=excluded.status",
            (key, doc_id, version, written_at, status, text),
        )


def add_facts(conn, doc_id, facts=None, version="v1", key="twin_a", status="ok",
              created="2026-02-01T12:00:00+00:00", model="m", prompt=PROMPT_VERSION):
    body = json.dumps(facts if facts is not None else payload()) if status == "ok" else None
    with conn:
        conn.execute(
            "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model, status,"
            " facts_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (key, doc_id, version, prompt, model, status, body, created),
        )


def dump(conn, table):
    return [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]


def all_tables(conn):
    return {t: dump(conn, t) for t in (*FACT_DERIVED, "measurements")}


def test_rows_from_facts(conn):
    add_note(conn, "d1")
    add_facts(conn, "d1")
    counts = rebuild_fact_tables(conn, "twin_a")
    p = payload()
    assert dump(conn, "visits") == [
        {"patient_key": "twin_a", "doc_id": "d1", "at": AT, "role": "physician_neonatology"}
    ]
    feed = p["feeds"][0]
    assert dump(conn, "feeds") == [{
        "patient_key": "twin_a", "doc_id": "d1", "at": AT, "volume_ml": 24.0,
        "duration_min": 25.0, "route": "bottle", "milk": "fortified", "quote": feed["quote"],
    }]
    brady = p["brady_events"][0]
    assert dump(conn, "brady_events") == [{
        "patient_key": "twin_a", "doc_id": "d1", "at": AT, "count": 2,
        "time_text": brady["time_text"], "stimulation": "none",
        "period_text": brady["period_text"], "quote": brady["quote"],
        "event_date_text": None, "count_stated": 1, "kind": "current",
    }]
    assert dump(conn, "brady_status") == [
        {"patient_key": "twin_a", "doc_id": "d1", "at": AT, "status": "not_mentioned", "quote": None}
    ]
    assert dump(conn, "idfs_scores") == dump(conn, "feeding_orders") == dump(conn, "intakes") == []
    assert dump(conn, "note_events") == [{
        "patient_key": "twin_a", "doc_id": "d1", "at": AT, "category": "test_planned",
        "needs_followup": 1, "quote": p["events"][0]["quote"], "due_text": None, "topic": None,
    }]
    assert dump(conn, "resp_support") == [{
        "patient_key": "twin_a", "doc_id": "d1", "at": AT, "mode": "nasal_cannula",
        "quote": p["respiratory_support"]["quote"],
    }]
    assert dump(conn, "measurements") == [
        {"patient_key": "twin_a", "kind": "weight_g", "value": 1850.0, "unit": "g", "at": AT,
         "source": "note", "source_id": "d1", "quote": "Weight today 1,850 g"},
        {"patient_key": "twin_a", "kind": "head_cm", "value": 30.5, "unit": "cm", "at": AT,
         "source": "note", "source_id": "d1", "quote": "head circumference 30.5 cm"},
    ]
    assert counts == {
        "feeds": 1, "brady_events": 1, "visits": 1, "note_events": 1, "resp_support": 1,
        "idfs_scores": 0, "feeding_orders": 0, "intakes": 0, "brady_status": 1,
        "oral_totals": 0, "care_status": 0, "measurements": 2, "invalid_facts": 0, "skipped_no_time": 0, "stale_quote_skipped": 0,
    }


V2_NOTE = (
    "Twin A progress note. Current Diet: Maternal milk 24 Cals/oz; EBM; NG Tube; HMF; 32; "
    "Infuse Over (min): 60 min; Special Instructions: none.\n"
    "NG Day | 128(84.2)\nNG Night | 128(84.2)\n24 Hour Total | 256(168.4)\n"
    "IDFS Readiness: 2\nIDFS Quality: 3\n"
    "Apnea/Bradycardia: no events overnight. Had 1 B/D requiring gentle stim 3/14.\n"
    "Continues to have occasional events, self-resolved."
)


def v2_payload():
    return payload(
        feeds=[], measurements=[], events=[], respiratory_support=None,
        idfs=[{"readiness": 2, "quality": 3, "quote": "IDFS Readiness: 2 IDFS Quality: 3"}],
        feeding_order={
            "cal_per_oz": 24, "milk": "mother", "fortifier": "hmf", "route": "tube",
            "volume_ml_per_feed": 32, "duration_min": 60, "ml_per_kg_day": None,
            "interval_hours": None,
            "quote": "Current Diet: Maternal milk 24 Cals/oz; EBM; NG Tube; HMF; 32; "
                     "Infuse Over (min): 60 min"},
        intakes=[{"total_ml_24h": 256, "ml_per_kg_24h": 168.4,
                  "quote": "24 Hour Total | 256(168.4)"}],
        brady_status="none_reported", brady_none_quote="Apnea/Bradycardia: no events overnight",
        brady_events=[
            {"count": 1, "count_stated": True, "time_text": None, "event_date_text": "3/14",
             "period_text": None, "stimulation": "tactile",
             "quote": "Had 1 B/D requiring gentle stim 3/14"},
            {"count": None, "count_stated": False, "time_text": None, "event_date_text": None,
             "period_text": None, "stimulation": "not_stated",
             "quote": "Continues to have occasional events, self-resolved"},
        ],
    )


def test_v2_tables_from_facts(conn):
    add_note(conn, "d1", text=V2_NOTE)
    add_facts(conn, "d1", v2_payload())
    counts = rebuild_fact_tables(conn, "twin_a")
    assert counts["stale_quote_skipped"] == 0
    base = {"patient_key": "twin_a", "doc_id": "d1", "at": AT}
    p = v2_payload()
    assert dump(conn, "idfs_scores") == [{**base, "readiness": 2, "quality": 3,
                                          "quote": p["idfs"][0]["quote"]}]
    assert dump(conn, "feeding_orders") == [{
        **base, "cal_per_oz": 24.0, "milk": "mother", "fortifier": "hmf", "route": "tube",
        "volume_ml": 32.0, "duration_min": 60.0, "ml_per_kg_day": None, "interval_hours": None,
        "quote": p["feeding_order"]["quote"]}]
    assert dump(conn, "intakes") == [{**base, "total_ml": 256.0, "ml_per_kg": 168.4,
                                      "quote": p["intakes"][0]["quote"]}]
    assert dump(conn, "brady_status") == [{**base, "status": "none_reported",
                                           "quote": "Apnea/Bradycardia: no events overnight"}]
    rows = dump(conn, "brady_events")
    assert [(r["count"], r["count_stated"], r["event_date_text"]) for r in rows] == [
        (1, 1, "3/14"), (None, 0, None)]
    assert dump(conn, "feeds") == []  # an order is never a feed


def test_null_resp_support_and_empty_lists(conn):
    add_note(conn, "d1")
    add_facts(conn, "d1", payload(feeds=[], brady_events=[], measurements=[], events=[],
                                  respiratory_support=None, author_role="nurse"))
    counts = rebuild_fact_tables(conn, "twin_a")
    assert counts["visits"] == counts["brady_status"] == 1 and sum(counts.values()) == 2
    assert dump(conn, "visits")[0]["role"] == "nurse"


def test_rebuild_twice_is_identical(conn):
    for i, at in enumerate(["2026-02-02T08:00:00Z", AT, "2026-02-03T08:00:00Z"]):
        add_note(conn, f"d{i}", written_at=at)
        add_facts(conn, f"d{i}")
    rebuild_fact_tables(conn, "twin_a")
    first = all_tables(conn)
    rebuild_fact_tables(conn, "twin_a")
    assert all_tables(conn) == first
    assert [v["at"] for v in first["visits"]] == sorted(v["at"] for v in first["visits"])


def test_only_ok_rows_and_latest_wins(conn):
    add_note(conn, "d1")
    add_facts(conn, "d1", payload(author_role="nurse"), model="a", created="2026-02-01T10:00:00+00:00")
    add_facts(conn, "d1", payload(author_role="dietitian"), model="b", created="2026-02-01T11:00:00+00:00")
    add_facts(conn, "d1", status="invalid", model="c", created="2026-02-01T12:00:00+00:00")
    add_note(conn, "d2")
    add_facts(conn, "d2", status="refused")
    rebuild_fact_tables(conn, "twin_a")
    assert [(v["doc_id"], v["role"]) for v in dump(conn, "visits")] == [("d1", "dietitian")]


def test_current_doc_version_preferred_over_newer_stale_row(conn):
    add_note(conn, "d1", version="v2")
    add_facts(conn, "d1", payload(author_role="nurse"), version="v2", created="2026-02-01T10:00:00+00:00")
    add_facts(conn, "d1", payload(author_role="dietitian"), version="v1",
              created="2026-02-02T10:00:00+00:00")
    rebuild_fact_tables(conn, "twin_a")
    assert [v["role"] for v in dump(conn, "visits")] == ["nurse"]


def test_older_version_facts_are_never_used(conn):
    add_note(conn, "d1", version="v2")
    add_facts(conn, "d1", payload(author_role="nurse"), version="v1")
    counts = rebuild_fact_tables(conn, "twin_a")
    assert counts["visits"] == 0 and dump(conn, "visits") == []


def test_amended_note_refused_drops_the_old_weight(conn):
    # v1 said 1,850 g and was extracted; v2 corrects it and its extraction is refused (final).
    add_note(conn, "d1", version="v1")
    add_facts(conn, "d1", version="v1")
    rebuild_fact_tables(conn, "twin_a")
    assert [m["value"] for m in dump(conn, "measurements") if m["kind"] == "weight_g"] == [1850.0]
    amended = NOTE.replace("Weight today 1,850 g", "Weight today 1,580 g (corrected)")
    add_note(conn, "d1", version="v2", text=amended)
    add_facts(conn, "d1", version="v2", status="refused", created="2026-02-02T12:00:00+00:00")
    rebuild_fact_tables(conn, "twin_a")
    assert dump(conn, "measurements") == []
    for table in FACT_DERIVED:
        assert dump(conn, table) == []


def test_changed_text_same_version_skips_quotes_absent_from_current_text(conn):
    add_note(conn, "d1")
    add_facts(conn, "d1")
    changed = NOTE.replace("Weight today 1,850 g", "Weight today 1,580 g")
    add_note(conn, "d1", text=changed)  # same doc_version, volatile Binary text changed
    counts = rebuild_fact_tables(conn, "twin_a")
    assert counts["stale_quote_skipped"] == 1
    assert [m["kind"] for m in dump(conn, "measurements")] == ["head_cm"]
    assert counts["feeds"] == 1 and counts["brady_events"] == 1 and counts["visits"] == 1
    for m in dump(conn, "measurements"):
        assert m["quote"] in changed


def test_notes_without_content_get_no_facts(conn):
    add_note(conn, "d1", status="no_content", text="")
    add_facts(conn, "d1")
    counts = rebuild_fact_tables(conn, "twin_a")
    assert counts["visits"] == 0 and all_tables(conn) == {t: [] for t in (*FACT_DERIVED, "measurements")}


def test_facts_without_a_note_row_are_ignored_and_other_patients_untouched(conn):
    add_facts(conn, "gone")
    add_note(conn, "b1", key="twin_b")
    add_facts(conn, "b1", key="twin_b")
    rebuild_fact_tables(conn, "twin_b")
    before = all_tables(conn)
    rebuild_fact_tables(conn, "twin_a")
    assert all_tables(conn) == before
    assert {v["patient_key"] for v in before["visits"]} == {"twin_b"}


def test_invalid_stored_facts_are_skipped_and_counted(conn):
    add_note(conn, "d1")
    with conn:
        conn.execute(
            "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model, status,"
            " facts_json, created_at) VALUES ('twin_a','d1','v1',?, 'm','ok','{\"x\":1}', 't')",
            (PROMPT_VERSION,),
        )
    counts = rebuild_fact_tables(conn, "twin_a")
    assert counts["invalid_facts"] == 1 and counts["visits"] == 0


def test_note_without_time_skips_measurements_only(conn):
    add_note(conn, "d1", written_at=None)
    add_facts(conn, "d1")
    counts = rebuild_fact_tables(conn, "twin_a")
    assert counts["measurements"] == 0 and counts["skipped_no_time"] == 2
    assert dump(conn, "feeds")[0]["at"] is None


def test_api_measurements_and_raw_tables_never_touched(conn):
    with conn:
        conn.execute(
            "INSERT INTO measurements (patient_key, kind, value, unit, at, source, source_id)"
            " VALUES ('twin_a','weight_g',1900,'g',?,'api','obs1')", (AT,),
        )
        conn.execute("INSERT INTO labs (patient_key, at) VALUES ('twin_a', ?)", (AT,))
        conn.execute("INSERT INTO stay (patient_key, admitted_at) VALUES ('twin_a', ?)", (AT,))
    add_note(conn, "d1")
    add_facts(conn, "d1")
    rebuild_fact_tables(conn, "twin_a")
    rebuild_fact_tables(conn, "twin_a")
    api = dump(conn, "measurements")
    assert [(m["source"], m["value"]) for m in api if m["kind"] == "weight_g"] == [
        ("api", 1900.0), ("note", 1850.0)
    ]
    for table in RAW_DERIVED:
        assert dump(conn, table)


def test_normalize_rebuild_keeps_note_rows(conn):
    add_note(conn, "d1")
    add_facts(conn, "d1")
    rebuild_fact_tables(conn, "twin_a")
    rebuild_normalized(conn, "twin_a")  # empty raw store: clears notes and api rows only
    assert len(dump(conn, "measurements")) == 2
    for table in FACT_DERIVED:
        if table not in ("idfs_scores", "feeding_orders", "intakes", "oral_totals", "care_status"):  # none in this payload
            assert dump(conn, table)


def test_runner_output_feeds_rebuild(tmp_path):
    from notes_fakes import FakeClient, response

    from nicu.extract.runner import pending_notes, run_extraction

    from .samples import NOTE

    conn = connect(tmp_path)
    with conn:
        conn.execute(
            "INSERT INTO notes (patient_key, doc_id, doc_version, written_at, status, text)"
            " VALUES ('twin_a','d1','v1',?, 'ok', ?)", (AT, NOTE),
        )
    client = FakeClient(lambda kw: response(payload=payload()))
    run_extraction(conn, client, "claude-sonnet-5-5", pending_notes(conn, "twin_a", "claude-sonnet-5-5"),
                   max_usd=1.0, now=lambda: T1)
    counts = rebuild_fact_tables(conn, "twin_a")
    assert counts["feeds"] == 1 and counts["measurements"] == 2 and counts["visits"] == 1


def test_quotes_are_stored_without_html_entities(conn):
    add_note(conn, "d1", text="Will qualify for eye exam (<32 weeks), booked.")
    add_facts(conn, "d1", payload(
        feeds=[], measurements=[], brady_events=[], respiratory_support=None,
        events=[{"category": "test_planned", "needs_followup": True,
                 "quote": "Will qualify for eye exam (&lt;32 weeks)"}]))
    rebuild_fact_tables(conn, "twin_a")
    assert [r["quote"] for r in dump(conn, "note_events")] == [
        "Will qualify for eye exam (<32 weeks)"]
