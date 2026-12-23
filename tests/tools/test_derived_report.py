"""derived-report: counts, fixed vocabularies and relative day offsets only. Synthetic data."""

import json
import re
from datetime import UTC, date, datetime

import pytest

from nicu.config import AiConfig, Config, FhirConfig, PatientConfig
from nicu.derive import brady
from nicu.extract.quotes import FAMILIES, REASONS, UNGROUNDED_FIELDS
from nicu.extract.runner import GUARD_KEYS
from nicu.extract.schema import PROMPT_VERSION
from nicu.store.db import connect
from nicu.synthetic.generator import generate_stay
from nicu.synthetic.load import MODEL as SYN_MODEL
from nicu.synthetic.load import load_synthetic
from nicu.tools.derived_report import (
    CHARTING_ROLES,
    REPORT_KEYS,
    TIME_SHAPES,
    build,
    format_report,
    time_shape,
)

TZ = "America/Los_Angeles"
STAY = generate_stay(days=12)
NOW = datetime(2031, 4, 1, 4, 0, tzinfo=UTC)  # 2031-03-31 21:00 local
SENTINEL = "Jane Sentinelperson"
EXPECTED_KEYS = (
    "notes_total", "notes_by_api_role", "visits_by_role", "feeds", "latest_feed",
    "brady_days", "brady_error", "brady_rows", "days_without_brady_rows", "followups_by_source",
    "extraction", "tokens", "usd", "guard_drops", "items_kept", "guard_drop_pct",
    "ungrounded_pct", "duplicates_pct", "written_to_first_seen", "visit_times",
    "reasons", "ungrounded_by_field", "brady_time_shapes", "yield",
    "brady_status_days", "feeding_orders", "intakes", "idfs",
    "brady_day_flags", "followups_hidden", "feeding_card", "undatable_rows",
)


def _cfg(tmp_path, patients=STAY.patients, model=SYN_MODEL):
    return Config(
        fhir=FhirConfig("https://fhir.example.test/R4/", "c", "http://127.0.0.1:1/cb", "s"),
        patients=patients, data_dir=tmp_path, keychain_service="svc-report", timezone=TZ,
        ai=AiConfig(model=model),
    )


@pytest.fixture
def loaded(tmp_path):
    conn = connect(tmp_path)
    load_synthetic(conn, STAY, NOW)
    return conn, _cfg(tmp_path)


def _assert_clean(text: str, conn=None):
    assert SENTINEL not in text and "Sentinelperson" not in text
    assert "Twin " not in text and "-doc-" not in text
    assert not re.search(r"\d{4}-\d{2}", text), "absolute date"
    assert not re.search(r"\d{1,2}:\d{2}", text), "clock time"
    assert "T0" not in text and "T1" not in text and "T2" not in text
    if conn is not None:
        for (body,) in conn.execute("SELECT text FROM notes WHERE text IS NOT NULL"):
            for sentence in re.split(r"(?<=\.)\s+", body):
                if len(sentence) > 15:
                    assert sentence not in text


def test_report_has_fixed_keys_per_patient(loaded):
    conn, cfg = loaded
    report = build(conn, cfg, NOW)
    assert REPORT_KEYS == EXPECTED_KEYS
    assert list(report) == ["twin_a", "twin_b"]
    for r in report.values():
        assert tuple(r) == EXPECTED_KEYS
        assert set(r["guard_drops"]) == set(GUARD_KEYS)


def test_counts_match_the_tables(loaded):
    conn, cfg = loaded
    report = build(conn, cfg, NOW)
    for key, r in report.items():
        n_notes = conn.execute("SELECT count(*) FROM notes WHERE patient_key=?", (key,)).fetchone()[0]
        assert r["notes_total"] == n_notes
        assert sum(r["notes_by_api_role"].values()) == n_notes
        assert sum(r["visits_by_role"].values()) == n_notes
        feeds = conn.execute("SELECT count(*), count(duration_min) FROM feeds"
                             " WHERE patient_key=?", (key,)).fetchone()
        assert r["feeds"]["extracted"] == feeds[0] > 0
        assert r["feeds"]["with_duration"] == feeds[1]
        assert set(r["feeds"]) == {"extracted", "with_volume", "with_duration"}
        n_idfs = conn.execute("SELECT count(*) FROM idfs_scores WHERE patient_key=?", (key,)).fetchone()[0]
        assert r["idfs"] == {"extracted": n_idfs}
        n_int = conn.execute("SELECT count(*) FROM intakes WHERE patient_key=?", (key,)).fetchone()[0]
        assert r["intakes"] == {"extracted": n_int}
        o = conn.execute("SELECT count(*), count(volume_ml), count(duration_min), count(cal_per_oz)"
                         " FROM feeding_orders WHERE patient_key=?", (key,)).fetchone()
        assert r["feeding_orders"] == {"extracted": o[0], "with_volume": o[1],
                                       "with_duration": o[2], "with_cal": o[3]}
        assert list(r["brady_status_days"]) == ["-6", "-5", "-4", "-3", "-2", "-1", "0"]
        for day in r["brady_status_days"].values():
            assert list(day) == ["events", "none_reported", "not_mentioned"]
        assert r["extraction"]["ok"] == n_notes and r["extraction"]["pending"] == 0
        strip = brady.tracker(conn, key, TZ, NOW).strip_7d
        assert list(r["brady_days"]) == ["-6", "-5", "-4", "-3", "-2", "-1", "0"]
        assert list(r["brady_days"].values()) == [v for _, v in strip]
        assert r["brady_error"] is None
        assert sum(r["followups_by_source"].values()) > 0
        assert set(r["followups_by_source"]) == {"lab", "note", "computed"}
        rows = conn.execute("SELECT count(*) FROM brady_events WHERE patient_key=?", (key,)).fetchone()[0]
        assert r["brady_rows"]["total"] == rows
        lf = r["latest_feed"]
        assert lf is not None and lf["day"] in (0, -1) and lf["route"] != "(other)"
        assert r["visit_times"] == {"without_offset": 0, "unparseable": 0, "missing": 0}


