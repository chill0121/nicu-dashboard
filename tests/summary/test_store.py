import json

from nicu.store.db import FACT_DERIVED, RAW_DERIVED, SCHEMA
from nicu.summary import store
from nicu.summary.store import SummaryRow

from .helpers import make_db

BODY = json.dumps({"progress": [{"text": "ok", "refs": ["wt:1"]}], "concerns": [],
                   "goals": [], "questions_for_team": []})


def row(day, status="ok", key="a", body=BODY, created="2026-12-10T00:00:00+00:00", **kw):
    return SummaryRow(patient_key=key, local_date=day, model="m", prompt_version="summary-v1",
                      status=status, summary_json=body if status == "ok" else None,
                      through_note_at=kw.get("through"), input_tokens=1, output_tokens=2,
                      usd=0.01, created_at=created, attempts=kw.get("attempts", 1))


def test_save_and_latest_ignore_non_ok(tmp_path):
    conn = make_db(tmp_path)
    assert store.latest(conn, "a") is None
    store.save(conn, row("2026-12-08"))
    for i, st in enumerate(("refused", "truncated", "invalid", "api_error")):
        store.save(conn, row(f"2026-12-{9 + i:02d}", status=st))
    got = store.latest(conn, "a")
    assert got.local_date == "2026-12-08" and got.status == "ok"
    assert got.facts.progress[0].refs == ["wt:1"]


def test_latest_is_newest_ok_and_per_patient(tmp_path):
    conn = make_db(tmp_path)
    store.save(conn, row("2026-12-08"))
    store.save(conn, row("2026-12-09"))
    store.save(conn, row("2026-12-10", key="b"))
    assert store.latest(conn, "a").local_date == "2026-12-09"
    assert store.latest(conn, "b").local_date == "2026-12-10"


def test_save_replaces_same_day_and_today_row_any_status(tmp_path):
    conn = make_db(tmp_path)
    store.save(conn, row("2026-12-10", status="invalid"))
    assert store.today_row(conn, "a", "2026-12-10").status == "invalid"
    store.save(conn, row("2026-12-10", attempts=2))
    assert conn.execute("SELECT count(*) FROM summaries").fetchone()[0] == 1
    assert store.today_row(conn, "a", "2026-12-10").status == "ok"
    assert store.today_row(conn, "a", "2026-12-10").attempts == 2
    assert store.today_row(conn, "b", "2026-12-10") is None


def test_corrupt_ok_row_is_skipped(tmp_path):
    conn = make_db(tmp_path)
    store.save(conn, row("2026-12-08"))
    store.save(conn, row("2026-12-09", body="{broken"))
    assert store.latest(conn, "a").local_date == "2026-12-08"


def test_summaries_is_persistent_and_in_schema(tmp_path):
    assert "summaries" in SCHEMA
    assert "summaries" not in RAW_DERIVED + FACT_DERIVED
    conn = make_db(tmp_path)
    store.save(conn, row("2026-12-08"))
    from nicu.extract.facts import rebuild_fact_tables
    from nicu.normalize import rebuild_normalized
    rebuild_normalized(conn, "a")
    rebuild_fact_tables(conn, "a")
    assert store.latest(conn, "a") is not None
