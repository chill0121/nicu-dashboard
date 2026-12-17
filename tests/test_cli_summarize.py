"""`nicu summarize`: counts only, fake client, no network."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from nicu.cli import main
from nicu.locking import file_lock
from nicu.pipeline import LOCK_NAME
from nicu.store.db import connect
from nicu.summary import store
from nicu.tools import notes

SECRET_TEXT = "Sentinel note text 42"
KEY = "sk-ant-SUMSECRET-123456"
CONFIG = """
data_dir = "{data_dir}"
keychain_service = "svc-cli-summarize"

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


def _body():
    return json.dumps({"progress": [{"text": "Doing well.", "refs": ["note:n1"]}],
                       "concerns": [], "goals": [], "questions_for_team": []})


class Client:
    def __init__(self, fail=False):
        self.calls = 0
        self.fail = fail
        self.messages = self

    def create(self, **kw):
        self.calls += 1
        if self.fail:
            raise RuntimeError(SECRET_TEXT + KEY)
        return SimpleNamespace(
            stop_reason="end_turn", content=[SimpleNamespace(type="text", text=_body())],
            usage=SimpleNamespace(input_tokens=500, output_tokens=100))


@pytest.fixture
def env(tmp_path, memory_keyring, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    cfg_path = data / "config.toml"
    cfg_path.write_text(CONFIG.format(data_dir=data))
    conn = connect(data)
    now = datetime.now(UTC).isoformat()
    for k in ("twin_a", "twin_b"):
        conn.execute(
            "INSERT INTO notes (patient_key, doc_id, doc_version, written_at, type_label,"
            " api_role_code, api_role_label, status, text, text_hash)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (k, "n1", "1", now, "Progress Notes", "2080N0001X", "Physician", "ok",
             SECRET_TEXT, "h"))
    conn.commit()
    conn.close()
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_LOG", raising=False)
    memory_keyring.set_password("nicu-dashboard-anthropic", "api-key", KEY)
    made = []

    def factory(key):
        assert key.reveal() == KEY
        made.append(Client(fail=env_state["fail"]))
        return made[-1]

    env_state = {"fail": False}
    monkeypatch.setattr(notes, "make_anthropic_client", factory)
    return {"cfg": str(cfg_path), "data": data, "made": made, "state": env_state}


def _calls(env):
    return sum(c.calls for c in env["made"])


def _clean(out):
    for bad in (SECRET_TEXT, KEY, "SUMSECRET", "Doing well", "Twin "):
        assert bad not in out


def test_without_yes_prints_estimate_and_makes_no_call(env, capsys, memory_keyring):
    memory_keyring.delete_password("nicu-dashboard-anthropic", "api-key")
    assert main(["summarize", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert env["made"] == [] and "twin_a" in out and "twin_b" in out
    assert "input tokens" in out and "$" in out and "--yes" in out
    _clean(out)


def test_estimate_names_the_skip_reason(env, capsys):
    assert main(["summarize", "--yes", "--patient", "twin_a", "--config", env["cfg"]]) == 0
    capsys.readouterr()
    assert main(["summarize", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert "skip: skipped_exists" in out and "twin_b" in out
    assert _calls(env) == 1


def test_yes_runs_prints_counts_only_and_stores(env, capsys):
    assert main(["summarize", "--yes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert _calls(env) == 2
    assert "twin_a: ok" in out and "twin_b: ok" in out and "tokens" in out and "usd" in out
    _clean(out)
    conn = connect(env["data"])
    assert store.latest(conn, "twin_a").facts.progress[0].text == "Doing well."
    assert main(["summarize", "--yes", "--config", env["cfg"]]) == 0
    assert _calls(env) == 2 and "skipped_exists" in capsys.readouterr().out


def test_force_resends(env, capsys):
    main(["summarize", "--yes", "--config", env["cfg"]])
    assert main(["summarize", "--yes", "--force", "--patient", "twin_b",
                 "--config", env["cfg"]]) == 0
    assert _calls(env) == 3


def test_unknown_patient(env, capsys):
    assert main(["summarize", "--patient", "nope", "--config", env["cfg"]]) == 2


def test_all_calls_failing_exits_1_and_prints_no_error_text(env, capsys):
    env["state"]["fail"] = True
    assert main(["summarize", "--yes", "--config", env["cfg"]]) == 1
    out = capsys.readouterr().out
    assert "api_error" in out
    _clean(out)


def test_refuses_with_debug_logging(env, capsys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_LOG", "debug")
    assert main(["summarize", "--yes", "--config", env["cfg"]]) == 2
    assert env["made"] == [] and "ANTHROPIC_LOG" in capsys.readouterr().out


def test_no_api_key(env, capsys, memory_keyring):
    memory_keyring.delete_password("nicu-dashboard-anthropic", "api-key")
    assert main(["summarize", "--yes", "--config", env["cfg"]]) == 2
    assert env["made"] == []


def test_key_read_failure_prints_class_only(env, capsys, monkeypatch):
    def boom():
        raise RuntimeError(KEY)

    monkeypatch.setattr(notes, "resolve_api_key", boom)
    assert main(["summarize", "--yes", "--config", env["cfg"]]) == 1
    _clean(capsys.readouterr().out)


def test_lock_held_exits_3(env, capsys):
    with file_lock(env["data"] / LOCK_NAME):
        assert main(["summarize", "--yes", "--config", env["cfg"]]) == 3
    assert _calls(env) == 0 and "already running" in capsys.readouterr().out


def test_budget_stop_is_counted_not_failed(env, capsys):
    path = env["data"] / "config.toml"
    path.write_text(path.read_text().replace(
        "[fhir]", "[ai]\nsummary_max_usd_per_run = 0.0001\n\n[fhir]"))
    assert main(["summarize", "--yes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert _calls(env) == 0 and "budget_stop" in out
