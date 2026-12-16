import json
from datetime import UTC, datetime

from notes_fakes import NAME, SENTENCE, SENTINELS, TAG, doc_ref, ok_payload

from nicu.store.db import connect
from nicu.store.raw import upsert_raw
from nicu.tools.notes import MODEL, PROMPT_VERSION
from nicu.tools.notes_report import (
    build_notes_report,
    format_notes_report,
    sanitize_topic,
)

T1 = datetime(2026, 2, 1, 12, tzinfo=UTC)
DIET = ("133V00000X", "Dietitian, Registered")


def _row(conn, key, doc_id, status="ok", payload=None, *, h="h", pv=PROMPT_VERSION, model=MODEL,
         at="2026-02-01T00:00:00+00:00"):
    ext = None
    if status == "ok":
        ext = json.dumps(payload if payload is not None else ok_payload())
    with conn:
        conn.execute(
            "INSERT INTO note_extractions (patient_key, doc_id, text_hash, prompt_version, model,"
            " status, extraction_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (key, doc_id, h, pv, model, status, ext, at),
        )


def _doc(conn, key, rid, display="Progress Note", roles=()):
    upsert_raw(conn, key, doc_ref(rid, "b-" + rid, display=display, roles=roles), T1)


def _seed(conn):
    _doc(conn, "twin_a", "a1", roles=[DIET])
    _doc(conn, "twin_a", "a2")
    _doc(conn, "twin_a", "a3")
    _doc(conn, "twin_a", "a4", display="<TYPE " + NAME + ">")
    _doc(conn, "twin_a", "a5")
    _doc(conn, "twin_b", "b1", display="Nursing Note")
    _row(conn, "twin_a", "a1", payload=ok_payload(weight_grams=1500))
    _row(conn, "twin_a", "a2", payload=ok_payload(
        author_profession="nurse", note_kind="care_plan", has_weight=False, has_feeding=False,
        has_status_change_or_event=True, weight_grams=None, feed_volume_ml_per_feed=None,
        heart_rate=160, other_topics=["kangaroo care", "skin care", "Kangaroo Care"]))
    _row(conn, "twin_a", "a3", payload=ok_payload(weight_grams=1620,
         other_topics=["skin care", "eye exam 2", "a b c d", "one only"]))
    _row(conn, "twin_a", "a4", payload=ok_payload(weight_grams=1580))
    _row(conn, "twin_a", "a5", status="refused")
    _row(conn, "twin_b", "b1", payload=ok_payload(author_profession="nurse", weight_grams=900,
         other_topics=["kangaroo care"]))
    _row(conn, "twin_b", "gone", status="api_error")


def test_sanitize_topic():
    assert sanitize_topic("kangaroo care") == "kangaroo care"
    assert sanitize_topic("  kangaroo   care ") == "kangaroo care"
    for bad in ("Kangaroo Care", "eye exam 2", "a b c d", "", "x" * 31, NAME, TAG, SENTENCE,
                "café", 5, None, "tab\tcare"):
        assert sanitize_topic(bad) is None, bad


def test_report_aggregates(tmp_path):
    conn = connect(tmp_path)
    _seed(conn)
    rep = build_notes_report(conn, ["twin_a", "twin_b"])
    a, t = rep["twin_a"], rep["__total__"]
    assert a["status"] == {"ok": 4, "refused": 1, "too_long": 0, "truncated": 0, "invalid": 0, "api_error": 0}
    assert t["status"] == {"ok": 5, "refused": 1, "too_long": 0, "truncated": 0, "invalid": 0, "api_error": 1}
    assert a["profession_by_kind"] == {
        "dietitian_nutrition x daily_progress": 3, "nurse x care_plan": 1,
    }
    assert a["role_matrix"] == {
        "Progress Note | (no role) -> dietitian_nutrition": 1,
        "Progress Note | (no role) -> nurse": 1,
        "Progress Note | 133V00000X Dietitian, Registered -> dietitian_nutrition": 1,
        "(redacted) | (no role) -> dietitian_nutrition": 1,
    }
    assert a["booleans"]["has_weight"] == {"n": 3, "pct": 75.0}
    assert a["booleans"]["has_status_change_or_event"] == {"n": 1, "pct": 25.0}
    assert a["booleans"]["has_vitals"] == {"n": 0, "pct": 0.0}
    assert a["booleans_by_profession"]["has_feeding"] == {"dietitian_nutrition": 3}
    assert a["booleans_by_profession"]["has_status_change_or_event"] == {"nurse": 1}
    assert a["values_present"]["weight_grams"] == 3
    assert a["values_present"]["heart_rate"] == 1
    assert a["weight_grams"] == {"min": 1500.0, "median": 1580.0, "max": 1620.0}
    # k>=2: "skin care" in a2 and a3; "kangaroo care" in a1, a2, a4 (dupes in a note count once)
    assert a["topics"] == {"kangaroo care": 3, "skin care": 2}
    assert t["topics"] == {"kangaroo care": 4, "skin care": 2}
    assert rep["twin_b"]["topics"] == {}
    assert t["weight_grams"] == {"min": 900.0, "median": 1540.0, "max": 1620.0}