def test_pending_counts_against_the_configured_model(loaded, tmp_path):
    conn, _ = loaded
    r = build(conn, _cfg(tmp_path, model="claude-sonnet-5-5"), NOW)["twin_a"]
    assert r["extraction"]["ok"] == 0 and r["extraction"]["pending"] == r["notes_total"]


def test_report_never_prints_note_text_ids_or_dates(loaded):
    conn, cfg = loaded
    with conn:
        conn.execute("UPDATE notes SET text = text || ' ' || ?, type_label=?, api_role_label=?",
                     (SENTINEL, f"Note by {SENTINEL}", f"Smith, {SENTINEL} 2031-03-30"))
        conn.execute("UPDATE feeds SET milk=?, quote=?, route=?", (SENTINEL, SENTINEL, SENTINEL))
        conn.execute("UPDATE brady_status SET status=?, quote=?", (SENTINEL, SENTINEL))
        conn.execute("UPDATE brady_events SET event_date_text=?", (SENTINEL + " 3/14",))
        conn.execute("UPDATE feeding_orders SET milk=?, fortifier=?, quote=?",
                     (SENTINEL, SENTINEL, SENTINEL))
        conn.execute("UPDATE intakes SET quote=?", (SENTINEL,))
        conn.execute("UPDATE idfs_scores SET quote=?", (SENTINEL,))
        conn.execute("UPDATE brady_events SET time_text=?, quote=?, period_text=?",
                     ("2:15 " + SENTINEL, SENTINEL, None))
        conn.execute("UPDATE note_events SET quote=?", (SENTINEL,))
        conn.execute("UPDATE labs SET name=?", (SENTINEL + " 2031-03-30",))
        conn.execute("UPDATE visits SET role=? WHERE rowid IN (SELECT rowid FROM visits LIMIT 2)",
                     (SENTINEL,))
    out = format_report(build(conn, cfg, NOW))
    _assert_clean(out, conn)
    assert "(redacted)" in out and "(other)" in out
    assert "twin_a:" in out and "twin_b:" in out


def _crafted(tmp_path):
    conn = connect(tmp_path)
    cfg = _cfg(tmp_path, patients=(PatientConfig("twin_a", "Twin A", date(2031, 3, 20), 30, 0),),
               model="m")
    return conn, cfg


def _note(conn, doc_id, written_at, first_seen, version="v1"):
    with conn:
        conn.execute(
            "INSERT INTO notes (patient_key, doc_id, doc_version, written_at, status, text,"
            " first_seen) VALUES ('twin_a',?,?,?,'ok','text',?)",
            (doc_id, version, written_at, first_seen),
        )


def _sync(conn, run_id, finished_at, status="ok"):
    with conn:
        conn.execute("INSERT INTO sync_runs (id, trigger, started_at, finished_at, status)"
                     " VALUES (?, 'manual', ?, ?, 'ok')", (run_id, finished_at, finished_at))
        conn.execute("INSERT INTO sync_patient_results VALUES (?, 'twin_a', ?, 0, 0, 0, '[]', NULL)",
                     (run_id, status))


