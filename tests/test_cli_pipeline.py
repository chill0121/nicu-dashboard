"""`nicu pipeline` and `nicu derived-report`: counts and class names only. No network."""

import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import nicu.sync as sync_mod
from nicu import cli
from nicu.cli import main
from nicu.fhir.oauth import SmartEndpoints
from nicu.fhir.pull import PullResult
from nicu.locking import file_lock
from nicu.secrets import TokenSet, TokenStore
from nicu.store.db import connect
from nicu.synthetic.fake_client import SyntheticFactsClient
from nicu.synthetic.generator import TIMEZONE, generate_stay
from nicu.tools import notes

SENTINEL = "Jane Sentinelperson"
KEY = "sk-ant-PIPESECRET-123456"
EP = SmartEndpoints(authorize="https://x.test/a", token="https://x.test/t")
_END = datetime.now(UTC).astimezone(ZoneInfo(TIMEZONE)).date() - timedelta(days=1)
STAY = generate_stay(days=5, end_date=_END)
N_NOTES = sum(
    1 for rs in STAY.resources.values() for r in rs if r["resourceType"] == "DocumentReference"
)

CONFIG = """
data_dir = "{data_dir}"
keychain_service = "svc-cli-pipeline"
{ai}
[fhir]
base_url = "https://fhir.example.test/R4/"
client_id = "c"
redirect_uri = "http://127.0.0.1:8765/callback"
scopes = "openid"

[[patients]]
key = "twin_a"
label = "Twin A"
birth_date = 2026-01-01
ga_weeks = 30
ga_days = 0

[[patients]]
key = "twin_b"
label = "Twin B"
birth_date = 2026-01-01
ga_weeks = 30
ga_days = 0
"""


