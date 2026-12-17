"""`nicu brady-trace`: prints note quotes by design (local, read-only). Synthetic data only.

Every other command must still print no quote: sentinels planted in the quotes prove it."""

import contextlib
import json
import re
from datetime import UTC, datetime

import pytest

from nicu.cli import main
from nicu.extract.schema import PROMPT_VERSION
from nicu.store.db import connect
from nicu.synthetic.generator import FAKE_END_DATE, generate_stay
from nicu.synthetic.load import load_synthetic

TZ = "America/Los_Angeles"
SENTINEL = "Quokkason Sentinelquote"
NOW = datetime(FAKE_END_DATE.year, FAKE_END_DATE.month, FAKE_END_DATE.day, 23, 0, tzinfo=UTC)
CONFIG = """
data_dir = "{data_dir}"
keychain_service = "svc-brady-trace"
timezone = "America/Los_Angeles"
[fhir]
base_url = "https://fhir.example.test/R4/"
client_id = "c"
redirect_uri = "http://127.0.0.1:8765/callback"
scopes = "openid"

[[patients]]
key = "twin_a"
label = "Twin A"
birth_date = 2031-01-01
ga_weeks = 30
ga_days = 0
"""
LINE = "Apnea: 12/:07 B/D x 2, no apnea, self resolved"


@pytest.fixture
def env(tmp_path):
    data = tmp_path / "data"
    conn = connect(data)
    load_synthetic(conn, generate_stay(days=8), NOW)
    cfg = tmp_path / "config.toml"
    cfg.write_text(CONFIG.format(data_dir=data))
    return {"cfg": str(cfg), "conn": conn, "data": data}


def _add_note(conn, doc, written, text, type_label="Progress Note", role="nurse", key="twin_a"):
    with conn:
        conn.execute("INSERT INTO notes (patient_key, doc_id, doc_version, written_at, type_label,"
                     " status, text) VALUES (?,?,?,?,?,'ok',?)",
                     (key, doc, "v1", written, type_label, text))
        conn.execute("INSERT INTO visits (patient_key, doc_id, at, role) VALUES (?,?,?,?)",
                     (key, doc, written, role))


def _add_row(conn, doc, written, count, quote, date_text=None, stated=1, time_text=None,
             period_text=None, key="twin_a"):
    with conn:
        conn.execute(
            "INSERT INTO brady_events (patient_key, doc_id, at, count, time_text, stimulation,"
            " period_text, quote, event_date_text, count_stated) VALUES (?,?,?,?,?,'none',?,?,?,?)",
            (key, doc, written, count, time_text, period_text, quote, date_text, stated))


def _status(conn, doc, written, status, quote, key="twin_a"):
    with conn:
        conn.execute("INSERT INTO brady_status (patient_key, doc_id, at, status, quote)"
                     " VALUES (?,?,?,?,?)", (key, doc, written, status, quote))


def _trace(env, capsys, *extra, day="2031-05-10"):
    code = main(["brady-trace", "--config", env["cfg"], "--patient", "twin_a",
                 "--date", day, *extra])
    return code, capsys.readouterr().out


def test_trace_prints_notes_rows_treatment_flag_and_quotes(env, capsys):
    c = env["conn"]
    _add_note(c, "s1", "2031-05-10T18:00:00+00:00", LINE, "Physician Progress Note",
              "physician_neonatology")
    _add_row(c, "s1", "2031-05-10T18:00:00+00:00", 2, f"B/D x 2 {SENTINEL}", date_text="5/:10")
    _add_row(c, "s1", "2031-05-10T18:00:00+00:00", 1, "A/B/D x 1 yesterday", date_text="5/9")
    _add_row(c, "s1", "2031-05-10T18:00:00+00:00", 1, "one more A/B/D", date_text="99/99")
    _status(c, "s1", "2031-05-10T18:00:00+00:00", "events", "")
    _add_note(c, "s2", "2031-05-10T20:00:00+00:00", "Resp: no events overnight", "Nursing Note")
    _status(c, "s2", "2031-05-10T20:00:00+00:00", "none_reported", "no events overnight")
    code, out = _trace(env, capsys)
    assert code == 0
    assert "Physician Progress Note" in out and "Nursing Note" in out
    assert "physician_neonatology" in out and "nurse" in out
    assert SENTINEL in out and "11:00" in out  # written local time (PDT: 18:00Z)
    assert "count=2" in out and "count_stated=True" in out
    assert "event_date_text=5/:10" in out and "counted on 2031-05-10" in out
    assert "ignored: undatable" in out and "attributed to 2031-05-09" in out
    assert "brady_status=events" in out and "brady_status=none_reported" in out
    assert "day flag: count" in out
    assert "Prints note quotes. For your own reading only; do not paste into an AI tool" in out