def test_written_to_first_seen_lag_buckets(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _sync(conn, 1, "2031-03-30T10:00:00+00:00")
    _note(conn, "old", "2031-03-29T10:00:00+00:00", "2031-03-30T09:59:00+00:00")  # backfill
    _note(conn, "a", "2031-03-31T10:00:00+00:00", "2031-03-31T10:30:00+00:00")  # <1h
    _note(conn, "b", "2031-03-31T02:00:00+00:00", "2031-03-31T05:00:00+00:00")  # 1-6h
    _note(conn, "c", "2031-03-30T12:00:00+00:00", "2031-03-31T06:00:00+00:00")  # 6-24h
    _note(conn, "d", "2031-03-29T12:00:00+00:00", "2031-03-31T06:00:00+00:00")  # 1-3d
    _note(conn, "e", "2031-03-20T12:00:00+00:00", "2031-03-31T06:00:00+00:00")  # >3d
    _note(conn, "f", "2031-03-31T12:00:00+00:00", "2031-03-31T06:00:00+00:00")  # negative
    _note(conn, "g", None, "2031-03-31T06:00:00+00:00")  # unknown
    lag = build(conn, cfg, NOW)["twin_a"]["written_to_first_seen"]
    assert lag == {"backfill": 1, "negative": 1, "<1h": 1, "1-6h": 1, "6-24h": 1, "1-3d": 1,
                   ">3d": 1, "unknown": 1}


def test_lag_without_a_finished_ok_sync_is_all_backfill(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _sync(conn, 1, "2031-03-30T10:00:00+00:00", status="error")
    _note(conn, "a", "2031-03-31T10:00:00+00:00", "2031-03-31T10:30:00+00:00")
    assert build(conn, cfg, NOW)["twin_a"]["written_to_first_seen"]["backfill"] == 1


def _visit(conn, doc_id, at, role):
    with conn:
        conn.execute("INSERT INTO visits (patient_key, doc_id, at, role) VALUES ('twin_a',?,?,?)",
                     (doc_id, at, role))


def _brady_row(conn, doc_id, count=1, time_text=None, period_text=None):
    with conn:
        conn.execute("INSERT INTO brady_events (patient_key, doc_id, count, time_text, period_text)"
                     " VALUES ('twin_a',?,?,?,?)", (doc_id, count, time_text, period_text))


def test_visit_times_without_offset_are_counted_and_do_not_break_the_report(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _visit(conn, "a", "2031-03-31T10:00:00", "nurse")
    _visit(conn, "b", "not a time", "nurse")
    _visit(conn, "c", None, "nurse")
    _visit(conn, "d", "2031-03-31T10:00:00+00:00", "nurse")
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["visit_times"] == {"without_offset": 1, "unparseable": 1, "missing": 1}
    assert r["brady_error"] == "ValueError" and r["brady_days"] is None
    _assert_clean(format_report({"twin_a": r}))


def test_days_with_notes_but_no_brady_rows_by_charting_role(tmp_path):
    conn, cfg = _crafted(tmp_path)
    # local day -1 (2031-03-30): nurse note with brady rows, physician note without
    _visit(conn, "n1", "2031-03-30T18:00:00+00:00", "nurse")
    _brady_row(conn, "n1", 2, "0215")
    _visit(conn, "p1", "2031-03-30T19:00:00+00:00", "physician_neonatology")
    # local day 0: nurse note without brady rows, therapist note
    _visit(conn, "n2", "2031-03-31T18:00:00+00:00", "nurse")
    _visit(conn, "t1", "2031-03-31T19:00:00+00:00", "occupational_therapy")
    # in the future: ignored
    _visit(conn, "n3", "2031-04-02T18:00:00+00:00", "nurse")
    r = build(conn, cfg, NOW)["twin_a"]
    d = r["days_without_brady_rows"]
    assert d["days_with_notes"] == 2 and d["no_brady_rows"] == 1
    assert d["by_role"]["nurse"] == {"days": 2, "no_brady_rows": 1}
    assert d["by_role"]["physician_neonatology"] == {"days": 1, "no_brady_rows": 1}
    assert d["by_role"]["respiratory_therapy"] == {"days": 0, "no_brady_rows": 0}
    assert set(d["by_role"]) == set(CHARTING_ROLES)
    # task 14b: a note without brady rows is "not stated" unless it reports none
    assert r["brady_days"]["-1"] == 2 and r["brady_days"]["0"] is None
    assert r["brady_rows"] == {"total": 1, "time_not_stated": 0, "time_parsed": 1,
                               "time_unparsed": 0, "period_stated": 0}


def test_brady_row_time_buckets(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _visit(conn, "n1", "2031-03-31T18:00:00+00:00", "nurse")
    _brady_row(conn, "n1", 1, None)
    _brady_row(conn, "n1", 1, "overnight", "overnight")
    _brady_row(conn, "n1", 1, "2:15 AM")
    assert build(conn, cfg, NOW)["twin_a"]["brady_rows"] == {
        "total": 3, "time_not_stated": 1, "time_parsed": 1, "time_unparsed": 1, "period_stated": 1}


def _facts_row(conn, doc_id, status="ok", version="v1", model="m", prompt=PROMPT_VERSION,
               facts=None, guard=None, tokens=(100, 20), usd=0.01, raw=None):
    with conn:
        conn.execute(
            "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model, status,"
            " facts_json, input_tokens, output_tokens, usd, created_at, guard_json, raw_json)"
            " VALUES ('twin_a',?,?,?,?,?,?,?,?,?,'2031-03-31T00:00:00+00:00',?,?)",
            (doc_id, version, prompt, model, status, json.dumps(facts) if facts else None,
             *tokens, usd, json.dumps(guard) if guard is not None else None,
             json.dumps(raw) if raw is not None else None),
        )


FACTS = {
    "author_role": "nurse",
    "feeds": [{"volume_ml": 30, "duration_min": None, "route": "tube", "milk": "mother",
               "quote": "30 ml via tube"}],
    "brady_events": [], "measurements": [], "respiratory_support": None,
    "events": [{"category": "other", "needs_followup": False, "quote": "x y z w"}],
}


def test_extraction_tokens_usd_and_guard_drops(tmp_path):
    conn, cfg = _crafted(tmp_path)
    for d in ("a", "b", "c", "d", "e"):
        _note(conn, d, "2031-03-31T10:00:00+00:00", "2031-03-31T10:30:00+00:00")
    _facts_row(conn, "a", facts=FACTS, guard={**dict.fromkeys(GUARD_KEYS, 0), "feeds": 1,
                                              "events": 1})
    _facts_row(conn, "b", facts=FACTS, guard=None)  # stored before guard counts existed
    _facts_row(conn, "c", status="refused", facts=None)
    _facts_row(conn, "d", status="ok", version="v0", facts=FACTS,
               guard={"feeds": 9})  # older version: not in use
    _facts_row(conn, "e", model="other-model", facts=FACTS)
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["extraction"]["ok"] == 2 and r["extraction"]["refused"] == 1
    assert r["extraction"]["pending"] == 2  # d (new version) and e (other model)
    assert r["tokens"] == {"input": 400, "output": 80}
    assert r["usd"] == pytest.approx(0.04)
    assert r["guard_drops"]["feeds"] == 1 and r["guard_drops"]["events"] == 1
    assert sum(r["guard_drops"].values()) == 2
    assert r["items_kept"] == {"items": 4, "rows_without_guard_counts": 1}
    assert r["guard_drop_pct"] == pytest.approx(100 * 2 / 6, abs=0.1)
    out = format_report(build(conn, cfg, NOW))
    assert "guard drops" in out and "33.3%" in out
    _assert_clean(out)


def test_latest_feed_day_offset_and_fixed_values(tmp_path):
    conn, cfg = _crafted(tmp_path)
    with conn:
        conn.execute("INSERT INTO feeds (patient_key, doc_id, at, volume_ml, duration_min, route,"
                     " milk, quote) VALUES ('twin_a','f1','2031-03-30T18:00:00+00:00',"
                     " 32, 20, 'bottle', 'weird', ?)", (SENTINEL,))
        conn.execute("INSERT INTO idfs_scores (patient_key, doc_id, at, readiness, quality, quote)"
                     " VALUES ('twin_a','i1','2031-03-30T20:00:00+00:00', 2, 3, ?)", (SENTINEL,))
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["latest_feed"] == {"day": -1, "volume_ml": 32.0, "duration_min": 20.0,
                                "route": "bottle", "milk": "(other)", "idfs_stated": True}
    assert r["feeds"] == {"extracted": 1, "with_volume": 1, "with_duration": 1}
    assert r["idfs"] == {"extracted": 1}
    out = format_report({"twin_a": r})
    _assert_clean(out)
    assert "day -1" in out


def test_empty_database_reports_zeros(tmp_path):
    conn, cfg = _crafted(tmp_path)
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["notes_total"] == 0 and r["latest_feed"] is None and r["guard_drop_pct"] is None
    assert list(r["brady_days"].values()) == [None] * 7
    out = format_report({"twin_a": r})
    assert "ns" in out
    _assert_clean(out)


def test_guard_pct_counts_dropped_items_only(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _note(conn, "a", "2031-03-31T10:00:00+00:00", "2031-03-31T10:30:00+00:00")
    # 2 kept items; a field nulled on a kept item and 2 repeats are not dropped items
    _facts_row(conn, "a", facts=FACTS, guard={**dict.fromkeys(GUARD_KEYS, 0),
                                              "ungrounded_fields": 1, "duplicates": 2})
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["guard_drop_pct"] == 0.0
    assert r["ungrounded_pct"] == 50.0  # 1 field per 2 kept items
    assert r["duplicates_pct"] == 100.0  # 2 repeats per 2 kept items
    out = format_report({"twin_a": r})
    assert "item drop rate: 0.0%" in out
    assert "ungrounded_fields per kept item: 50.0%" in out
    _assert_clean(out)


def test_guard_pct_formula_pinned(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _note(conn, "a", "2031-03-31T10:00:00+00:00", "2031-03-31T10:30:00+00:00")
    _facts_row(conn, "a", facts=FACTS, guard={**dict.fromkeys(GUARD_KEYS, 0), "feeds": 1,
                                              "respiratory_support": 1, "other": 1,
                                              "ungrounded_fields": 5})
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["guard_drop_pct"] == pytest.approx(100 * 3 / 5, abs=0.1)  # 3 dropped, 2 kept


@pytest.mark.parametrize(("hours", "bucket"), [
    (0.99, "<1h"), (1, "1-6h"), (5.99, "1-6h"), (6, "6-24h"), (24, "1-3d"), (71.99, "1-3d"),
    (72, ">3d"), (0, "<1h"), (-0.01, "negative"),
])
def test_lag_bucket_edges(tmp_path, hours, bucket):
    from datetime import timedelta

    conn, cfg = _crafted(tmp_path)
    _sync(conn, 1, "2031-03-01T00:00:00+00:00")
    seen = datetime(2031, 3, 31, 12, tzinfo=UTC)
    _note(conn, "a", (seen - timedelta(hours=hours)).isoformat(), seen.isoformat())
    lag = build(conn, cfg, NOW)["twin_a"]["written_to_first_seen"]
    assert lag[bucket] == 1 and sum(lag.values()) == 1


def test_backfill_boundary_is_inclusive(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _sync(conn, 1, "2031-03-30T10:00:00+00:00")
    _note(conn, "at", "2031-03-30T09:00:00+00:00", "2031-03-30T10:00:00+00:00")  # exactly at
    _note(conn, "after", "2031-03-30T09:00:00+00:00", "2031-03-30T10:00:01+00:00")
    lag = build(conn, cfg, NOW)["twin_a"]["written_to_first_seen"]
    assert lag["backfill"] == 1 and lag["1-6h"] == 1


def test_role_day_with_mixed_notes_has_brady_rows(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _visit(conn, "n1", "2031-03-31T15:00:00+00:00", "nurse")
    _brady_row(conn, "n1", 1, "0215")
    _visit(conn, "n2", "2031-03-31T18:00:00+00:00", "nurse")  # same role, same day, no rows
    d = build(conn, cfg, NOW)["twin_a"]["days_without_brady_rows"]
    assert d["by_role"]["nurse"] == {"days": 1, "no_brady_rows": 0}
    assert d["no_brady_rows"] == 0


def test_only_rows_with_events_count_as_brady_rows(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _visit(conn, "n1", "2031-03-31T15:00:00+00:00", "nurse")
    _brady_row(conn, "n1", None)  # NULL count
    _brady_row(conn, "n1", 0)  # "no bradys" restated
    _visit(conn, "n2", "2031-03-30T15:00:00+00:00", "nurse")
    _brady_row(conn, "n2", -1)
    d = build(conn, cfg, NOW)["twin_a"]["days_without_brady_rows"]
    assert d["by_role"]["nurse"] == {"days": 2, "no_brady_rows": 2}
    assert d["no_brady_rows"] == 2


def test_lag_docstring_warns_about_sync_interval():
    from nicu.tools import derived_report

    doc = " ".join(derived_report.__doc__.split())
    assert "sync interval" in doc and "creation" in doc and "signing" in doc


# --- task 13: reasons, time_text shapes, yield ------------------------------------------


@pytest.mark.parametrize(("text", "shape"), [
    ("02:15", "clock_24h_colon"), ("at 23:40", "clock_24h_colon"), ("@ 13:05 hrs", "clock_24h_colon"),
    ("0215", "clock_24h_compact"), ("2315 hrs", "clock_24h_compact"), ("2315", "clock_24h_compact"),
    ("around 0200", "clock_24h_compact"),
    ("2:15 AM", "clock_12h_ampm"), ("2 pm", "clock_12h_ampm"), ("12:15 a.m.", "clock_12h_ampm"),
    ("2:15", "hour_ambiguous_no_ampm"), ("10:30", "hour_ambiguous_no_ampm"),
    ("at 2", "hour_ambiguous_no_ampm"), ("12:15", "hour_ambiguous_no_ampm"),
    ("overnight", "vague_word"), ("this morning", "vague_word"), ("during cares", "vague_word"),
    ("early in the shift", "vague_word"), ("with feeds", "vague_word"), ("at midnight", "vague_word"),
    ("02:15-02:20", "range"), ("between 0200 and 0300", "range"), ("0200 to 0300", "range"),
    ("2-3 am", "range"),
    ("02:15 and 04:40", "multiple_times"), ("02:15, 04:40, 05:00", "multiple_times"),
    ("0215 / 0440", "multiple_times"),
    ("2 hours ago", "relative"), ("30 min ago", "relative"), ("an hour prior to note", "relative"),
    (None, "empty"), ("", "empty"), ("   ", "empty"),
    ("xyz", "other"), ("25:99", "other"), ("q3h", "other"),
])
def test_time_shape_buckets(text, shape):
    assert shape in TIME_SHAPES
    assert time_shape(text) == shape


def test_time_shapes_are_fixed():
    assert TIME_SHAPES == (
        "clock_24h_colon", "clock_24h_compact", "clock_12h_ampm", "hour_ambiguous_no_ampm",
        "vague_word", "range", "multiple_times", "relative", "other", "empty",
    )


def _brady(count, time_text, period_text=None, quote="x y z w"):
    return {"count": count, "time_text": time_text, "period_text": period_text,
            "stimulation": "none", "quote": quote}


def _feed(volume, duration, quote="x y z w"):
    return {"volume_ml": volume, "duration_min": duration, "route": "tube", "milk": "mother",
            "quote": quote}


def _facts(feeds=(), brady_rows=(), measurements=(), **v2):
    return {"author_role": "nurse", "feeds": list(feeds), "brady_events": list(brady_rows),
            "measurements": list(measurements), "respiratory_support": None, "events": [], **v2}


def _weight(v):
    return {"kind": "weight_g", "value": v, "quote": "x y z w"}


def _reason_guard(**fam_counts):
    reasons = {fam: dict.fromkeys(REASONS, 0) for fam in FAMILIES}
    for key, n in fam_counts.items():
        fam, reason = key.split("__")
        reasons[fam][reason] = n
    return {**dict.fromkeys(GUARD_KEYS, 0), "reasons": reasons,
            "ungrounded_by_field": {"route": 1, "time_text": 2, "period_text": 0}}


def test_reasons_section_sums_guard_json(tmp_path):
    conn, cfg = _crafted(tmp_path)
    for d in ("a", "b", "c"):
        _note(conn, d, "2031-03-31T10:00:00+00:00", "2031-03-31T10:30:00+00:00")
    _facts_row(conn, "a", facts=FACTS, guard=_reason_guard(measurements__unit_missing=2,
                                                           feeds__number_not_in_quote=1))
    _facts_row(conn, "b", facts=FACTS, guard=_reason_guard(measurements__unit_missing=1,
                                                           brady__count_mismatch=4))
    _facts_row(conn, "c", facts=FACTS, guard={"feeds": 1})  # stored before reasons existed
    _visit(conn, "a", "2031-03-31T10:00:00+00:00", "nurse")
    _brady_row(conn, "a", 1, "0215", "past 7 days")  # kept, excluded by the tracker
    _brady_row(conn, "a", 1, "0215", "overnight")
    r = build(conn, cfg, NOW)["twin_a"]
    reasons = r["reasons"]
    assert reasons["rows"] == {"with_reasons": 2, "without_reasons": 1}
    assert list(reasons["by_family"]) == list(FAMILIES)
    assert all(list(v) == list(REASONS) for v in reasons["by_family"].values())
    assert reasons["by_family"]["measurements"]["unit_missing"] == 3
    assert reasons["by_family"]["feeds"]["number_not_in_quote"] == 1
    assert reasons["by_family"]["brady"]["count_mismatch"] == 4
    assert reasons["by_family"]["brady"]["period_out_of_scope"] == 1
    assert r["ungrounded_by_field"] == {"time_text": 4, "event_date_text": 0, "period_text": 0,
                                        "route": 2, "count": 0, "due_text": 0, "date_text": 0}
    assert list(r["ungrounded_by_field"]) == list(UNGROUNDED_FIELDS)
    out = format_report({"twin_a": r})
    assert "guard drop reasons" in out and "unit_missing=3" in out
    assert "ungrounded fields: time_text=4, event_date_text=0, period_text=0, route=2, count=0" in out
    _assert_clean(out)


def test_time_shapes_from_kept_rows_and_raw(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _note(conn, "a", "2031-03-31T10:00:00+00:00", "2031-03-31T10:30:00+00:00")
    _visit(conn, "a", "2031-03-31T10:00:00+00:00", "nurse")
    _brady_row(conn, "a", 1, "0215")
    _brady_row(conn, "a", 1, "2315")
    _brady_row(conn, "a", 1, None)
    raw = _facts(brady_rows=[_brady(1, "0215"), _brady(1, "2315"), _brady(1, "2:15"),
                             _brady(1, "overnight"), _brady(1, None)])
    _facts_row(conn, "a", facts=_facts(), raw=raw)
    s = build(conn, cfg, NOW)["twin_a"]["brady_time_shapes"]
    assert list(s["kept"]) == list(TIME_SHAPES)
    assert s["kept"]["clock_24h_compact"] == 2 and s["kept"]["empty"] == 1
    assert s["kept_parsed"]["clock_24h_compact"] == 1 and sum(s["kept_parsed"].values()) == 1
    assert s["raw"]["clock_24h_compact"] == 2 and s["raw"]["hour_ambiguous_no_ampm"] == 1
    assert s["raw"]["vague_word"] == 1 and s["raw"]["empty"] == 1
    assert sum(s["raw_parsed"].values()) == 1
    out = format_report(build(conn, cfg, NOW))
    assert "brady time_text shapes (kept rows): " in out
    assert "brady time_text shapes (pre-guard): " in out
    _assert_clean(out)


def test_yield_from_raw_and_kept(tmp_path):
    conn, cfg = _crafted(tmp_path)
    for d in ("a", "b", "c"):
        _note(conn, d, "2031-03-31T10:00:00+00:00", "2031-03-31T10:30:00+00:00")
    idfs = {"readiness": 2, "quality": 3, "quote": "x y z w"}
    order = {"cal_per_oz": 24, "milk": "mother", "fortifier": "hmf", "route": "tube",
             "volume_ml_per_feed": None, "duration_min": None, "ml_per_kg_day": None,
             "interval_hours": None, "quote": "x y z w"}
    intake = {"total_ml_24h": 300, "ml_per_kg_24h": None, "quote": "x y z w"}
    raw_a = _facts(feeds=[_feed(24, 25), _feed(30, None), _feed(None, 20)],
                   measurements=[_weight(1850), _weight(1900)], idfs=[idfs, idfs],
                   feeding_order=order, intakes=[intake], brady_status="none_reported")
    kept_a = _facts(feeds=[_feed(24, None)], measurements=[_weight(1850)], idfs=[idfs])
    raw_b = _facts(measurements=[_weight(2000)])
    _facts_row(conn, "a", facts=kept_a, raw=raw_a)
    _facts_row(conn, "b", facts=_facts(), raw=raw_b)
    _facts_row(conn, "c", facts=_facts(feeds=[_feed(10, 10)]))  # no raw: not compared
    y = build(conn, cfg, NOW)["twin_a"]["yield"]
    assert y == {
        "rows_with_raw": 2,
        "notes_with_weight": {"raw": 2, "kept": 1},
        "measurement_items": {"raw": 3, "kept": 1},
        "feed_items": {"raw": 3, "kept": 1},
        "feeds_with_volume": {"raw": 2, "kept": 1},
        "feeds_with_duration": {"raw": 2, "kept": 0},
        "idfs_items": {"raw": 2, "kept": 1},
        "feeding_orders": {"raw": 1, "kept": 0},
        "intake_items": {"raw": 1, "kept": 0},
        "brady_none_reported": {"raw": 1, "kept": 0},
    }
    out = format_report({"twin_a": build(conn, cfg, NOW)["twin_a"]})
    assert "weight notes 2->1" in out and "feeds 3->1" in out
    _assert_clean(out)


def test_yield_and_raw_shapes_are_na_without_raw(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _note(conn, "a", "2031-03-31T10:00:00+00:00", "2031-03-31T10:30:00+00:00")
    _facts_row(conn, "a", facts=FACTS, guard={"feeds": 1})
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["yield"] is None
    assert r["brady_time_shapes"]["raw"] is None and r["brady_time_shapes"]["raw_parsed"] is None
    assert r["reasons"]["rows"] == {"with_reasons": 0, "without_reasons": 1}
    out = format_report({"twin_a": r})
    assert "yield (pre-guard -> kept): n/a" in out
    assert "brady time_text shapes (pre-guard): n/a" in out
    _assert_clean(out)


def test_new_sections_never_print_text(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _note(conn, "a", "2031-03-31T10:00:00+00:00", "2031-03-31T10:30:00+00:00")
    _visit(conn, "a", "2031-03-31T10:00:00+00:00", "nurse")
    _brady_row(conn, "a", 1, f"02:15 {SENTINEL}", f"{SENTINEL} 2031-03-30")
    evil = f"{SENTINEL} 02:15 2031-03-30"
    raw = _facts(feeds=[_feed(24, 25, quote=evil)],
                 brady_rows=[_brady(1, evil, evil, evil), _brady(1, "04:40")],
                 measurements=[{"kind": "weight_g", "value": 1850, "quote": evil}])
    guard = _reason_guard(feeds__quote_not_in_note=1)
    guard["reasons"][SENTINEL] = {"quote_not_in_note": 5}  # unexpected family: ignored
    guard["reasons"]["feeds"][SENTINEL] = 7  # unexpected reason: ignored
    guard["ungrounded_by_field"][SENTINEL] = 3
    _facts_row(conn, "a", facts=_facts(), raw=raw, guard=guard)
    r = build(conn, cfg, NOW)["twin_a"]
    assert list(r["reasons"]["by_family"]) == list(FAMILIES)
    assert list(r["reasons"]["by_family"]["feeds"]) == list(REASONS)
    assert list(r["ungrounded_by_field"]) == list(UNGROUNDED_FIELDS)
    out = format_report({"twin_a": r})
    _assert_clean(out)
    assert "02:15" not in out and "04:40" not in out


def _status(conn, doc_id, at, status, quote=SENTINEL):
    with conn:
        conn.execute("INSERT INTO brady_status (patient_key, doc_id, at, status, quote)"
                     " VALUES ('twin_a',?,?,?,?)", (doc_id, at, status, quote))


def test_brady_status_counts_per_local_day(tmp_path):
    conn, cfg = _crafted(tmp_path)  # NOW = 2031-03-31 21:00 local
    _status(conn, "a", "2031-03-31T10:00:00+00:00", "events")  # 03:00 local, day 0
    _status(conn, "b", "2031-03-31T06:00:00+00:00", "none_reported")  # 23:00 local, day -1
    _status(conn, "c", "2031-03-31T20:00:00+00:00", "not_mentioned")  # day 0
    _status(conn, "d", "2031-03-31T21:00:00+00:00", "not_mentioned")
    _status(conn, "e", "2031-03-24T20:00:00+00:00", "events")  # 7 days ago: outside
    _status(conn, "f", "2031-04-01T05:00:00+00:00", "events")  # after now: ignored
    _status(conn, "g", None, "events")  # no time: ignored
    _status(conn, "h", "2031-03-31T20:00:00+00:00", SENTINEL)  # unknown value: ignored
    r = build(conn, cfg, NOW)["twin_a"]
    days = r["brady_status_days"]
    assert days["0"] == {"events": 1, "none_reported": 0, "not_mentioned": 2}
    assert days["-1"] == {"events": 0, "none_reported": 1, "not_mentioned": 0}
    assert sum(sum(d.values()) for d in days.values()) == 4
    out = format_report({"twin_a": r})
    assert "brady status per day (events/none_reported/not_mentioned): " in out
    assert "0=1/0/2" in out and "-1=0/1/0" in out
    _assert_clean(out)


def test_orders_intakes_and_idfs_counts(tmp_path):
    conn, cfg = _crafted(tmp_path)
    with conn:
        conn.execute("INSERT INTO feeding_orders (patient_key, doc_id, at, cal_per_oz, milk,"
                     " fortifier, route, volume_ml, duration_min, quote) VALUES"
                     " ('twin_a','o1',NULL,24,'mother','hmf','tube',32,60,?),"
                     " ('twin_a','o2',NULL,NULL,'donor','none','tube',NULL,90,?)", (SENTINEL, SENTINEL))
        conn.execute("INSERT INTO intakes (patient_key, doc_id, at, total_ml, ml_per_kg, quote)"
                     " VALUES ('twin_a','i1',NULL,256,168.4,?)", (SENTINEL,))
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["feeding_orders"] == {"extracted": 2, "with_volume": 1, "with_duration": 2,
                                   "with_cal": 1}
    assert r["intakes"] == {"extracted": 1} and r["idfs"] == {"extracted": 0}
    out = format_report({"twin_a": r})
    assert "feeding orders: extracted=2, with_volume=1, with_duration=2, with_cal=1" in out
    assert "intakes: extracted=1" in out and "idfs: extracted=0" in out
    _assert_clean(out)


# --- task 14b: day flags, follow-up visibility, feeding card ----------------------


def test_brady_day_flags_tokens(tmp_path):
    conn, cfg = _crafted(tmp_path)  # NOW = 2031-03-31 21:00 local
    _visit(conn, "a", "2031-03-31T18:00:00+00:00", "nurse")  # day 0: count
    _brady_row(conn, "a", 2)
    _visit(conn, "b", "2031-03-30T18:00:00+00:00", "nurse")  # day -1: none reported
    _status(conn, "b", "2031-03-30T18:00:00+00:00", "none_reported")
    _visit(conn, "c", "2031-03-29T18:00:00+00:00", "physician_neonatology")  # day -2: some
    with conn:
        conn.execute("INSERT INTO brady_events (patient_key, doc_id, count, count_stated)"
                     " VALUES ('twin_a','c',NULL,0)")
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["brady_day_flags"] == {"-6": "ns", "-5": "ns", "-4": "ns", "-3": "ns",
                                    "-2": "some", "-1": "none", "0": "count"}
    assert r["brady_days"]["-1"] == 0 and r["brady_days"]["-2"] is None
    out = format_report({"twin_a": r})
    assert "brady day flags: -6=ns -5=ns -4=ns -3=ns -2=some -1=none 0=count" in out
    _assert_clean(out)


def test_brady_day_flags_none_partial_token(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _visit(conn, "a", "2031-03-31T18:00:00+00:00", "nurse")
    _status(conn, "a", "2031-03-31T18:00:00+00:00", "none_reported", "No A/B/D's on day shift")
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["brady_day_flags"]["0"] == "none_partial"
    assert r["brady_days"]["0"] is None
    out = format_report({"twin_a": r})
    assert "0=none_partial" in out
    _assert_clean(out)


def test_brady_day_flags_none_when_tracker_fails(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _visit(conn, "a", "2031-03-31T10:00:00", "nurse")  # naive: tracker raises
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["brady_day_flags"] is None
    assert "brady day flags: unavailable" in format_report({"twin_a": r})


def _event(conn, doc_id, at, quote, category="test_planned"):
    with conn:
        conn.execute("INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup,"
                     " quote) VALUES ('twin_a',?,?,?,1,?)", (doc_id, at, category, quote))


def _lab(conn, rid, at, flag="H"):
    with conn:
        conn.execute("INSERT INTO labs (patient_key, resource_id, code, name, flag, at)"
                     " VALUES ('twin_a',?,'c',?,?,?)", (rid, SENTINEL, flag, at))


def test_followups_after_dedupe_and_hidden_counts(tmp_path):
    conn, cfg = _crafted(tmp_path)
    for i, day in enumerate(("2031-03-29", "2031-03-30", "2031-03-31")):
        _event(conn, f"d{i}", f"{day}T18:00:00+00:00", f"Eye exam 4/9 {SENTINEL}")  # copy-forward
    _event(conn, "old", "2031-03-20T18:00:00+00:00", f"dropped plan {SENTINEL}")
    _lab(conn, "r1", "2031-03-31T18:00:00+00:00")
    _lab(conn, "r2", "2031-03-31T19:00:00+00:00")
    _lab(conn, "r3", "2031-03-20T18:00:00+00:00")
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["followups_by_source"] == {"lab": 2, "note": 2, "computed": 0}
    assert r["followups_hidden"] == {"lab": 1, "note": 1, "computed": 0}
    out = format_report({"twin_a": r})
    assert "follow-ups hidden by the 3-day rules: lab=1, note=1, computed=0" in out
    _assert_clean(out)


def test_feeding_card_presence(tmp_path):
    conn, cfg = _crafted(tmp_path)
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["feeding_card"] == {"order": False, "volume": False, "idfs": False,
                                 "intake": False}
    with conn:
        conn.execute("INSERT INTO feeding_orders (patient_key, doc_id, at, cal_per_oz, milk,"
                     " quote) VALUES ('twin_a','m1','2031-03-31T10:00:00+00:00',24,?,?)",
                     (SENTINEL, SENTINEL))
        conn.execute("INSERT INTO intakes (patient_key, doc_id, at, total_ml, ml_per_kg, quote)"
                     " VALUES ('twin_a','m1','2031-03-31T10:00:00+00:00',192,140.5,?)",
                     (SENTINEL,))
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["feeding_card"] == {"order": True, "volume": False, "idfs": False,
                                 "intake": True}
    with conn:
        conn.execute("INSERT INTO feeding_orders (patient_key, doc_id, at, volume_ml, quote)"
                     " VALUES ('twin_a','m2','2031-03-31T11:00:00+00:00',24,'q')")
        conn.execute("INSERT INTO idfs_scores (patient_key, doc_id, at, readiness, quality, quote)"
                     " VALUES ('twin_a','n1','2031-03-31T11:00:00+00:00',2,3,'q')")
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["feeding_card"] == {"order": True, "volume": True, "idfs": True, "intake": True}
    out = format_report({"twin_a": r})
    assert "feeding card present: order=yes, volume=yes, idfs=yes, intake=yes" in out
    _assert_clean(out)


def test_synthetic_report_has_v2_sections(loaded):
    conn, cfg = loaded
    for r in build(conn, cfg, NOW).values():
        assert set(r["brady_day_flags"].values()) <= {"count", "some", "none", "none_partial", "ns"}
        assert r["feeding_card"] == {"order": True, "volume": True, "idfs": True,
                                     "intake": True}
        assert set(r["followups_hidden"]) == {"lab", "note", "computed"}


def test_undatable_rows_counter(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _visit(conn, "a", "2031-03-31T18:00:00+00:00", "physician_neonatology")
    with conn:
        for text in (f"{SENTINEL} someday", "1/01", "3/30"):  # unparseable, > 60 days, fine
            conn.execute("INSERT INTO brady_events (patient_key, doc_id, count, event_date_text)"
                         " VALUES ('twin_a','a',1,?)", (text,))
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["undatable_rows"] == 2
    out = format_report({"twin_a": r})
    assert "brady rows with an unusable date: 2" in out
    _assert_clean(out)


def test_undatable_rows_none_when_tracker_fails(tmp_path):
    conn, cfg = _crafted(tmp_path)
    _visit(conn, "a", "2031-03-31T10:00:00", "nurse")
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["undatable_rows"] is None
    assert "brady rows with an unusable date: n/a" in format_report({"twin_a": r})
