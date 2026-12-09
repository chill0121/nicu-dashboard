from datetime import UTC, datetime

from nicu.store.db import connect
from nicu.store.runs import PatientResult, finish_run, record_patient_result, start_run

T0 = datetime(2026, 1, 2, tzinfo=UTC)


def run_with(conn, *statuses):
    run_id = start_run(conn, "manual", T0)
    for i, s in enumerate(statuses):
        record_patient_result(conn, run_id, f"p{i}", PatientResult(status=s))
    return run_id, finish_run(conn, run_id, T0)


def test_run_status_ok_partial_failed(tmp_path):
    conn = connect(tmp_path)
    assert run_with(conn, "ok", "ok")[1] == "ok"
    assert run_with(conn, "ok", "auth_expired")[1] == "partial"
    run_id, status = run_with(conn, "error", "auth_expired")
    assert status == "failed"
    stored = conn.execute("SELECT status FROM sync_runs WHERE id=?", (run_id,)).fetchone()
    assert stored["status"] == "failed"


def test_error_field_stores_only_what_is_given(tmp_path):
    conn = connect(tmp_path)
    run_id = start_run(conn, "manual", T0)
    res = PatientResult(status="error", error="HTTPStatusError", unavailable=("Observation",))
    record_patient_result(conn, run_id, "twin_a", res)
    row = conn.execute("SELECT * FROM sync_patient_results").fetchone()
    assert row["error"] == "HTTPStatusError"
    assert row["unavailable_json"] == '["Observation"]'


def test_run_with_no_patient_results_is_failed(tmp_path):
    conn = connect(tmp_path)
    assert run_with(conn)[1] == "failed"
