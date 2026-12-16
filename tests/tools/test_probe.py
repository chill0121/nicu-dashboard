import json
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


# --- Task 10: author roles and vitals (counts only) ---
NUCC = "urn:oid:2.16.840.1.113883.6.101"
EXTCAT = "urn:oid:1.2.840.114350.1.72.1.7.7.10.696784.72072"
SENTINEL = "SENTINEL-NAME"


def _role_note(rid, codings=(), cats=(), authors=(), display="Progress Note"):
    n = _note(rid, T1, display)
    n["context"] = {
        "extension": [{"valueCodeableConcept": {"coding": [
            {"system": s, "code": c, "display": d} for s, c, d in codings
        ]}}]
    }
    if cats:
        n["extension"] = [{"extension": [{"valueCodeableConcept": {"coding": [
            {"system": EXTCAT, "code": c, "display": d} for c, d in cats
        ]}}]}]
    if authors:
        n["author"] = [
            {"display": SENTINEL + ref, "reference": ref, "type": t} for ref, t in authors
        ]
    return n


def _probe_notes(tmp_path, notes):
    conn = connect(tmp_path)
    for n in notes:
        upsert_raw(conn, "twin_a", n, T1)
    return build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)["twin_a"]


def test_note_roles(tmp_path, memory_keyring):
    a = _probe_notes(
        tmp_path,
        [
            _role_note("n1", [(NUCC, "207Q00000X", "Family Medicine")]),
            _role_note(
                "n2",
                [(NUCC, "163W00000X", "Registered Nurse"), (NUCC, "133V00000X", "Dietitian"),
                 (NUCC, "163W00000X", "Registered Nurse"), ("urn:other", "ZZZZZZZZZZ", "Ignored")],
            ),
            _role_note("n3"),
            _role_note("n4", [("urn:other", "207Q00000X", "Ignored")]),
            _role_note("n5", [(NUCC, "bad", "Whatever")]),
            _role_note("n6", [(NUCC, "207Q00000X", "<script>")]),
            _role_note("n7", [(NUCC, "207Q00000X", "Café")]),
        ],
    )
    r = a["note_roles"]
    assert r["Progress Note | 207Q00000X Family Medicine"] == 1
    assert r["Progress Note | 163W00000X Registered Nurse"] == 1
    assert r["Progress Note | 133V00000X Dietitian"] == 1
    assert r["Progress Note | (no role)"] == 2
    assert r["Progress Note | (invalid)"] == 1
    assert r["Progress Note | 207Q00000X (redacted)"] == 2
    assert "Ignored" not in json.dumps(a)
    counts = list(r.values())
    assert counts == sorted(counts, reverse=True)


def test_ext_categories(tmp_path, memory_keyring):
    a = _probe_notes(
        tmp_path,
        [
            _role_note("n1", cats=[("12", "Cat A")]),
            _role_note("n2", cats=[("12", "Cat A"), ("bad code!", "x")]),
            _role_note("n3"),
        ],
    )
    assert a["note_ext_categories"] == {"12 Cat A": 2, "(invalid)": 1}


def test_author_counts_hide_names(tmp_path, memory_keyring):
    conn = connect(tmp_path)
    for n in [
        _role_note("n1", authors=[("Practitioner/a", "Practitioner")]),
        _role_note("n2", authors=[("Practitioner/a", "Practitioner"), ("Practitioner/b", "<x>")]),
        _role_note("n3"),
    ]:
        upsert_raw(conn, "twin_a", n, T1)
    rep = build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)
    a = rep["twin_a"]["author_counts"]
    assert a["notes_with_author"] == 2 and a["distinct_authors"] == 2
    assert a["author_types"] == {"Practitioner": 2, "(redacted)": 1}
    for text in (json.dumps(rep), format_probe(rep)):
        assert SENTINEL not in text and "Practitioner/a" not in text and "n1" not in text


