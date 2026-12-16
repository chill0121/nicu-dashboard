"""derived-report: counts, fixed vocabularies and relative day offsets only. Synthetic data."""

import json
import re
from datetime import UTC, date, datetime

import pytest

from nicu.config import AiConfig, Config, FhirConfig, PatientConfig
from nicu.derive import brady
from nicu.extract.runner import GUARD_KEYS
from nicu.extract.schema import PROMPT_VERSION
from nicu.store.db import connect
from nicu.synthetic.generator import generate_stay
from nicu.synthetic.load import MODEL as SYN_MODEL
from nicu.synthetic.load import load_synthetic
from nicu.tools.derived_report import REPORT_KEYS, build, format_report

TZ = "America/Los_Angeles"
STAY = generate_stay(days=12)
NOW = datetime(2031, 4, 1, 4, 0, tzinfo=UTC)  # 2031-03-31 21:00 local
SENTINEL = "Jane Sentinelperson"
EXPECTED_KEYS = (
    "notes_total", "notes_by_api_role", "visits_by_role", "feeds", "latest_feed",
    "brady_days", "brady_error", "brady_rows", "days_without_brady_rows", "followups_by_source",
    "extraction", "tokens", "usd", "guard_drops", "items_kept", "guard_drop_pct",
    "ungrounded_pct", "duplicates_pct", "written_to_first_seen", "visit_times",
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
        feeds = conn.execute("SELECT count(*), count(duration_min), count(idfs_text) FROM feeds"
                             " WHERE patient_key=?", (key,)).fetchone()
        assert r["feeds"]["extracted"] == feeds[0] > 0
        assert r["feeds"]["with_duration"] == feeds[1]
        assert r["feeds"]["idfs_present"] == feeds[2]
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
        conn.execute("UPDATE feeds SET idfs_text=?, quote=?, route=?", (SENTINEL, SENTINEL, SENTINEL))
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
    assert set(d["by_role"]) == set(brady.CHARTING_ROLES)
    assert r["brady_days"]["-1"] == 2 and r["brady_days"]["0"] == 0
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
               facts=None, guard=None, tokens=(100, 20), usd=0.01):
    with conn:
        conn.execute(
            "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model, status,"
            " facts_json, input_tokens, output_tokens, usd, created_at, guard_json)"
            " VALUES ('twin_a',?,?,?,?,?,?,?,?,?,'2031-03-31T00:00:00+00:00',?)",
            (doc_id, version, prompt, model, status, json.dumps(facts) if facts else None,
             *tokens, usd, json.dumps(guard) if guard is not None else None),
        )


FACTS = {
    "author_role": "nurse",
    "feeds": [{"volume_ml": 30, "duration_min": None, "route": "tube", "milk": "mother",
               "idfs_text": None, "quote": "30 ml via tube"}],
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
                     " milk, idfs_text, quote) VALUES ('twin_a','f1','2031-03-30T18:00:00+00:00',"
                     " 32, 20, 'bottle', 'weird', ?, ?)", (SENTINEL, SENTINEL))
    r = build(conn, cfg, NOW)["twin_a"]
    assert r["latest_feed"] == {"day": -1, "volume_ml": 32.0, "duration_min": 20.0,
                                "route": "bottle", "milk": "(other)", "idfs_stated": True}
    assert r["feeds"] == {"extracted": 1, "with_volume": 1, "with_duration": 1, "idfs_present": 1}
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
