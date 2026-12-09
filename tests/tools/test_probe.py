from datetime import UTC, date, datetime, timedelta

from nicu.config import Config, FhirConfig, PatientConfig
from nicu.secrets import TokenSet, TokenStore
from nicu.store.db import connect
from nicu.store.raw import upsert_raw
from nicu.store.runs import PatientResult, finish_run, record_patient_result, start_run
from nicu.tools.probe import build_probe, format_probe

T1 = datetime(2026, 2, 1, 12, tzinfo=UTC)
T2 = datetime(2026, 2, 3, 12, tzinfo=UTC)
NOW = datetime(2026, 2, 4, 12, tzinfo=UTC)
ACCESS, REFRESH = "ACCESS-SECRET-111", "REFRESH-SECRET-222"


def _cfg(tmp_path):
    return Config(
        fhir=FhirConfig("https://x.test/", "c", "http://127.0.0.1/cb", "openid"),
        patients=(
            PatientConfig("twin_a", "Labelled Baby", date(2026, 1, 1), 30, 0),
            PatientConfig("twin_b", "Other Label", date(2026, 1, 1), 30, 0),
        ),
        data_dir=tmp_path,
        keychain_service="svc-probe",
    )


def _note(rid, when, display="Progress Note", ctype="text/html"):
    return {
        "resourceType": "DocumentReference",
        "id": rid,
        "date": when.isoformat() if when else None,
        "type": {"coding": [{"display": display}]},
        "content": [{"attachment": {"contentType": ctype}}],
    }


def _run(conn, at, status="ok", unavailable=()):
    rid = start_run(conn, "manual", at)
    record_patient_result(
        conn, rid, "twin_a", PatientResult(status=status, unavailable=unavailable)
    )
    finish_run(conn, rid, at + timedelta(minutes=5))
    return rid


def _seed(conn):
    _run(conn, T1)
    upsert_raw(conn, "twin_a", _note("n1", T1 - timedelta(hours=50)), T1)
    upsert_raw(conn, "twin_a", _note("n2", T1 - timedelta(hours=60), "Consult"), T1)
    upsert_raw(conn, "twin_a", {"resourceType": "Patient", "id": "p"}, T1)
    _run(conn, T2, unavailable=("Observation",))
    seen = T2 + timedelta(minutes=1)
    upsert_raw(conn, "twin_a", _note("n3", seen - timedelta(hours=10), ctype="text/plain"), seen)
    # a changed version of an old note must not count as a newly released note
    upsert_raw(conn, "twin_a", _note("n1", T1 - timedelta(hours=50), "Progress Note", "x/y"), seen)


def test_probe_counts_and_note_types(tmp_path, memory_keyring):
    conn = connect(tmp_path)
    _seed(conn)
    store = TokenStore("svc-probe")
    store.save(
        "twin_a",
        TokenSet(ACCESS, REFRESH, NOW + timedelta(minutes=30), "fid", "s", {"refresh_token_expires_in": 86400 * 90}),
    )
    rep = build_probe(conn, store, _cfg(tmp_path), NOW)
    a = rep["twin_a"]
    assert a["counts"] == {"DocumentReference": 3, "Patient": 1}
    assert a["unavailable"] == ["Observation"]
    assert a["note_types"] == {"Progress Note": 2, "Consult": 1}
    assert a["note_content_types"] == {"x/y": 1, "text/html": 1, "text/plain": 1} or a[
        "note_content_types"
    ] == {"text/html": 1, "text/plain": 1, "x/y": 1}
    # newest note: n3 dated seen-10h = T2+1min-10h
    expected = (NOW - (T2 + timedelta(minutes=1) - timedelta(hours=10))).total_seconds() / 3600
    assert a["newest_note_age_hours"] == round(expected, 1)
    assert a["token"] == {
        "present": True,
        "has_refresh_token": True,
        "access_expires_in_min": 30,
        "token_lifetimes_at_issue_days": {"refresh_token_expires_in": 90},
    }
    b = rep["twin_b"]
    assert b["counts"] == {} and b["note_types"] == {}
    assert b["newest_note_age_hours"] is None
    assert b["median_note_release_lag_hours_upper"] is None
    assert b["median_note_release_lag_hours_lower"] is None
    assert b["median_sync_interval_hours"] is None
    assert b["token"]["present"] is False


def test_release_lag_ignores_initial_backfill(tmp_path, memory_keyring):
    conn = connect(tmp_path)
    _seed(conn)
    rep = build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)
    assert rep["twin_a"]["median_note_release_lag_hours_upper"] == 10.0