def _obs(rid, cats=(), codes=()):
    return {
        "resourceType": "Observation",
        "id": rid,
        "category": [{"coding": [{"code": c} for c in cats]}],
        "code": {"coding": [{"system": s, "code": c} for s, c in codes]},
    }


def test_observation_categories_and_key_vitals(tmp_path, memory_keyring):
    L = "http://loinc.org"
    conn = connect(tmp_path)
    for o in [
        _obs("o1", ["vital-signs"], [(L, "29463-7")]),
        _obs("o2", ["vital-signs"], [(L, "3141-9")]),
        _obs("o3", ["laboratory"], [(L, "9999-9"), (L, "8867-4")]),
        _obs("o4", ["bad code!"], [("urn:x", "29463-7")]),
        {"resourceType": "Observation", "id": "o5"},
        _obs("o6", ["vital-signs"], [(L, "2708-6"), (L, "59408-5")]),
    ]:
        upsert_raw(conn, "twin_a", o, T1)
    rep = build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)
    a = rep["twin_a"]
    assert a["observation_categories"] == {
        "vital-signs": 3, "(invalid)": 1, "(none)": 1, "laboratory": 1,
    }
    assert a["key_vitals"] == {"weight": 2, "spo2": 1, "heart rate": 1}
    text = format_probe(rep)
    assert "note roles:" in text and "key vitals: weight=2" in text
    assert "author counts: notes_with_author=0 distinct_authors=0" in text


def test_note_roles_type_label_is_sanitized(tmp_path, memory_keyring):
    a = _probe_notes(tmp_path, [_role_note("n1", display="<TYPE-SENTINEL>")])
    assert a["note_roles"] == {"(redacted) | (no role)": 1}
    assert a["note_types"] == {"<TYPE-SENTINEL>": 1}  # existing key unchanged


def test_tie_break_sorts_by_label(tmp_path, memory_keyring):
    a = _probe_notes(
        tmp_path,
        [_role_note("n1", display="Zeta"), _role_note("n2", display="Alpha"),
         _role_note("n3", display="Mid"), _role_note("n4", display="Mid")],
    )
    assert list(a["note_roles"]) == [
        "Mid | (no role)", "Alpha | (no role)", "Zeta | (no role)",
    ]


def test_malformed_shapes_do_not_crash(tmp_path, memory_keyring):
    L = "http://loinc.org"
    conn = connect(tmp_path)
    notes = [
        {**_note("n1", T1), "context": "SENT-str", "extension": "SENT", "author": "SENT"},
        {**_note("n2", T1), "context": {"extension": "SENT"}, "extension": [{"extension": 5}]},
        {**_note("n3", T1), "context": {"extension": [{"valueCodeableConcept": [1]}, 7, None]},
         "extension": [None, {"extension": [{"valueCodeableConcept": {"coding": "SENT"}}]}],
         "author": [None, 3, {"reference": ["SENT"], "type": ["SENT"]}]},
        {**_note("n4", T1), "context": {"extension": [{"valueCodeableConcept": {"coding": [
            {"system": NUCC, "code": ["SENT"], "display": ["SENT"]}, "x"]}}]}},
    ]
    for n in notes:
        upsert_raw(conn, "twin_a", n, T1)
    for o in [
        {"resourceType": "Observation", "id": "o1", "category": "SENT", "code": "SENT"},
        {"resourceType": "Observation", "id": "o2", "category": [None, {"coding": "SENT"}],
         "code": {"coding": [{"system": L, "code": ["SENT"]}, {"system": L, "code": {"a": 1}}, 4]}},
    ]:
        upsert_raw(conn, "twin_a", o, T1)
    rep = build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)
    a = rep["twin_a"]
    assert a["note_roles"] == {"Progress Note | (no role)": 3, "Progress Note | (invalid)": 1}
    assert a["note_ext_categories"] == {}
    assert a["key_vitals"] == {}
    assert a["observation_categories"] == {"(none)": 2}
    assert a["author_counts"]["distinct_authors"] == 0
    assert "SENT" not in json.dumps(rep) and "SENT" not in format_probe(rep)


