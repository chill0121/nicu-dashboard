import stat
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from nicu import cli
from nicu.config import load_config
from nicu.store.db import connect
from nicu.synthetic.generator import generate_stay
from nicu.synthetic.load import load_synthetic, write_synthetic_config
from nicu.web.app import create_app
from nicu.web.auth import HEADER


def test_written_config_loads_and_matches_stay(tmp_path):
    stay = generate_stay()
    path = write_synthetic_config(tmp_path, stay)
    assert path == tmp_path / "config.toml"
    cfg = load_config(path)
    assert [p.key for p in cfg.patients] == [p.key for p in stay.patients]
    assert [p.label for p in cfg.patients] == ["Twin A", "Twin B"]
    assert [p.birth_date for p in cfg.patients] == [p.birth_date for p in stay.patients]
    assert cfg.data_dir == tmp_path
    assert cfg.keychain_service == "nicu-dashboard-synthetic"
    assert sorted(u.role for u in cfg.web.users.values()) == ["family", "parent"]
    assert all(e.endswith("@example.com") for e in cfg.web.users)
    assert cfg.web.users[cfg.web.dev_user].role == "parent"
    assert cfg.web.dev_user == "parent1@example.com"


def test_config_is_private_and_idempotent(tmp_path):
    stay = generate_stay()
    path = write_synthetic_config(tmp_path, stay)
    first = path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    write_synthetic_config(tmp_path, stay)
    assert path.read_text() == first
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_cli_writes_config_and_refuses_real_dir(tmp_path, monkeypatch):
    assert cli.main(["synthetic", "load", "--data-dir", str(tmp_path), "--days", "5"]) == 0
    cfg = load_config(tmp_path / "config.toml")
    assert len(cfg.patients) == 2
    assert cli.main(["synthetic", "load", "--data-dir", str(cli.DEFAULT_DATA_DIR)]) == 2


def test_app_starts_on_synthetic_config(tmp_path):
    stay = generate_stay()
    load_synthetic(connect(tmp_path), stay, datetime(2026, 1, 1, tzinfo=UTC))
    cfg = load_config(write_synthetic_config(tmp_path, stay))
    app = create_app(cfg, conn_factory=lambda: connect(cfg.data_dir))
    client = TestClient(app, base_url="http://127.0.0.1:8000")  # local mode: loopback only
    assert client.get("/healthz").status_code == 200
    # A Cloudflare header means tunnel traffic: local mode refuses it (Task 7 review I1).
    assert client.get("/healthz", headers={HEADER: "parent1@example.com"}).status_code == 403
