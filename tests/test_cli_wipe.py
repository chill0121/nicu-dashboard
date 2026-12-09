import sqlite3
from datetime import UTC, datetime

from nicu.cli import main
from nicu.secrets import TokenSet, TokenStore

CONFIG = """
data_dir = "{data_dir}"
keychain_service = "svc-wipe"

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


def _setup(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    cfg = data / "config.toml"
    cfg.write_text(CONFIG.format(data_dir=data))
    sqlite3.connect(data / "nicu.db").close()
    (data / "nicu.db-wal").write_text("x")
    store = TokenStore("svc-wipe")
    for k in ("twin_a", "twin_b"):
        store.save(k, TokenSet("A", "R", datetime(2030, 1, 1, tzinfo=UTC), "pid", "s", {}))
    return data, cfg, store


def test_wipe_requires_yes(tmp_path, memory_keyring, capsys):
    data, cfg, store = _setup(tmp_path)
    assert main(["wipe", "--config", str(cfg)]) == 1
    out = capsys.readouterr().out
    assert "nicu.db" in out and "twin_a" in out
    assert (data / "nicu.db").exists()
    assert store.load("twin_a") is not None


def test_wipe_removes_db_and_tokens_keeps_config(tmp_path, memory_keyring):
    data, cfg, store = _setup(tmp_path)
    assert main(["wipe", "--yes", "--config", str(cfg)]) == 0
    assert sorted(p.name for p in data.iterdir()) == ["config.toml"]
    assert store.load("twin_a") is None and store.load("twin_b") is None