def test_privacy_sentinels_never_reach_report(tmp_path, memory_keyring):
    S = "LEAKSENT"
    conn = connect(tmp_path)
    note = _role_note(
        "ID-" + S,
        [(NUCC, "207Q00000X", f"<{S}-role>"), (NUCC, "bad", S + "-invalid-role")],
        cats=[("12", f"<{S}-cat>"), ("bad!", S + "-invalid-cat")],
        authors=[(f"Practitioner/{S}-ref", "Practitioner")],
    )
    note["author"][0]["display"] = S + "-author-name"
    note["authenticator"] = {"display": S + "-auth-name", "reference": f"Practitioner/{S}-aref"}
    note["text"] = {"div": f"<div>{S}-text</div>"}
    note["content"] = [{"attachment": {
        "contentType": "text/html", "title": S + "-title", "data": S + "-binary",
        "url": f"Binary/{S}-bin",
    }}]
    upsert_raw(conn, "twin_a", note, T1)
    obs = _obs("OBS-" + S, ["vital-signs"], [("http://loinc.org", "29463-7")])
    obs["valueString"] = S + "-value"
    obs["code"]["text"] = S + "-codetext"
    obs["category"][0]["text"] = S + "-cattext"
    upsert_raw(conn, "twin_a", obs, T1)
    rep = build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)
    a = rep["twin_a"]
    assert a["note_roles"] and a["key_vitals"] == {"weight": 1}
    assert any("(redacted)" in k for k in a["note_roles"])
    assert S not in json.dumps(rep) and S not in format_probe(rep)


# --- Task 11: note age buckets (counts only, never dates) ---
def _age_notes(tmp_path, specs):
    """specs: (id, hours_before_NOW or a raw date string, display)."""
    conn = connect(tmp_path)
    for rid, age, display in specs:
        when = NOW - timedelta(hours=age) if not isinstance(age, str) else None
        note = _note(rid, when, display)
        if isinstance(age, str):
            note["date"] = age
        upsert_raw(conn, "twin_a", note, T1)
    rep = build_probe(conn, TokenStore("svc-probe"), _cfg(tmp_path), NOW)
    return rep["twin_a"], rep


def test_note_age_bucket_boundaries(tmp_path, memory_keyring):
    P = "Progress Note"
    a, _ = _age_notes(
        tmp_path,
        [
            ("n1", 0, P), ("n2", 23.9, P),
            ("n3", 24, P), ("n4", 71.9, P),
            ("n5", 72, P), ("n6", 167, P),
            ("n7", 168, P),
            ("n8", 336, P),
            ("n9", 720, P), ("n10", 5000, P),
            ("c1", 1, "Consult"),
        ],
    )
    b = a["note_age_buckets"]
    assert b[P] == {"<1d": 2, "1-3d": 2, "3-7d": 2, "7-14d": 1, "14-30d": 1, ">30d": 2}
    assert list(b[P]) == ["<1d", "1-3d", "3-7d", "7-14d", "14-30d", ">30d"]
    assert b["Consult"] == {"<1d": 1}  # zero buckets omitted


def test_note_age_unparseable_skipped_and_labels_sanitized(tmp_path, memory_keyring):
    a, _ = _age_notes(
        tmp_path,
        [("n1", "garbage", "Progress Note"), ("n2", 5, "<TYPE-SENTINEL>"), ("n3", 6, "Progress Note")],
    )
    assert a["note_age_buckets"] == {"(redacted)": {"<1d": 1}, "Progress Note": {"<1d": 1}}


