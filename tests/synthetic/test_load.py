from datetime import UTC, datetime

import pytest

from nicu import cli
from nicu.config import DEFAULT_DATA_DIR
from nicu.derive import followups
from nicu.derive.timeutil import local_day
from nicu.store.db import connect
from nicu.synthetic.generator import FAKE_END_DATE, generate_stay
from nicu.synthetic.load import load_synthetic

TZ = "America/Los_Angeles"
NOW = datetime(FAKE_END_DATE.year, FAKE_END_DATE.month, FAKE_END_DATE.day, 23, 0, tzinfo=UTC)


@pytest.fixture
def loaded(tmp_path):
    conn = connect(tmp_path)
    stay = generate_stay()
    counts = load_synthetic(conn, stay, NOW)
    return conn, stay, counts


def _n(conn, table, key=None, extra=""):
    q = f"SELECT count(*) FROM {table}" + (" WHERE patient_key=?" if key else "") + extra
    return conn.execute(q, (key,) if key else ()).fetchone()[0]


def test_tables_populated_for_both_patients(loaded):
    conn, stay, _ = loaded
    for key in ("twin_a", "twin_b"):
        for table in ("labs", "notes", "stay", "feeds", "brady_events", "visits"):
            assert _n(conn, table, key) > 0, (key, table)
        for source in ("api", "note"):
            assert conn.execute(
                "SELECT count(*) FROM measurements WHERE patient_key=? AND source=?", (key, source)
            ).fetchone()[0] > 0
    assert _n(conn, "notes", extra="") == sum(
        1 for rs in stay.resources.values() for r in rs if r["resourceType"] == "DocumentReference"
    )


def test_facts_stored_as_synthetic_ok_with_zero_cost(loaded):
    conn, _, _ = loaded
    rows = conn.execute("SELECT DISTINCT status, model, usd FROM note_facts").fetchall()
    assert [tuple(r) for r in rows] == [("ok", "synthetic", 0)]
    assert _n(conn, "note_facts") == _n(conn, "notes")


def test_fact_rebuild_reports_no_stale_quotes(loaded):
    _, _, counts = loaded
    assert counts["stale_quote_skipped"] == 0
    assert counts["invalid_facts"] == 0


def test_reload_is_idempotent(loaded):
    conn, stay, _ = loaded
    before = {t: _n(conn, t) for t in ("notes", "feeds", "brady_events", "measurements", "note_facts")}
    load_synthetic(conn, stay, NOW)
    assert before == {t: _n(conn, t) for t in before}


def test_brady_not_stated_day_and_no_events_day(loaded):
    conn, _, _ = loaded
    days = {}
    for r in conn.execute("SELECT doc_id, at, role FROM visits WHERE patient_key='twin_a'"):
        days.setdefault(local_day(r["at"], TZ), []).append((r["doc_id"], r["role"]))
    # Dated rows are copy-forward lines naming an earlier event day (task 14b), so only
    # undated rows say something about the note's own day.
    brady_docs = {r[0] for r in conn.execute(
        "SELECT doc_id FROM brady_events WHERE patient_key='twin_a' AND event_date_text IS NULL")}
    only_noncharting = [
        d for d, items in days.items()
        if all(role not in ("physician_neonatology", "nurse") for _, role in items)
    ]
    assert len(only_noncharting) == 1
    assert not any(doc in brady_docs for doc, _ in days[only_noncharting[0]])
    no_events = [
        d for d, items in days.items()
        if any(role == "nurse" for _, role in items) and not any(doc in brady_docs for doc, _ in items)
    ]
    assert no_events
    dated = conn.execute(
        "SELECT b.event_date_text, v.at FROM brady_events b JOIN visits v USING (patient_key, doc_id)"
        " WHERE b.patient_key='twin_a' AND b.event_date_text IS NOT NULL"
    ).fetchall()
    own_day = [text == f"{local_day(at, TZ).month}/{local_day(at, TZ).day}" for text, at in dated]
    assert any(own_day) and not all(own_day)  # copied forward into later days' notes


def test_derive_followups_cover_lab_note_and_weight(loaded):
    conn, _, _ = loaded
    items = followups.compute(conn, "twin_a", TZ, NOW)
    assert {i.source for i in items} == {"lab", "note", "computed"}


def test_cli_writes_db_under_data_dir(tmp_path, capsys):
    target = tmp_path / "synthetic-data"
    assert cli.main(["synthetic", "load", "--data-dir", str(target), "--seed", "2", "--days", "6"]) == 0
    conn = connect(target)
    assert _n(conn, "notes") > 0
    out = capsys.readouterr().out
    assert "notes" in out


def test_cli_does_not_read_config(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("config must not be read")

    monkeypatch.setattr(cli, "load_config", boom)
    assert cli.main(["synthetic", "load", "--data-dir", str(tmp_path / "d"), "--days", "3"]) == 0


def test_cli_refuses_real_default_dir(tmp_path, monkeypatch, capsys):
    real = tmp_path / "real"
    monkeypatch.setattr(cli, "DEFAULT_DATA_DIR", real)
    for arg in (real, tmp_path / "x" / ".." / "real"):
        assert cli.main(["synthetic", "load", "--data-dir", str(arg)]) == 2
    assert not real.exists()
    assert "refus" in capsys.readouterr().out.lower()


def test_cli_refuses_symlink_to_real_dir(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setattr(cli, "DEFAULT_DATA_DIR", real)
    assert cli.main(["synthetic", "load", "--data-dir", str(link)]) == 2
    assert not (real / "nicu.db").exists()


def test_cli_refuses_real_default_by_constant():
    assert cli._is_real_data_dir(DEFAULT_DATA_DIR)
    assert cli._is_real_data_dir(DEFAULT_DATA_DIR / "sub")


def test_load_records_one_successful_sync_run(loaded):
    conn, stay, _ = loaded
    rows = conn.execute("SELECT status, finished_at FROM sync_runs").fetchall()
    assert len(rows) == 1 and rows[0]["status"] == "ok" and rows[0]["finished_at"]
    assert _n(conn, "sync_patient_results") == len(stay.resources)


def test_reload_adds_a_run_but_status_stays_ok(loaded):
    conn, stay, _ = loaded
    load_synthetic(conn, stay, NOW)
    assert _n(conn, "sync_runs", extra=" WHERE status='ok'") == 2
