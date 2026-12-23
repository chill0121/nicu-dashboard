from datetime import UTC, datetime

import pytest
from test_cli_wipe import CONFIG

from nicu import cli
from nicu.fhir.oauth import LoginError
from nicu.secrets import TokenSet, TokenStore

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _tokens(access, patient):
    return TokenSet(access, "R-" + access, NOW, patient, "openid")


@pytest.fixture
def cfg_path(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    path = data / "config.toml"
    path.write_text(CONFIG.format(data_dir=data))
    return path


def _login_as(tokens):
    def fake(cfg, store, key, **kw):
        store.save(key, tokens)
        return tokens

    return fake


def test_auth_success(cfg_path, memory_keyring, monkeypatch, capsys, pulled):
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("A1", "FID-1")))
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 0
    assert TokenStore("svc-wipe").load("twin_a").access_token == "A1"


def test_auth_same_patient_as_other_key_is_rejected(
    cfg_path, memory_keyring, monkeypatch, capsys
):
    store = TokenStore("svc-wipe")
    store.save("twin_a", _tokens("A-OLD", "FID-SAME"))
    store.save("twin_b", _tokens("B-OLD", "FID-B"))
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("B-NEW", "FID-SAME")))
    rc = cli.main(["auth", "twin_b", "--config", str(cfg_path)])
    out = capsys.readouterr().out
    assert rc != 0
    assert "same patient as twin_a" in out and "pick the other twin" in out
    assert "FID" not in out
    assert store.load("twin_b").access_token == "B-OLD"  # previous restored
    assert store.load("twin_a").access_token == "A-OLD"


def test_auth_same_patient_without_previous_deletes_new(
    cfg_path, memory_keyring, monkeypatch, capsys
):
    store = TokenStore("svc-wipe")
    store.save("twin_a", _tokens("A-OLD", "FID-SAME"))
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("B-NEW", "FID-SAME")))
    assert cli.main(["auth", "twin_b", "--config", str(cfg_path)]) != 0
    assert store.load("twin_b") is None


def test_auth_failure_messages(cfg_path, memory_keyring, monkeypatch, capsys):
    def boom(exc):
        def fake(*a, **kw):
            raise exc

        return fake

    monkeypatch.setattr(cli, "run_local_login", boom(LoginError("no patient selected")))
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 1
    assert "no patient selected" in capsys.readouterr().out

    monkeypatch.setattr(cli, "run_local_login", boom(RuntimeError("SECRET-TEXT https://u")))
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 1
    out = capsys.readouterr().out
    assert "RuntimeError" in out and "SECRET-TEXT" not in out


# --- sync after a successful login (plan 4 task 3) --------------------------------------------
import nicu.sync as sync_mod
from nicu.fhir.oauth import SmartEndpoints
from nicu.fhir.pull import PullResult
from nicu.locking import file_lock
from nicu.pipeline import LOCK_NAME
from nicu.schedule import needs_login
from nicu.store.db import connect
from nicu.store.runs import PatientResult, finish_run, record_patient_result, start_run

EP = SmartEndpoints(authorize="https://x.test/a", token="https://x.test/t")


@pytest.fixture
def pulled(monkeypatch):
    """Fake hospital: discovery and pulls never touch the network."""
    calls = []
    monkeypatch.setattr(sync_mod, "discover", lambda http, base: EP)

    def pull(client, fid, **kw):
        calls.append(fid)
        return PullResult([], [])

    monkeypatch.setattr(sync_mod, "pull_patient", pull)
    return calls


def _expire(data_dir, key="twin_a"):
    conn = connect(data_dir)
    run_id = start_run(conn, "pipeline", NOW)
    record_patient_result(conn, run_id, key, PatientResult(status="auth_expired"))
    finish_run(conn, run_id, NOW)
    conn.close()


def test_auth_syncs_only_that_patient_and_clears_needs_login(
    cfg_path, memory_keyring, monkeypatch, pulled, capsys
):
    data = cfg_path.parent
    _expire(data)
    conn = connect(data)
    assert needs_login(conn, "twin_a")
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("A1", "FID-1")))
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 0
    assert pulled == ["FID-1"]  # exactly one pull, for that patient only
    assert needs_login(conn, "twin_a") is False
    assert conn.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0] == 2
    conn.close()