def test_trace_counted_and_copy_forward_labels(env, capsys):
    c = env["conn"]
    for doc, at in (("p1", "2031-05-08T18:00:00+00:00"), ("p2", "2031-05-10T18:00:00+00:00")):
        _add_note(c, doc, at, "x", "Progress", "physician_neonatology")
        _add_row(c, doc, at, 1, "A/B/D x 1 self resolved")
    _, out = _trace(env, capsys, day="2031-05-10")
    assert "ignored: copy-forward" in out
    _, out = _trace(env, capsys, day="2031-05-08")
    assert "counted on 2031-05-08" in out


def test_trace_partial_none_flag(env, capsys):
    c = env["conn"]
    _add_note(c, "n1", "2031-05-10T18:00:00+00:00", "x", "Nursing Note")
    _status(c, "n1", "2031-05-10T18:00:00+00:00", "none_reported", "No A/B/D's on day shift")
    _, out = _trace(env, capsys)
    assert "day flag: none_partial" in out and "part of the day only" in out


def _raw_facts(rows, status="events", none_quote=None):
    return {"author_role": "physician_neonatology", "feeds": [], "measurements": [],
            "events": [], "respiratory_support": None, "brady_status": status,
            "brady_none_quote": none_quote, "brady_events": rows}


def test_show_dropped_prints_pre_guard_rows_with_reason(env, capsys):
    c = env["conn"]
    at = "2031-05-10T18:00:00+00:00"
    text = "Resp: stable on room air.\nApnea: 12/06 12/07 B/D x 2 self resolved\nFamily: no events"
    _add_note(c, "d1", at, text, "Progress Note", "physician_neonatology")
    row = {"count": 2, "count_stated": True, "time_text": None, "event_date_text": None,
           "period_text": None, "stimulation": "none", "quote": "B/D x 2 self resolved"}
    raw = _raw_facts([row], status="none_reported", none_quote="no events")
    with c:
        c.execute("INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version,"
                  " model, status, facts_json, raw_json, created_at) VALUES"
                  " ('twin_a','d1','v1',?,'m','ok','{}',?,?)",
                  (PROMPT_VERSION, json.dumps(raw), at))
    _, plain = _trace(env, capsys)
    assert "dropped" not in plain
    _, out = _trace(env, capsys, "--show-dropped")
    assert "dropped by the guard" in out and "date_not_captured" in out
    assert "B/D x 2 self resolved" in out and "status_unverified" in out and "no events" in out


def test_trace_is_read_only_and_creates_nothing(env, capsys):
    before = {t: env["conn"].execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ("notes", "brady_events", "visits", "note_facts")}
    _trace(env, capsys, "--show-dropped")
    after = {t: env["conn"].execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in before}
    assert before == after


def test_trace_does_not_create_a_missing_database(tmp_path, capsys):
    data = tmp_path / "nodata"
    cfg = tmp_path / "c.toml"
    cfg.write_text(CONFIG.format(data_dir=data))
    code = main(["brady-trace", "--config", str(cfg), "--patient", "twin_a",
                 "--date", "2031-05-10"])
    assert code == 1 and not (data / "nicu.db").exists()


def test_trace_rejects_bad_arguments(env, capsys):
    assert _trace(env, capsys, day="2031-13-40")[0] == 2
    assert main(["brady-trace", "--config", env["cfg"], "--patient", "nope",
                 "--date", "2031-05-10"]) == 2


def test_help_and_docstring_carry_the_privacy_line(capsys):
    line = "Prints note quotes. For your own reading only; do not paste into an AI tool unless you chose to."
    from nicu.tools import brady_trace
    assert line in brady_trace.__doc__
    with pytest.raises(SystemExit):
        main(["brady-trace", "--help"])
    assert line in re.sub(r"\s+", " ", capsys.readouterr().out)


def test_no_other_command_prints_the_quotes(env, capsys):
    c = env["conn"]
    at = "2031-05-10T18:00:00+00:00"
    _add_note(c, "q1", at, SENTINEL + " B/D x 2 self resolved", "Progress", "nurse")
    _add_row(c, "q1", at, 2, f"{SENTINEL} B/D x 2")
    _status(c, "q1", at, "none_reported", f"{SENTINEL} none")
    for argv in (["derived-report"], ["probe"], ["notes-report"], ["changes"], ["shape-dump"]):
        with contextlib.suppress(Exception):  # only the printed output matters here
            main([*argv, "--config", env["cfg"]])
        out = capsys.readouterr().out
        assert "Sentinelquote" not in out and SENTINEL not in out, argv
    assert main(["brady-trace", "--config", env["cfg"], "--patient", "twin_a",
                 "--date", "2031-05-10"]) == 0
    assert SENTINEL in capsys.readouterr().out
