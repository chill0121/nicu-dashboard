from math import ceil

from nicu.summary.inputs import MAX_NOTE_CHARS, build_inputs

from .helpers import NOW, TZ, add_note, add_weight, make_db


def _seed(conn):
    add_note(conn, "a", "first", "2026-11-20T18:00:00Z", "admission note")
    add_note(conn, "a", "old-diet", "2026-11-25T18:00:00Z", "diet old", code="133V00000X",
             label="Dietitian, Registered", type_label="Nutrition Note")
    add_note(conn, "a", "diet", "2026-12-01T18:00:00Z", "diet newest", code="133V00000X",
             label="Dietitian, Registered", type_label="Nutrition Note")
    add_note(conn, "a", "stale", "2026-12-02T18:00:00Z", "outside window", code="163W00000X",
             label="Registered Nurse", type_label="Nursing Note")
    add_note(conn, "a", "rn", "2026-12-09T20:00:00Z", "nurse recent", code="163W00000X",
             label="Registered Nurse", type_label="Nursing Note")
    add_note(conn, "a", "md", "2026-12-09T18:00:00Z", "physician recent")
    add_note(conn, "b", "other", "2026-12-09T19:00:00Z", "TWINB text")
    add_note(conn, "b", "otherfirst", "2026-11-01T19:00:00Z", "TWINB first")


def test_window_plus_first_physician_and_latest_dietitian(tmp_path):
    conn = make_db(tmp_path)
    _seed(conn)
    inp = build_inputs(conn, "a", TZ, NOW, 3)
    assert [n.ref for n in inp.recent_notes] == ["note:md", "note:rn"]  # physician first
    assert inp.first_physician_note.ref == "note:first"
    assert inp.latest_dietitian_note.ref == "note:diet"
    everything = [inp.first_physician_note, inp.latest_dietitian_note, *inp.recent_notes]
    assert all("TWINB" not in n.text for n in everything)
    assert inp.through_note_at == "2026-12-09T20:00:00+00:00"
    md = inp.recent_notes[0]
    assert (md.type_label, md.role_label, md.written_local) == (
        "Progress Notes", "Neonatal-Perinatal Medicine", "2026-12-09 10:00")


def test_note_already_in_window_is_not_repeated(tmp_path):
    conn = make_db(tmp_path)
    _seed(conn)
    inp = build_inputs(conn, "a", TZ, NOW, 30)
    refs = [n.ref for n in inp.recent_notes]
    assert len(refs) == len(set(refs)) and "note:first" in refs
    assert inp.first_physician_note is None and inp.latest_dietitian_note is None


def test_twin_with_no_notes(tmp_path):
    inp = build_inputs(make_db(tmp_path), "a", TZ, NOW, 3)
    assert inp.timeline == [] and inp.recent_notes == []
    assert inp.through_note_at is None and inp.est_tokens == 0
    assert inp.first_physician_note is None and inp.latest_dietitian_note is None


def test_long_note_truncated_with_marker_and_tokens_ceil(tmp_path):
    conn = make_db(tmp_path)
    add_note(conn, "a", "md", "2026-12-09T18:00:00Z", "x" * 20000)
    inp = build_inputs(conn, "a", TZ, NOW, 3)
    text = inp.recent_notes[0].text
    assert text.startswith("x" * MAX_NOTE_CHARS) and "truncated" in text[MAX_NOTE_CHARS:]
    assert len(text) < 20000
    assert inp.est_tokens == ceil(len(text) / 4)


def test_est_tokens_counts_timeline_and_notes(tmp_path):
    conn = make_db(tmp_path)
    add_weight(conn, "a", "2026-12-09T18:00:00Z", 1500)
    add_note(conn, "a", "md", "2026-12-09T18:00:00Z", "abc")
    inp = build_inputs(conn, "a", TZ, NOW, 3)
    chars = sum(len(i.text) for i in inp.timeline) + 3
    assert inp.est_tokens == ceil(chars / 4)


def test_visits_role_identifies_physician_without_api_role(tmp_path):
    conn = make_db(tmp_path)
    add_note(conn, "a", "p", "2026-11-01T18:00:00Z", "first", code=None, label=None,
             role="physician_other")
    inp = build_inputs(conn, "a", TZ, NOW, 3)
    assert inp.first_physician_note.ref == "note:p"
    assert inp.first_physician_note.role_label == "Physician other"


def test_only_newest_physician_note_leads(tmp_path):
    conn = make_db(tmp_path)
    add_note(conn, "a", "md1", "2026-12-08T18:00:00Z", "older md")
    add_note(conn, "a", "md2", "2026-12-09T18:00:00Z", "newer md")
    add_note(conn, "a", "rn", "2026-12-10T10:00:00Z", "nurse", code="163W00000X",
             label="Registered Nurse")
    inp = build_inputs(conn, "a", TZ, NOW, 5)
    assert [n.ref for n in inp.recent_notes] == ["note:md2", "note:rn", "note:md1"]