def test_no_lag_before_second_run(tmp_path, memory_keyring):
    conn = connect(tmp_path)
    _run(conn, T1)
    upsert_raw(conn, "twin_a", _note("n1", T1 - timedelta(hours=5)), T1)
    rep = build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)
    assert rep["twin_a"]["median_note_release_lag_hours_upper"] is None


def test_undated_note_skipped(tmp_path, memory_keyring):
    conn = connect(tmp_path)
    _run(conn, T1)
    _run(conn, T2)
    seen = T2 + timedelta(minutes=10)
    upsert_raw(conn, "twin_a", _note("n1", None), seen)
    upsert_raw(conn, "twin_a", {**_note("n2", None), "date": "garbage"}, seen)
    rep = build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)
    a = rep["twin_a"]
    assert a["median_note_release_lag_hours_upper"] is None
    assert a["newest_note_age_hours"] is None
    assert a["note_types"] == {"Progress Note": 2}


def test_probe_output_has_no_labels_or_tokens(tmp_path, memory_keyring):
    conn = connect(tmp_path)
    _seed(conn)
    store = TokenStore("svc-probe")
    store.save("twin_a", TokenSet(ACCESS, REFRESH, NOW + timedelta(minutes=30), "FHIR-ID-9", "s"))
    text = format_probe(build_probe(conn, store, _cfg(tmp_path), NOW))
    assert "twin_a" in text
    for bad in ("Labelled Baby", "Other Label", ACCESS, REFRESH, "FHIR-ID-9", "n1", "n3"):
        assert bad not in text


def test_content_type_parameters_are_stripped(tmp_path, memory_keyring):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", _note("n1", T1, ctype="text/html; name=LEAK6.html"), T1)
    upsert_raw(conn, "twin_a", _note("n2", T1, ctype="LEAK9 words"), T1)
    rep = build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)
    assert rep["twin_a"]["note_content_types"] == {"text/html": 1, "<str>": 1}
    assert "LEAK" not in format_probe(rep)


def test_unfinished_first_ok_run_does_not_count_backfill(tmp_path, memory_keyring):
    conn = connect(tmp_path)
    rid = start_run(conn, "manual", T1)
    record_patient_result(conn, rid, "twin_a", PatientResult(status="ok"))  # never finished
    upsert_raw(conn, "twin_a", _note("n1", T1 - timedelta(hours=5)), T1)
    _run(conn, T2)
    seen = T2 + timedelta(minutes=10)  # after the finished run (T2 + 5 min)
    upsert_raw(conn, "twin_a", _note("n2", seen - timedelta(hours=5)), seen)
    rep = build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)
    # n1 (backfill, seen before the cutoff) excluded; n2 counted at 5 h
    assert rep["twin_a"]["median_note_release_lag_hours_upper"] == 5.0


def test_lower_bound_and_sync_interval(tmp_path, memory_keyring):
    conn = connect(tmp_path)
    _run(conn, T1)  # finished T1+5m (backfill)
    t2 = T1 + timedelta(hours=12)
    _run(conn, t2)
    t3 = T1 + timedelta(hours=24)
    _run(conn, t3)
    seen = t3 + timedelta(minutes=1)
    upsert_raw(conn, "twin_a", _note("n1", seen - timedelta(hours=20)), seen)
    upsert_raw(conn, "twin_a", _note("n2", seen - timedelta(hours=2)), seen)
    store = TokenStore("svc-probe")
    rep = build_probe(conn, store, _cfg(tmp_path), NOW)["twin_a"]
    assert rep["median_note_release_lag_hours_upper"] == 11.0  # median(20, 2)
    prev_end = t2 + timedelta(minutes=5)
    lower_n1 = (prev_end - (seen - timedelta(hours=20))).total_seconds() / 3600
    # n2 was dated after the previous run ended, so its lower bound floors at 0
    assert rep["median_note_release_lag_hours_lower"] == round(lower_n1 / 2, 1)
    assert rep["median_sync_interval_hours"] == 12.0
    text = format_probe({"twin_a": rep})
    assert "release lag upper" in text and "release lag lower" in text
    assert "sync interval" in text and "token_lifetimes_at_issue_days" in text


def test_sync_interval_needs_two_runs(tmp_path, memory_keyring):
    conn = connect(tmp_path)
    _run(conn, T1)
    rep = build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)["twin_a"]
    assert rep["median_sync_interval_hours"] is None
