"""--if-stale and --if-due: quiet scheduled runs. Fake clock, fake sync, no network."""

import json
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import nicu.sync as sync_mod
from nicu import cli
from nicu.cli import main
from nicu.fhir.oauth import SmartEndpoints
from nicu.fhir.pull import PullResult
from nicu.locking import file_lock
from nicu.pipeline import LOCK_NAME
from nicu.schedule import NOTICE_NO_KEY, has_notice
from nicu.secrets import TokenSet, TokenStore
from nicu.store.db import connect
from nicu.store.runs import PatientResult, finish_run, record_patient_result, start_run
from nicu.summary import store
from nicu.tools import notes

KEY = "sk-ant-SCHEDSECRET-123456"
PT = ZoneInfo("America/Los_Angeles")
EP = SmartEndpoints(authorize="https://x.test/a", token="https://x.test/t")
NOW = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)
CONFIG = """
data_dir = "{data_dir}"
keychain_service = "svc-cli-scheduled"

[fhir]
base_url = "https://fhir.example.test/R4/"
client_id = "c"
redirect_uri = "http://127.0.0.1:8765/callback"
scopes = "openid"

[[patients]]
key = "twin_a"
label = "Twin A"
birth_date = 2026-01-02
ga_weeks = 30
ga_days = 0

[[patients]]
key = "twin_b"
label = "Twin B"
birth_date = 2026-01-02
ga_weeks = 30
ga_days = 0
"""


class Client:
    def __init__(self):
        self.calls = 0
        self.messages = self

    def create(self, **kw):
        self.calls += 1
        body = json.dumps({"progress": [{"text": "Doing well.", "refs": ["note:n1"]}],
                           "concerns": [], "goals": [], "questions_for_team": []})
        return SimpleNamespace(
            stop_reason="end_turn", content=[SimpleNamespace(type="text", text=body)],
            usage=SimpleNamespace(input_tokens=500, output_tokens=100))