@pytest.fixture
def env(tmp_path, memory_keyring, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    cfg_path = data / "config.toml"

    def write_config(ai=""):
        cfg_path.write_text(CONFIG.format(data_dir=data, ai=ai))

    write_config()
    store = TokenStore("svc-cli-pipeline")
    for key in ("twin_a", "twin_b"):
        store.save(key, TokenSet("A", "R", datetime(2099, 1, 1, tzinfo=UTC), f"fid-{key}", "s", {}))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_LOG", raising=False)
    memory_keyring.set_password("nicu-dashboard-anthropic", "api-key", KEY)
    failing: set[str] = set()

    def pull(client, fid, **kw):
        key = fid.removeprefix("fid-")
        if key in failing:
            raise RuntimeError(f"boom {SENTINEL} {KEY}")
        return PullResult(list(STAY.resources[key]), [])

    monkeypatch.setattr(sync_mod, "discover", lambda http, base: EP)
    monkeypatch.setattr(sync_mod, "pull_patient", pull)
    made: list = []

    def factory(key):
        assert key.reveal() == KEY
        client = SyntheticFactsClient(STAY)
        made.append(client)
        return client

    monkeypatch.setattr(notes, "make_anthropic_client", factory)
    return {"cfg": str(cfg_path), "data": data, "made": made, "failing": failing,
            "write_config": write_config}


def _calls(env) -> int:
    return sum(c.messages.calls for c in env["made"])


def _assert_clean(text: str):
    assert SENTINEL not in text and "Sentinelperson" not in text and "boom" not in text
    assert KEY not in text and "PIPESECRET" not in text
    assert "Twin " not in text and "-doc-" not in text and "fid-" not in text
    assert not re.search(r"\d{4}-\d{2}", text), "absolute date"
    assert not re.search(r"\d{1,2}:\d{2}", text), "clock time"


def test_pipeline_without_yes_estimates_and_makes_no_calls(env, capsys):
    assert main(["pipeline", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert env["made"] == [] and _calls(env) == 0
    assert f"pending notes: {N_NOTES}" in out
    assert "estimated cost: $" in out and "--yes" in out
    assert "twin_a: updated" in out and "twin_b: updated" in out
    _assert_clean(out)


def test_pipeline_without_yes_needs_no_api_key(env, capsys, memory_keyring):
    memory_keyring.delete_password("nicu-dashboard-anthropic", "api-key")
    assert main(["pipeline", "--config", env["cfg"]]) == 0


def test_pipeline_with_yes_extracts_then_second_run_sends_nothing(env, capsys):
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert _calls(env) == N_NOTES
    assert f"ok={N_NOTES}" in out and "guard drops:" in out and "derived rows (updated patients):" in out
    _assert_clean(out)
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert _calls(env) == N_NOTES
    assert "pending notes: 0" in out
    _assert_clean(out)


def test_skip_extract_with_yes_makes_no_calls(env, capsys):
    assert main(["pipeline", "--yes", "--skip-extract", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert env["made"] == [] and "extraction skipped" in out


def test_max_notes_option(env, capsys):
    assert main(["pipeline", "--yes", "--max-notes", "2", "--config", env["cfg"]]) == 0
    assert _calls(env) == 2
    assert main(["pipeline", "--max-notes", "0", "--config", env["cfg"]]) == 2


def test_cost_cap_is_reported(env, capsys):
    env["write_config"]("[ai]\nmax_usd_per_run = 0.1\n")
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert 0 < _calls(env) < N_NOTES
    assert "cost cap reached" in out
    _assert_clean(out)


def test_sync_failure_prints_only_counts_and_class_names(env, capsys):
    env["failing"].add("twin_a")
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 1
    out = capsys.readouterr().out
    assert "twin_a: kept previous data (sync error)" in out
    assert "RuntimeError" in out
    assert "twin_b: updated" in out
    _assert_clean(out)


def test_unexpected_error_prints_class_name_only(env, capsys, monkeypatch):
    def boom(*a, **kw):
        raise ValueError(f"{SENTINEL} {KEY}")

    monkeypatch.setattr(cli, "run_pipeline", boom)
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 1
    captured = capsys.readouterr()
    assert "ValueError" in captured.out
    _assert_clean(captured.out + captured.err)


def test_client_error_prints_class_name_only(env, capsys, monkeypatch):
    def boom(key):
        raise RuntimeError(f"bad {key.reveal()} {SENTINEL}")

    monkeypatch.setattr(notes, "make_anthropic_client", boom)
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 1
    captured = capsys.readouterr()
    assert "RuntimeError" in captured.out
    _assert_clean(captured.out + captured.err)


def test_missing_api_key_with_yes_stops_before_sync(env, capsys, memory_keyring):
    memory_keyring.delete_password("nicu-dashboard-anthropic", "api-key")
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 2
    out = capsys.readouterr().out
    assert "API key" in out
    assert connect(env["data"]).execute("SELECT count(*) FROM sync_runs").fetchone()[0] == 0


def test_debug_logging_refused_with_yes(env, capsys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_LOG", "debug")
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 2
    assert env["made"] == []


def test_lock_held_exits_3(env, capsys):
    with file_lock(env["data"] / "sync.lock"):
        assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 3
        assert main(["sync", "--config", env["cfg"]]) == 3
    assert "already running" in capsys.readouterr().out
    assert env["made"] == []


def test_keyboard_interrupt_reports_counts(env, capsys, monkeypatch):
    def factory(key):
        client = SyntheticFactsClient(STAY)

        def stop(**kw):
            raise KeyboardInterrupt

        client.messages.create = stop
        return client

    monkeypatch.setattr(notes, "make_anthropic_client", factory)
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 130
    out = capsys.readouterr().out
    assert "Interrupted" in out and "usd=$" in out
    _assert_clean(out)


def test_derived_report_cli_is_clean_and_makes_no_calls(env, capsys, monkeypatch):
    main(["pipeline", "--yes", "--config", env["cfg"]])
    capsys.readouterr()

    def forbid(key):
        raise AssertionError("no client in derived-report")

    monkeypatch.setattr(notes, "make_anthropic_client", forbid)
    assert main(["derived-report", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert "twin_a:" in out and "brady per day" in out and "guard drops" in out
    oks = [int(m) for m in re.findall(r"extraction: ok=(\d+)", out)]
    assert sum(oks) == N_NOTES
    _assert_clean(out)


# --- fix round ---------------------------------------------------------------------
def _fake_factory(monkeypatch, behaviour):
    from notes_fakes import FakeClient

    made = []

    def factory(key):
        made.append(FakeClient(behaviour))
        return made[-1]

    monkeypatch.setattr(notes, "make_anthropic_client", factory)
    return made


def _http_error(cls, code):
    import httpx2

    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    msg = f"{SENTINEL} {KEY}"
    return cls(msg, response=httpx2.Response(code, request=req), body={"error": msg})


def test_all_calls_failing_exits_1(env, capsys, monkeypatch):
    import anthropic

    made = _fake_factory(monkeypatch, lambda kw: _http_error(anthropic.BadRequestError, 400))
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 1
    out = capsys.readouterr().out
    assert len(made[0].messages.calls) == N_NOTES  # 400 is note-specific: no early stop
    assert "No note came back ok" in out and "BadRequestError/400" in out
    _assert_clean(out)


def test_auth_failure_stops_at_once_with_fixed_message(env, capsys, monkeypatch):
    import anthropic

    made = _fake_factory(monkeypatch, lambda kw: _http_error(anthropic.AuthenticationError, 401))
    env["write_config"]("[ai]\nmax_workers = 1\n")
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 1
    out = capsys.readouterr().out
    assert len(made[0].messages.calls) == 1
    assert "authentication failed (HTTP 401)" in out
    _assert_clean(out)


def test_partial_success_exits_0(env, capsys, monkeypatch):
    import anthropic

    real = SyntheticFactsClient(STAY)
    state = {"n": 0}

    def behaviour(kw):
        state["n"] += 1
        if state["n"] == 1:
            return _http_error(anthropic.BadRequestError, 400)
        return real.messages.create(**kw)

    _fake_factory(monkeypatch, behaviour)
    assert main(["pipeline", "--yes", "--config", env["cfg"]]) == 0


def test_fact_rebuild_failure_says_partly_updated(env, capsys, monkeypatch):
    import nicu.pipeline as pipeline_mod

    def boom(conn, key):
        raise ValueError(SENTINEL)

    monkeypatch.setattr(pipeline_mod, "rebuild_fact_tables", boom)
    assert main(["pipeline", "--config", env["cfg"]]) == 1
    out = capsys.readouterr().out
    assert "twin_a: derived tables partly updated (fact rebuild failed: ValueError)" in out
    _assert_clean(out)


def test_sync_error_text_that_is_not_a_class_name_is_redacted(env, capsys, monkeypatch):
    from nicu.store.runs import PatientResult

    def fake(cfg, conn, store, http, endpoints, key, now, full_binaries=False):
        return PatientResult(status="error", error=f"{SENTINEL} 2031-03-30")

    monkeypatch.setattr(sync_mod, "_sync_patient", fake)
    assert main(["pipeline", "--config", env["cfg"]]) == 1
    out = capsys.readouterr().out
    assert "error=(redacted)" in out
    _assert_clean(out)


def test_derived_report_error_prints_class_name_only(env, capsys, monkeypatch):
    from nicu.tools import derived_report

    def boom(*a, **kw):
        raise ValueError(f"Invalid isoformat string: '2031-03-30T10:00' {SENTINEL}")

    monkeypatch.setattr(derived_report, "build", boom)
    assert main(["derived-report", "--config", env["cfg"]]) == 1
    captured = capsys.readouterr()
    assert "ValueError" in captured.out
    _assert_clean(captured.out + captured.err)
