"""`nicu reguard`: offline, counts only, no API client and no key. Synthetic data."""

import json
import re
from datetime import UTC, datetime

import keyring
import pytest

import nicu.ai.client as ai_client
from nicu.cli import main
from nicu.extract.schema import PROMPT_VERSION
from nicu.locking import file_lock
from nicu.pipeline import LOCK_NAME
from nicu.store.db import connect
from nicu.tools import notes

SENTINEL = "Jane Sentinelperson"
T1 = datetime(2026, 2, 1, 12, tzinfo=UTC)
NOTE = (f"Seen by {SENTINEL}. Weight today 1,850 g. Took 24 mL of maternal milk by bottle over"
        " 25 min. One bradycardia event at 0215 overnight.")
RAW = {
    "author_role": "nurse",
    "feeds": [{"volume_ml": 24, "duration_min": 25, "route": "bottle", "milk": "mother",
               "quote": "Took 24 mL of maternal milk by bottle over 25 min"}],
    "brady_events": [{"count": 1, "time_text": "0215", "period_text": "overnight",
                      "event_date_text": f"{SENTINEL} date",
                      "stimulation": "not_stated",
                      "quote": "One bradycardia event at 0215 overnight"}],
    "measurements": [{"kind": "weight_g", "value": 1850, "quote": "Weight today 1,850 g"},
                     {"kind": "weight_g", "value": 1900, "quote": f"{SENTINEL} 1,900 g"}],
    "respiratory_support": None,
    "events": [],
}

CONFIG = """
data_dir = "{data_dir}"
keychain_service = "svc-cli-reguard"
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
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    cfg = data / "config.toml"
    cfg.write_text(CONFIG.format(data_dir=data))

    def forbidden(*a, **kw):
        raise AssertionError("reguard must not touch the API key or client")

    monkeypatch.setattr(notes, "resolve_api_key", forbidden)
    monkeypatch.setattr(notes, "make_anthropic_client", forbidden)
    monkeypatch.setattr(ai_client, "resolve_api_key", forbidden)
    monkeypatch.setattr(ai_client, "make_anthropic_client", forbidden)
    monkeypatch.setattr(keyring, "get_password", forbidden)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-REGUARDSECRET")
    conn = connect(data)
    for key in ("twin_a", "twin_b"):
        with conn:
            conn.execute(
                "INSERT INTO notes (patient_key, doc_id, doc_version, written_at, status, text)"
                " VALUES (?, ?, 'v1', '2026-02-01T08:00:00+00:00', 'ok', ?)",
                (key, f"{key}-doc-1", NOTE),
            )
            conn.execute(
                "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model,"
                " status, facts_json, raw_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (key, f"{key}-doc-1", "v1", PROMPT_VERSION, "m", "ok",
                 json.dumps({**RAW, "feeds": [], "measurements": []}), json.dumps(RAW),
                 T1.isoformat()),
            )
        with conn:
            conn.execute(
                "INSERT INTO notes (patient_key, doc_id, doc_version, written_at, status, text)"
                " VALUES (?, ?, 'v1', '2026-02-01T09:00:00+00:00', 'ok', ?)",
                (key, f"{key}-doc-2", NOTE),
            )
            conn.execute(
                "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model,"
                " status, facts_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (key, f"{key}-doc-2", "v1", PROMPT_VERSION, "m", "ok", json.dumps(RAW),
                 T1.isoformat()),
            )
    return {"cfg": str(cfg), "data": data, "conn": conn}


def _assert_clean(text: str):
    assert SENTINEL not in text and "Sentinelperson" not in text
    assert "REGUARDSECRET" not in text and "-doc-" not in text and "Twin " not in text
    assert "0215" not in text and "1,850" not in text
    assert not re.search(r"\d{4}-\d{2}", text) and not re.search(r"\d{1,2}:\d{2}", text)


def test_reguard_prints_fixed_counts(env, capsys):
    assert main(["reguard", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    _assert_clean(out)
    assert "rows_reguarded=2" in out and "no_raw=2" in out and "changed_rows=2" in out
    assert "invalid_raw=0" in out
    assert "guard drops before:" in out and "guard drops after:" in out
    assert "derived rows:" in out
    n = env["conn"].execute("SELECT count(*) FROM feeds").fetchone()[0]
    assert n == 4  # twin_a and twin_b: one from each reguarded note and one from each no_raw note


def test_reguard_twice_changes_nothing(env, capsys):
    assert main(["reguard", "--config", env["cfg"]]) == 0
    capsys.readouterr()
    assert main(["reguard", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert "changed_rows=0" in out and "rows_reguarded=2" in out
    _assert_clean(out)


def test_reguard_one_patient(env, capsys):
    assert main(["reguard", "--patient", "twin_b", "--config", env["cfg"]]) == 0
    out = capsys.readouterr().out
    assert "rows_reguarded=1" in out and "no_raw=1" in out
    a = env["conn"].execute("SELECT facts_json FROM note_facts WHERE doc_id='twin_a-doc-1'").fetchone()
    assert json.loads(a[0])["feeds"] == []  # twin_a untouched
    _assert_clean(out)


def test_unknown_patient_exits_2(env, capsys):
    assert main(["reguard", "--patient", SENTINEL, "--config", env["cfg"]]) == 2
    out = capsys.readouterr().out
    assert "Unknown patient key." in out and SENTINEL not in out


def test_reguard_takes_the_sync_lock(env, capsys):
    with file_lock(env["data"] / LOCK_NAME):
        assert main(["reguard", "--config", env["cfg"]]) == 3
    out = capsys.readouterr().out
    assert "already running" in out
    row = env["conn"].execute("SELECT facts_json FROM note_facts WHERE doc_id='twin_a-doc-1'").fetchone()
    assert json.loads(row[0])["feeds"] == []  # nothing changed


def test_reguard_unexpected_error_prints_class_name_only(env, capsys, monkeypatch):
    from nicu.extract import reguard as reguard_mod

    def boom(*a, **kw):
        raise RuntimeError(f"boom {SENTINEL}")

    monkeypatch.setattr(reguard_mod, "rebuild_fact_tables", boom)
    assert main(["reguard", "--config", env["cfg"]]) == 1
    out = capsys.readouterr().out
    assert "RuntimeError" in out and "boom" not in out
    _assert_clean(out)
