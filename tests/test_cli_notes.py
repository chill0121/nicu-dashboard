from datetime import UTC, datetime

import pytest
from notes_fakes import (
    NAME,
    SENTINELS,
    FakeClient,
    note_html,
    ok_payload,
    response,
    seed_note,
)

from nicu.cli import main
from nicu.store.db import connect
from nicu.tools import notes

T1 = datetime(2026, 2, 1, 12, tzinfo=UTC)
KEY = "sk-ant-CLISECRET-987654"
KEY_FRAGMENTS = (KEY[:8], KEY[-4:])

CONFIG = """
data_dir = "{data_dir}"
keychain_service = "svc-notes"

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
    cfg = data / "config.toml"
    cfg.write_text(CONFIG.format(data_dir=data))
    conn = connect(data)
    seed_note(conn, "twin_a", "n1", note_html(), T1)
    seed_note(conn, "twin_a", "n2", note_html("<p>two</p>"), T1)
    seed_note(conn, "twin_b", "m1", note_html("<p>three</p>"), T1)
    seed_note(conn, "twin_b", "big", "<p>" + "y" * (notes.MAX_NOTE_CHARS + 5) + "</p>", T1)
    conn.close()
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    memory_keyring.set_password("nicu-dashboard-anthropic", "api-key", KEY)
    made: list = []

    def factory(key):
        assert key.reveal() == KEY
        client = FakeClient(made_behaviour[0])
        made.append(client)
        return client

    made_behaviour = [lambda kw: response()]
    monkeypatch.setattr(notes, "make_anthropic_client", factory)
    return {"cfg": str(cfg), "data": data, "made": made, "behaviour": made_behaviour}


def _calls(env):
    return sum(len(c.messages.calls) for c in env["made"])


def _assert_clean(text):
    for s in SENTINELS:
        assert s.lower() not in text.lower()
    assert KEY not in text and "CLISECRET" not in text
    for frag in KEY_FRAGMENTS:
        assert frag not in text
    for bad in ("n1", "n2", "m1", "bin-", "2026"):
        assert bad not in text


def test_explore_without_yes_makes_no_calls(env, capsys):
    assert main(["explore-notes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert _calls(env) == 0
    assert "notes to send: 3" in out
    assert "too long (skipped): 1" in out
    assert "estimated input tokens:" in out and "estimated cost: $" in out
    assert "--yes" in out
    _assert_clean(out)


def test_explore_dry_run_cost_math(env, capsys, monkeypatch):
    main(["explore-notes", "--config", env["cfg"], "--patient", "twin_a", "--limit", "1"])
    out = capsys.readouterr().out
    assert "notes to send: 1" in out
    # 1 note: input chars/4 tokens; cost = in*4/1M + 1000*20/1M
    line = next(x for x in out.splitlines() if "estimated input tokens" in x)
    tokens = int(line.split(":")[1])
    cost_line = next(x for x in out.splitlines() if "estimated cost" in x)
    assert cost_line.strip() == f"estimated cost: ${tokens * 4 / 1e6 + 1000 * 20 / 1e6:.2f}"


def test_explore_with_yes_calls_once_per_note_and_prints_report(env, capsys):
    assert main(["explore-notes", "--yes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert _calls(env) == 3
    assert "progress:" in out
    assert "tokens: input=300 output=120" in out
    assert "twin_a:" in out and "twin_b:" in out and "__total__:" in out
    assert "ok=3" in out and "too_long=1" in out and "truncated=0" in out
    _assert_clean(out)
    # resume: nothing left to send
    assert main(["explore-notes", "--yes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert _calls(env) == 3
    assert "notes to send: 0" in out
    _assert_clean(out)


def test_explore_limit_and_patient(env, capsys):
    assert main(["explore-notes", "--yes", "--limit", "1", "--patient", "twin_a",
                 "--config", env["cfg"]]) == 0
    assert _calls(env) == 1


def test_explore_model_option_is_sent(env, capsys):
    main(["explore-notes", "--yes", "--model", "claude-test-model", "--limit", "1",
          "--config", env["cfg"]])
    call = env["made"][0].messages.calls[0]
    assert call["model"] == "claude-test-model"


def test_unknown_patient(env, capsys):
    assert main(["explore-notes", "--patient", "nobody", "--config", env["cfg"]]) == 2
    assert main(["notes-report", "--patient", "nobody", "--config", env["cfg"]]) == 2


def test_failures_do_not_abort_and_error_text_never_printed(env, capsys):
    import anthropic
    import httpx2

    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    seq = iter([
        anthropic.APIConnectionError(message=f"fail {NAME} {KEY}", request=req),
        response(stop_reason="refusal", text=""),
        response(text=f"garbage {NAME}"),
    ])
    env["behaviour"][0] = lambda kw: next(seq)
    assert main(["explore-notes", "--yes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert _calls(env) == 3
    assert "api_error=1" in out and "refused=1" in out and "invalid=1" in out
    _assert_clean(out)


def test_missing_api_key(env, capsys, memory_keyring):
    memory_keyring.delete_password("nicu-dashboard-anthropic", "api-key")
    assert main(["explore-notes", "--yes", "--config", env["cfg"]]) == 2
    out = capsys.readouterr().out
    assert "API key" in out and _calls(env) == 0


def test_client_construction_error_hides_key(env, capsys, monkeypatch):
    def boom(key):
        raise RuntimeError(f"bad key {key.reveal()} {NAME}")

    monkeypatch.setattr(notes, "make_anthropic_client", boom)
    assert main(["explore-notes", "--yes", "--config", env["cfg"]]) == 1
    captured = capsys.readouterr()
    _assert_clean(captured.out + captured.err)


def test_api_key_from_env_overrides(env, capsys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-key-XYZ")
    seen = []
    monkeypatch.setattr(notes, "make_anthropic_client", lambda k: seen.append(k.reveal()) or FakeClient())
    main(["explore-notes", "--yes", "--limit", "1", "--config", env["cfg"]])
    assert seen == ["env-key-XYZ"]
    captured = capsys.readouterr()
    for frag in ("env-key-XYZ", "env-key-", "-XYZ"):
        assert frag not in captured.out + captured.err


def test_notes_report_makes_no_api_calls(env, capsys, monkeypatch):
    main(["explore-notes", "--yes", "--config", env["cfg"]])
    capsys.readouterr()

    def forbid(key):
        raise AssertionError("no client in notes-report")

    monkeypatch.setattr(notes, "make_anthropic_client", forbid)
    assert main(["notes-report", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert "twin_a:" in out and "__total__:" in out and "ok=3" in out
    assert "kangaroo care=3" in out
    _assert_clean(out)


def test_notes_report_patient_filter(env, capsys):
    env["behaviour"][0] = lambda kw: response(payload=ok_payload())
    main(["explore-notes", "--yes", "--config", env["cfg"]])
    capsys.readouterr()
    assert main(["notes-report", "--patient", "twin_b", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert "twin_b:" in out and "twin_a:" not in out


def test_yes_refused_while_anthropic_log_debug(env, capsys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_LOG", "DEBUG")
    assert main(["explore-notes", "--yes", "--config", env["cfg"]]) == 2
    out = capsys.readouterr().out
    assert "ANTHROPIC_LOG" in out and _calls(env) == 0 and not env["made"]
    _assert_clean(out)


def _sdk_error(status=400):
    import anthropic
    import httpx2

    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.BadRequestError(
        f"bad {NAME}", response=httpx2.Response(status, request=req), body={"m": NAME}
    )


def test_cli_prints_api_error_kinds(env, capsys):
    seq = iter([response(), _sdk_error(), response()])
    env["behaviour"][0] = lambda kw: next(seq)
    assert main(["explore-notes", "--yes", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert "api errors: BadRequestError/400=1" in out
    _assert_clean(out)


def test_cli_reports_early_stop(env, capsys, tmp_path):
    from notes_fakes import seed_note as seed

    conn = connect(env["data"])
    for i in range(6):
        seed(conn, "twin_a", f"x{i}", f"<p>extra {i}</p>", T1)
    conn.close()
    env["behaviour"][0] = lambda kw: _sdk_error(401)
    assert main(["explore-notes", "--yes", "--config", env["cfg"]]) == 1
    out = capsys.readouterr().out
    assert "Stopped early" in out and "api errors: BadRequestError/401=" in out
    assert _calls(env) < 9
    _assert_clean(out)


def test_cli_programming_error_prints_class_name_only(env, capsys):
    env["behaviour"][0] = lambda kw: KeyError(NAME)
    assert main(["explore-notes", "--yes", "--config", env["cfg"]]) == 1
    out = capsys.readouterr().out
    assert "KeyError" in out
    _assert_clean(out)


def test_cli_ctrl_c(env, capsys, monkeypatch):
    def interrupt(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(notes, "run_extractions", interrupt)
    assert main(["explore-notes", "--yes", "--config", env["cfg"]]) == 130
    assert "Interrupted" in capsys.readouterr().out


CAVEAT = "assumes 1000 output tokens per note; always-on thinking can add more; real cost may be 2-3x"


def test_cost_caveat_in_dry_run_and_yes(env, capsys):
    main(["explore-notes", "--config", env["cfg"]])
    out = capsys.readouterr().out
    assert CAVEAT in out
    main(["explore-notes", "--yes", "--config", env["cfg"]])
    out = capsys.readouterr().out
    assert CAVEAT in out and "estimated cost: $" in out