def test_note_span_and_per_day_distribution(tmp_path, memory_keyring):
    P = "Progress Note"
    # NOW is Feb 4 12:00 UTC. Per UTC day: Feb 4 x1, Feb 3 x2, Feb 2 x1, Feb 1 x3.
    specs = [("a", 1, P), ("b", 20, P), ("c", 21, P)]
    specs += [(f"d{i}", 60 + i, P) for i in range(4)]
    a, _ = _age_notes(tmp_path, specs)
    # span is 63h - 1h = 62h, i.e. 2 whole days
    assert a["note_span_days"] == 2
    assert a["notes_per_day_distribution"] == {"none": 0, "1": 2, "2-3": 2, "4+": 0}


def test_per_day_distribution_counts_empty_days_and_4plus(tmp_path, memory_keyring):
    P = "Progress Note"
    # Feb 4 12:00 NOW: ages 0..3h are Feb 4 (4 notes); 100h -> Jan 31 08:00; gap days Feb 1-3 empty
    a, _ = _age_notes(tmp_path, [("a", 0, P), ("b", 1, P), ("c", 2, P), ("d", 3, P), ("e", 100, P)])
    assert a["note_span_days"] == 4
    assert a["notes_per_day_distribution"] == {"none": 3, "1": 1, "2-3": 0, "4+": 1}


def test_no_dated_notes_gives_empty_age_info(tmp_path, memory_keyring):
    a, rep = _age_notes(tmp_path, [("n1", "garbage", "Progress Note")])
    assert a["note_age_buckets"] == {}
    assert a["note_span_days"] is None
    assert a["notes_per_day_distribution"] == {"none": 0, "1": 0, "2-3": 0, "4+": 0}
    assert "note days: none=0, 1=0, 2-3=0, 4+=0" in format_probe(rep)


def test_age_lines_print_no_dates(tmp_path, memory_keyring):
    P = "Progress Note"
    _, rep = _age_notes(tmp_path, [("a", 1, P), ("b", 30, P), ("c", 30.5, P), ("d", 100, "Consult")])
    text = format_probe(rep)
    assert "  note age Progress Note: <1d=1, 1-3d=2" in text
    assert "  note age Consult: 3-7d=1" in text
    assert "  note days: none=" in text
    assert "2026" not in text and "T12:" not in text


# --- Task 11 fix round 1: UTC calendar days and overflow ---
def test_per_day_uses_utc_day_not_local_day(tmp_path, memory_keyring):
    # Adjacent local days (-05:00) that are the same UTC day (Feb 4)
    a, _ = _age_notes(
        tmp_path,
        [("a", "2026-02-03T23:30:00-05:00", "Progress Note"),
         ("b", "2026-02-04T00:30:00-05:00", "Progress Note")],
    )
    assert a["notes_per_day_distribution"] == {"none": 0, "1": 0, "2-3": 1, "4+": 0}
    assert a["note_span_days"] == 0


def test_per_day_straddling_utc_midnight(tmp_path, memory_keyring):
    # Same local day (-05:00) but 23:30 UTC Feb 3 and 00:30 UTC Feb 4
    a, _ = _age_notes(
        tmp_path,
        [("a", "2026-02-03T18:30:00-05:00", "Progress Note"),
         ("b", "2026-02-03T19:30:00-05:00", "Progress Note")],
    )
    assert a["notes_per_day_distribution"] == {"none": 0, "1": 2, "2-3": 0, "4+": 0}


def test_overflowing_date_is_treated_as_unparseable(tmp_path, memory_keyring):
    # Valid ISO, but converting to UTC leaves the supported datetime range.
    a, rep = _age_notes(
        tmp_path,
        [("a", "0001-01-01T00:00:00+05:00", "Progress Note"), ("b", 5, "Progress Note")],
    )
    assert a["note_age_buckets"] == {"Progress Note": {"<1d": 1}}
    assert a["note_span_days"] == 0
    assert a["notes_per_day_distribution"] == {"none": 0, "1": 1, "2-3": 0, "4+": 0}
    format_probe(rep)