def test_role_matrix_rows_are_sorted_by_count(tmp_path):
    conn = connect(tmp_path)
    _seed(conn)
    _doc(conn, "twin_a", "a6")
    _row(conn, "twin_a", "a6", payload=ok_payload(author_profession="nurse", note_kind="care_plan"))
    rows = list(build_notes_report(conn, ["twin_a"])["twin_a"]["role_matrix"].items())
    assert rows[0] == ("Progress Note | (no role) -> nurse", 2)
    assert [k for k, _ in rows[1:]] == sorted(k for k, _ in rows[1:])


def test_latest_row_per_note_and_filters(tmp_path):
    conn = connect(tmp_path)
    _doc(conn, "twin_a", "a1")
    _row(conn, "twin_a", "a1", status="api_error", h="old", at="2026-02-01T00:00:00+00:00")
    _row(conn, "twin_a", "a1", h="new", at="2026-02-02T00:00:00+00:00")
    _row(conn, "twin_a", "a1", h="new", model="other", at="2026-02-03T00:00:00+00:00",
         status="refused")
    _row(conn, "twin_a", "a1", h="new", pv="old-pv", at="2026-02-03T00:00:00+00:00",
         status="refused")
    a = build_notes_report(conn, ["twin_a"])["twin_a"]
    assert a["status"]["ok"] == 1 and sum(a["status"].values()) == 1


def test_corrupt_stored_json_counts_as_invalid(tmp_path):
    conn = connect(tmp_path)
    _doc(conn, "twin_a", "a1")
    _row(conn, "twin_a", "a1", payload={"author_profession": NAME})
    a = build_notes_report(conn, ["twin_a"])["twin_a"]
    assert a["status"]["invalid"] == 1 and a["status"]["ok"] == 0


def test_empty_report(tmp_path):
    conn = connect(tmp_path)
    rep = build_notes_report(conn, ["twin_a"])
    assert rep["twin_a"]["weight_grams"] is None
    assert rep["twin_a"]["booleans"]["has_weight"] == {"n": 0, "pct": 0.0}
    text = format_notes_report(rep)
    assert "twin_a:" in text and "__total__:" in text


def test_formatted_report_has_no_sentinels_or_dates(tmp_path):
    conn = connect(tmp_path)
    _seed(conn)
    rep = build_notes_report(conn, ["twin_a", "twin_b"])
    text = format_notes_report(rep, usage={"input_tokens": 10, "output_tokens": 3})
    for s in SENTINELS:
        assert s.lower() not in text.lower()
        assert s.lower() not in json.dumps(rep).lower()
    for bad in ("a1", "gone", "2026", "eye exam", "one only", "a b c d"):
        assert bad not in text
    assert "Progress Note | (no role) -> nurse: 1" in text
    assert "has_weight=3 (75.0%)" in text
    assert "kangaroo care=3" in text
    assert "tokens: input=10 output=3" in text
    assert "weight_grams: min=1500 median=1580 max=1620" in text


# --- Fix round 1 ---
NUCC = "urn:oid:2.16.840.1.113883.6.101"


def test_api_role_label_sentinels_never_reach_report(tmp_path):
    conn = connect(tmp_path)
    _doc(conn, "twin_a", "a1", roles=[("207Q00000X", "<ROLE Jane Sentinelperson>")])
    _doc(conn, "twin_a", "a2", roles=[("Jane Sentinelperson", "Dietitian")])
    _row(conn, "twin_a", "a1")
    _row(conn, "twin_a", "a2")
    rep = build_notes_report(conn, ["twin_a"])
    assert rep["twin_a"]["role_matrix"] == {
        "Progress Note | (invalid) -> dietitian_nutrition": 1,
        "Progress Note | 207Q00000X (redacted) -> dietitian_nutrition": 1,
    }
    text = format_notes_report(rep)
    for s in SENTINELS:
        assert s.lower() not in text.lower() and s.lower() not in json.dumps(rep).lower()


def test_note_type_label_uses_strict_sanitizer(tmp_path):
    from nicu.tools.notes_report import sanitize_type_label

    assert sanitize_type_label("Progress Note") == "Progress Note"
    assert sanitize_type_label("H&P / Consult-Note") == "H&P / Consult-Note"
    for bad in ("Progress Note 12/08/2026", "Note, Smith J.", "Note (x)", "", None, "x" * 61):
        assert sanitize_type_label(bad) in ("(redacted)", "(none)"), bad
    conn = connect(tmp_path)
    _doc(conn, "twin_a", "a1", display="Progress Note 12/08/2026")
    _doc(conn, "twin_a", "a2", display="Note, Smith J.")
    _row(conn, "twin_a", "a1")
    _row(conn, "twin_a", "a2")
    rep = build_notes_report(conn, ["twin_a"])
    assert rep["twin_a"]["role_matrix"] == {"(redacted) | (no role) -> dietitian_nutrition": 2}
    text = format_notes_report(rep)
    assert "2026" not in text and "Smith" not in text


def test_combined_section_key_cannot_collide_with_a_patient_key(tmp_path):
    conn = connect(tmp_path)
    rep = build_notes_report(conn, ["twin_a"])
    assert list(rep) == ["twin_a", "__total__"]
    assert "__total__:" in format_notes_report(rep)