def test_auth_follow_up_is_a_pipeline_run_without_extraction(
    cfg_path, memory_keyring, monkeypatch, pulled
):
    """I1: the follow-up rebuilds derived data and counts for freshness; no API spend."""
    from nicu.schedule import pipeline_is_fresh
    from nicu.tools import notes

    data = cfg_path.parent
    _expire(data)
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("A1", "FID-1")))
    monkeypatch.setattr(notes, "make_anthropic_client", lambda k: pytest.fail("no API client"))
    seen = {}
    real = cli.run_pipeline

    def spy(*a, **kw):
        seen.update(kw)
        return real(*a, **kw)

    monkeypatch.setattr(cli, "run_pipeline", spy)
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 0
    assert seen["skip_extract"] is True
    conn = connect(data)
    assert conn.execute(
        "SELECT trigger FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()[0] == "pipeline"
    assert pipeline_is_fresh(conn, datetime.now(UTC), 110)
    conn.close()


def test_auth_follow_up_refreshes_the_other_twin_too(cfg_path, memory_keyring, monkeypatch, pulled):
    """m1: a pipeline row makes the whole dashboard fresh, so the other twin must be updated
    too (when it has a sign-in and does not need one)."""
    data = cfg_path.parent
    _expire(data)
    TokenStore("svc-wipe").save("twin_b", _tokens("B1", "FID-2"))
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("A1", "FID-1")))
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 0
    assert sorted(pulled) == ["FID-1", "FID-2"]


def test_auth_follow_up_skips_a_twin_that_needs_login(cfg_path, memory_keyring, monkeypatch, pulled):
    data = cfg_path.parent
    conn = connect(data)
    run_id = start_run(conn, "pipeline", NOW)
    record_patient_result(conn, run_id, "twin_a", PatientResult(status="auth_expired"))
    record_patient_result(conn, run_id, "twin_b", PatientResult(status="auth_expired"))
    finish_run(conn, run_id, NOW)
    conn.close()
    TokenStore("svc-wipe").save("twin_b", _tokens("B1", "FID-2"))
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("A1", "FID-1")))
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 0
    assert pulled == ["FID-1"]


def test_failed_auth_runs_no_sync(cfg_path, memory_keyring, monkeypatch, pulled):
    def boom(*a, **kw):
        raise LoginError("nope")

    monkeypatch.setattr(cli, "run_local_login", boom)
    monkeypatch.setattr(cli, "run_pipeline", lambda *a, **k: pytest.fail("no sync"))
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 1
    assert pulled == []


def test_rejected_same_patient_runs_no_sync(cfg_path, memory_keyring, monkeypatch, pulled):
    TokenStore("svc-wipe").save("twin_a", _tokens("A-OLD", "FID-SAME"))
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("B", "FID-SAME")))
    assert cli.main(["auth", "twin_b", "--config", str(cfg_path)]) == 1
    assert pulled == []


def test_busy_lock_released_within_window_still_syncs(
    cfg_path, memory_keyring, monkeypatch, pulled, capsys
):
    data = cfg_path.parent
    _expire(data)
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("A1", "FID-1")))
    clock = {"t": 0.0}
    sleeps = []
    cm = file_lock(data / LOCK_NAME)
    cm.__enter__()  # another run holds the lock

    def fake_sleep(s):
        sleeps.append(s)
        clock["t"] += s
        if clock["t"] >= 6:
            cm.__exit__(None, None, None)

    monkeypatch.setattr(cli, "_sleep", fake_sleep)
    monkeypatch.setattr(cli, "_monotonic", lambda: clock["t"])
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 0
    assert sleeps == [2, 2, 2]
    assert pulled == ["FID-1"]
    assert needs_login(connect(data), "twin_a") is False


def test_lock_never_released_prints_fixed_line_and_fails(
    cfg_path, memory_keyring, monkeypatch, pulled, capsys
):
    data = cfg_path.parent
    _expire(data)
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("A1", "FID-1")))
    clock = {"t": 0.0}

    def fake_sleep(s):
        clock["t"] += s

    monkeypatch.setattr(cli, "_sleep", fake_sleep)
    monkeypatch.setattr(cli, "_monotonic", lambda: clock["t"])
    with file_lock(data / LOCK_NAME):
        rc = cli.main(["auth", "twin_a", "--config", str(cfg_path)])
    out = capsys.readouterr().out
    assert rc != 0
    assert cli.SYNC_NOT_RUN_LINE in out and "nicu pipeline --yes" in out
    assert 119 <= clock["t"] <= 122
    assert pulled == []
    assert needs_login(connect(data), "twin_a") is True


def test_interrupted_sync_prints_fixed_line_and_fails(
    cfg_path, memory_keyring, monkeypatch, capsys
):
    monkeypatch.setattr(cli, "run_local_login", _login_as(_tokens("A1", "FID-1")))

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "run_pipeline", interrupted)
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) != 0
    assert cli.SYNC_NOT_RUN_LINE in capsys.readouterr().out


def test_auth_prints_the_login_link_for_when_no_browser_opens(cfg_path, memory_keyring, monkeypatch, capsys, pulled):
    def fake(cfg, store, key, show_link=None, **kw):
        show_link("https://auth.example.test/authorize?x=1")
        raise LoginError("login timed out after 5 minutes")

    monkeypatch.setattr(cli, "run_local_login", fake)
    assert cli.main(["auth", "twin_a", "--config", str(cfg_path)]) == 1
    out = capsys.readouterr().out
    assert "If it does not open" in out and "https://auth.example.test/authorize?x=1" in out