@pytest.fixture
def env(tmp_path, memory_keyring, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    cfg_path = data / "config.toml"
    cfg_path.write_text(CONFIG.format(data_dir=data))
    store_ = TokenStore("svc-cli-scheduled")
    for k in ("twin_a", "twin_b"):
        store_.save(k, TokenSet("A", "R", datetime(2099, 1, 1, tzinfo=UTC), f"fid-{k}", "s", {}))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_LOG", raising=False)
    memory_keyring.set_password("nicu-dashboard-anthropic", "api-key", KEY)
    state = {"now": NOW, "pulled": [], "clients": []}
    monkeypatch.setattr(cli, "_now", lambda: state["now"])
    clock = {"t": 0.0}
    state["sleeps"] = []

    def fake_sleep(seconds):  # the scheduled lock wait never really sleeps
        state["sleeps"].append(seconds)
        clock["t"] += seconds

    monkeypatch.setattr(cli, "_sleep", fake_sleep)
    monkeypatch.setattr(cli, "_monotonic", lambda: clock["t"])
    monkeypatch.setattr(sync_mod, "discover", lambda http, base: EP)

    def pull(client, fid, **kw):
        state["pulled"].append(fid)
        return PullResult([], [])

    monkeypatch.setattr(sync_mod, "pull_patient", pull)

    def factory(key):
        state["clients"].append(Client())
        return state["clients"][-1]

    monkeypatch.setattr(notes, "make_anthropic_client", factory)
    state.update(cfg=str(cfg_path), data=data)
    return state


def _run(env, ago_min, *statuses):
    conn = connect(env["data"])
    at = env["now"] - timedelta(minutes=ago_min)
    run_id = start_run(conn, "pipeline", at)
    for key, st in zip(("twin_a", "twin_b"), statuses, strict=False):
        record_patient_result(conn, run_id, key, PatientResult(status=st))
    finish_run(conn, run_id, at)
    conn.close()


def _fresh(env):
    _run(env, 10, "ok", "ok")  # a pipeline run 10 minutes ago


def _assert_clean(text):
    assert "twin_" not in text and "Twin " not in text and KEY not in text
    assert not re.search(r"\d{4}-\d{2}|\d{1,2}:\d{2}", text)


def test_fresh_prints_one_line_and_makes_no_call(env, capsys):
    _run(env, 100, "ok", "ok")
    assert main(["pipeline", "--if-stale", "110", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert len(out.strip().splitlines()) == 1 and "fresh" in out
    assert env["pulled"] == []
    assert connect(env["data"]).execute("SELECT count(*) FROM sync_runs").fetchone()[0] == 1
    _assert_clean(out)


def test_stale_runs_the_pipeline(env, capsys):
    _run(env, 120, "ok", "ok")
    assert main(["pipeline", "--if-stale", "110", "--config", env["cfg"]]) == 0
    assert sorted(env["pulled"]) == ["fid-twin_a", "fid-twin_b"]
    assert "fresh" not in capsys.readouterr().out


def test_no_prior_run_is_stale(env):
    assert main(["pipeline", "--if-stale", "110", "--config", env["cfg"]]) == 0
    assert len(env["pulled"]) == 2


def test_partial_counts_as_good_failed_does_not(env, capsys):
    _run(env, 30, "ok", "error")  # partial
    assert main(["pipeline", "--if-stale", "110", "--config", env["cfg"]]) == 0
    assert "fresh" in capsys.readouterr().out and env["pulled"] == []
    _run(env, 5, "error", "error")  # newer but failed: the partial run still counts
    assert main(["pipeline", "--if-stale", "20", "--config", env["cfg"]]) == 0
    assert len(env["pulled"]) == 2  # 30 min old partial run is stale for 20


def test_all_patients_need_login(env, capsys):
    _run(env, 300, "auth_expired", "auth_expired")
    assert main(["pipeline", "--if-stale", "110", "--yes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert "needs login" in out
    assert env["pulled"] == [] and env["clients"] == []
    assert connect(env["data"]).execute("SELECT count(*) FROM sync_runs").fetchone()[0] == 1
    _assert_clean(out)


def test_one_patient_needs_login_the_other_still_syncs(env, capsys):
    _run(env, 300, "auth_expired", "ok")
    assert main(["pipeline", "--if-stale", "110", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert env["pulled"] == ["fid-twin_b"]
    assert "needs login" in out and "twin_b: updated" in out
    assert "twin_a: updated" not in out


def test_lock_held_scheduled_exits_zero_busy_interactive_exits_three(env, capsys):
    _add_notes(env, datetime(2026, 12, 18, 5, 0, tzinfo=PT))
    env["now"] = datetime(2026, 12, 18, 9, 0, tzinfo=PT)
    with file_lock(env["data"] / LOCK_NAME):
        assert main(["pipeline", "--if-stale", "110", "--config", env["cfg"]]) == 0
        assert capsys.readouterr().out.strip() == "busy"
        assert main(["pipeline", "--config", env["cfg"]]) == 3
        capsys.readouterr()
        env["now"] = datetime(2026, 12, 18, 11, 0, tzinfo=PT)  # past the 10:30 wait cutoff
        assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
        assert capsys.readouterr().out.strip() == "busy"
        assert main(["summarize", "--yes", "--config", env["cfg"]]) == 3
    assert env["pulled"] == [] and env["clients"] == []


def _add_notes(env, at):
    conn = connect(env["data"])
    for k in ("twin_a", "twin_b"):
        conn.execute(
            "INSERT INTO notes (patient_key, doc_id, doc_version, written_at, type_label,"
            " api_role_code, api_role_label, status, text, text_hash)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (k, "n1", "1", at.isoformat(), "Progress Notes", "2080N0001X", "Physician", "ok",
             "Sentinel note text", "h"))
    conn.commit()
    conn.close()


def _calls(env):
    return sum(c.calls for c in env["clients"])


def test_if_due_gates_at_0730_pt(env, capsys):
    _add_notes(env, datetime(2026, 12, 18, 5, 0, tzinfo=PT))
    env["now"] = datetime(2026, 12, 18, 7, 29, tzinfo=PT)
    _fresh(env)
    assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert "not due" in out and _calls(env) == 0 and env["clients"] == []
    _assert_clean(out)
    env["now"] = datetime(2026, 12, 18, 7, 30, tzinfo=PT)
    _fresh(env)
    assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
    assert _calls(env) == 2


def test_if_due_not_due_when_summary_exists_or_no_new_notes(env, capsys):
    _add_notes(env, datetime(2026, 12, 18, 5, 0, tzinfo=PT))
    env["now"] = datetime(2026, 12, 18, 9, 0, tzinfo=UTC).astimezone(PT).replace(hour=9)
    _fresh(env)
    assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
    assert _calls(env) == 2
    assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
    assert _calls(env) == 2 and "not due" in capsys.readouterr().out
    env["now"] = env["now"] + timedelta(days=1)  # new day, but no new note
    _fresh(env)
    assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
    assert _calls(env) == 2


def test_if_due_with_utc_now_and_needs_login_still_summarizes(env):
    _run(env, 300, "auth_expired", "auth_expired")
    _add_notes(env, datetime(2026, 12, 18, 5, 0, tzinfo=PT))
    env["now"] = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)  # 08:00 PST
    assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
    assert _calls(env) == 2
    conn = connect(env["data"])
    assert store.latest(conn, "twin_a") is not None


def test_if_due_without_yes_is_an_estimate_only(env, capsys):
    _add_notes(env, datetime(2026, 12, 18, 5, 0, tzinfo=PT))
    env["now"] = datetime(2026, 12, 18, 9, 0, tzinfo=PT)
    _fresh(env)
    assert main(["summarize", "--if-due", "--config", env["cfg"]]) == 0
    assert env["clients"] == [] and "--yes" in capsys.readouterr().out


# --- I3: the scheduled pipeline waits for the lock; summarize waits for fresh data ----------------


class _HeldLock:
    """Holds the shared lock until `release_after` sleeps have happened."""

    def __init__(self, env, monkeypatch, release_after):
        self.cm = file_lock(env["data"] / LOCK_NAME)
        self.cm.__enter__()
        self.open = True
        real = cli._sleep
        n = {"n": 0}

        def sleep(s):
            real(s)
            n["n"] += 1
            if self.open and release_after is not None and n["n"] >= release_after:
                self.release()

        monkeypatch.setattr(cli, "_sleep", sleep)

    def release(self):
        if self.open:
            self.cm.__exit__(None, None, None)
            self.open = False


def test_scheduled_pipeline_polls_the_lock_then_runs(env, capsys, monkeypatch):
    held = _HeldLock(env, monkeypatch, release_after=2)  # e.g. a summarize holds it
    try:
        assert main(["pipeline", "--if-stale", "110", "--config", env["cfg"]]) == 0
    finally:
        held.release()
    out = capsys.readouterr().out
    assert "busy" not in out and env["sleeps"] == [5, 5]
    assert sorted(env["pulled"]) == ["fid-twin_a", "fid-twin_b"]


def test_scheduled_pipeline_lock_never_released_ends_busy_after_10_minutes(
    env, capsys, monkeypatch
):
    held = _HeldLock(env, monkeypatch, release_after=None)
    try:
        assert main(["pipeline", "--if-stale", "110", "--config", env["cfg"]]) == 0
    finally:
        held.release()
    assert capsys.readouterr().out.strip() == "busy"
    assert set(env["sleeps"]) == {5} and sum(env["sleeps"]) == 600
    assert env["pulled"] == []


def test_scheduled_pipeline_rechecks_freshness_after_waiting(env, capsys, monkeypatch):
    """The holder was another pipeline that finished while we waited: nothing left to do."""
    held = _HeldLock(env, monkeypatch, release_after=1)
    real = cli._sleep

    def sleep_then_finish(s):
        real(s)
        _fresh(env)  # the other run recorded a good pipeline run

    monkeypatch.setattr(cli, "_sleep", sleep_then_finish)
    try:
        assert main(["pipeline", "--if-stale", "110", "--config", env["cfg"]]) == 0
    finally:
        held.release()
    assert capsys.readouterr().out.strip() == "fresh: no run needed."
    assert env["pulled"] == []


def test_interactive_pipeline_never_waits_for_the_lock(env, capsys):
    with file_lock(env["data"] / LOCK_NAME):
        assert main(["pipeline", "--config", env["cfg"]]) == 3
    assert env["sleeps"] == []


def test_summarize_waits_for_the_pipeline_before_1030(env, capsys):
    _add_notes(env, datetime(2026, 12, 18, 5, 0, tzinfo=PT))
    env["now"] = datetime(2026, 12, 18, 8, 30, tzinfo=PT)
    _run(env, 300, "ok", "ok")  # pipeline is stale
    assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
    assert capsys.readouterr().out.strip() == "not due: waiting for update"
    assert env["clients"] == []
    env["now"] = datetime(2026, 12, 18, 10, 29, tzinfo=PT)
    assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
    assert env["clients"] == []
    env["now"] = datetime(2026, 12, 18, 10, 30, tzinfo=PT)  # cutoff: summarize anyway
    assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
    assert _calls(env) == 2


def test_summarize_does_not_wait_when_a_patient_needs_login(env, capsys):
    _add_notes(env, datetime(2026, 12, 18, 5, 0, tzinfo=PT))
    _run(env, 300, "auth_expired", "ok")
    env["now"] = datetime(2026, 12, 18, 8, 30, tzinfo=PT)
    assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
    assert _calls(env) == 2


def test_summarize_with_a_fresh_pipeline_does_not_wait(env):
    _add_notes(env, datetime(2026, 12, 18, 5, 0, tzinfo=PT))
    env["now"] = datetime(2026, 12, 18, 8, 30, tzinfo=PT)
    _fresh(env)
    assert main(["summarize", "--if-due", "--yes", "--config", env["cfg"]]) == 0
    assert _calls(env) == 2


def test_summarize_if_due_rejects_force(env, capsys):
    assert main(["summarize", "--if-due", "--force", "--config", env["cfg"]]) == 2
    assert "--force" in capsys.readouterr().out


# --- I6: a missing or unreadable key never stops the scheduled sync ------------------------------


def test_scheduled_run_with_unreadable_key_still_syncs_and_skips_extraction(
    env, capsys, monkeypatch
):
    def boom():
        raise RuntimeError("SECRET-KEYCHAIN-TEXT")

    monkeypatch.setattr(notes, "resolve_api_key", boom)
    # exit 1 after the sync and rebuild, so `service status` shows the problem
    assert main(["pipeline", "--if-stale", "110", "--yes", "--config", env["cfg"]]) == 1
    out = capsys.readouterr().out
    assert sorted(env["pulled"]) == ["fid-twin_a", "fid-twin_b"] and env["clients"] == []
    assert cli.KEY_PROBLEM_LINE in out and "RuntimeError" in out
    assert "SECRET-KEYCHAIN-TEXT" not in out and "Re-run with --yes" not in out
    assert connect(env["data"]).execute("SELECT count(*) FROM sync_runs").fetchone()[0] == 1


def test_scheduled_run_with_missing_key_still_syncs(env, capsys, monkeypatch):
    monkeypatch.setattr(notes, "resolve_api_key", lambda: None)
    assert main(["pipeline", "--if-stale", "110", "--yes", "--config", env["cfg"]]) == 1
    out = capsys.readouterr().out
    assert len(env["pulled"]) == 2 and env["clients"] == []
    assert cli.KEY_PROBLEM_LINE in out
    conn = connect(env["data"])
    assert has_notice(conn, NOTICE_NO_KEY)  # the web status shows a calm note
    assert conn.execute("SELECT status FROM sync_runs").fetchone()[0] == "ok"
    monkeypatch.setattr(notes, "resolve_api_key", lambda: KEY)  # key is back: next run clears it
    env["now"] = env["now"] + timedelta(hours=3)
    assert main(["pipeline", "--if-stale", "110", "--yes", "--config", env["cfg"]]) == 0
    assert not has_notice(connect(env["data"]), NOTICE_NO_KEY)


def test_scheduled_missing_key_with_failed_sync_still_exits_nonzero(env, monkeypatch, capsys):
    monkeypatch.setattr(notes, "resolve_api_key", lambda: None)

    def pull(client, fid, **kw):
        raise RuntimeError("down")

    monkeypatch.setattr(sync_mod, "pull_patient", pull)
    assert main(["pipeline", "--if-stale", "110", "--yes", "--config", env["cfg"]]) == 1


def test_interactive_missing_key_still_refuses_before_any_sync(env, monkeypatch, capsys):
    monkeypatch.setattr(notes, "resolve_api_key", lambda: None)
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 2
    assert env["pulled"] == []


def test_scheduled_run_that_discovers_auth_expired_exits_zero(env, monkeypatch, capsys):
    def pull(client, fid, **kw):
        if fid == "fid-twin_a":
            from nicu.fhir.oauth import AuthExpired

            raise AuthExpired()
        return PullResult([], [])

    monkeypatch.setattr(sync_mod, "pull_patient", pull)
    assert main(["pipeline", "--if-stale", "110", "--config", env["cfg"]]) == 0
    assert "auth_expired" in capsys.readouterr().out


def _waiting_note(env, key="twin_a"):
    conn = connect(env["data"])
    conn.execute("INSERT INTO notes (patient_key, doc_id, doc_version, written_at, type_label, text, status)"
                 " VALUES (?,'w1',1,'2026-01-02T00:00:00+00:00','N','Invented note.','ok')", (key,))
    conn.commit()
    conn.close()


def test_fresh_data_with_unread_notes_still_runs(env):
    """A sign-in syncs without reading notes; the next slot must read them (2026-12-22)."""
    _fresh(env)
    _waiting_note(env)
    assert main(["pipeline", "--if-stale", "110", "--yes", "--config", env["cfg"]]) == 0
    assert sorted(env["pulled"]) == ["fid-twin_a", "fid-twin_b"]


def test_unread_notes_do_not_matter_when_notes_are_not_sent(env, capsys):
    _fresh(env)
    _waiting_note(env)
    assert main(["pipeline", "--if-stale", "110", "--config", env["cfg"]]) == 0
    assert "fresh" in capsys.readouterr().out and env["pulled"] == []
