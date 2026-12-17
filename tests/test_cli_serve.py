from unittest.mock import patch

from nicu.cli import main

CONFIG = """
data_dir = "{d}"
keychain_service = "svc-synthetic"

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

[web]
dev_user = "p@example.com"
[web.users]
"p@example.com" = {{ name = "Parent 1", role = "parent" }}
"""


def _cfg(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text(CONFIG.format(d=tmp_path))
    return f


def test_serve_binds_localhost_only(tmp_path):
    with patch("uvicorn.run") as run:
        assert main(["serve", "--config", str(_cfg(tmp_path))]) == 0
    assert run.call_args.kwargs["host"] == "127.0.0.1"
    assert run.call_args.kwargs["port"] == 8000


def test_serve_port_and_deployed(tmp_path):
    with patch("uvicorn.run") as run, patch("nicu.web.app.create_app") as ca:
        main(["serve", "--config", str(_cfg(tmp_path)), "--port", "9001", "--deployed"])
    assert run.call_args.kwargs["port"] == 9001
    assert run.call_args.kwargs["host"] == "127.0.0.1"
    assert ca.call_args.kwargs["deployed"] is True


def test_serve_keeps_headerless_posts_off(tmp_path):
    with patch("uvicorn.run"), patch("nicu.web.app.create_app") as ca:
        main(["serve", "--config", str(_cfg(tmp_path)), "--deployed"])
    assert "allow_headerless_posts" not in ca.call_args.kwargs  # default False stays
