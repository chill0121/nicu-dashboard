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


ACCESS = """
[web.access]
team_domain = "team.example.cloudflareaccess.com"
audience = "aud-synthetic-0001"
"""


def _cfg(tmp_path, access=False):
    f = tmp_path / "c.toml"
    text = CONFIG.format(d=tmp_path)
    if access:  # deployed needs both the public host and [web.access]
        text = text.replace("[web]\n", '[web]\npublic_host = "dashboard.example.com"\n') + ACCESS
    f.write_text(text)
    return f


def test_serve_binds_localhost_only(tmp_path):
    with patch("uvicorn.run") as run:
        assert main(["serve", "--config", str(_cfg(tmp_path))]) == 0
    assert run.call_args.kwargs["host"] == "127.0.0.1"
    assert run.call_args.kwargs["port"] == 8000


def test_serve_port_and_deployed(tmp_path):
    with patch("uvicorn.run") as run, patch("nicu.web.app.create_app") as ca:
        main(["serve", "--config", str(_cfg(tmp_path, access=True)), "--port", "9001",
              "--deployed"])
    assert run.call_args.kwargs["port"] == 9001
    assert run.call_args.kwargs["host"] == "127.0.0.1"
    assert ca.call_args.kwargs["deployed"] is True


def test_serve_access_log_is_off_when_deployed_and_on_for_local_dev(tmp_path):
    """Request paths hold document ids and follow-up keys; the deployed log must not carry them."""
    with patch("uvicorn.run") as run, patch("nicu.web.app.create_app"):
        main(["serve", "--config", str(_cfg(tmp_path, access=True)), "--deployed"])
    assert run.call_args.kwargs["access_log"] is False
    with patch("uvicorn.run") as run:
        main(["serve", "--config", str(_cfg(tmp_path))])
    assert run.call_args.kwargs["access_log"] is True


def test_serve_keeps_headerless_posts_off(tmp_path):
    with patch("uvicorn.run"), patch("nicu.web.app.create_app") as ca:
        main(["serve", "--config", str(_cfg(tmp_path, access=True)), "--deployed"])
    assert "allow_headerless_posts" not in ca.call_args.kwargs  # default False stays


def test_refused_deployed_start_still_rotates_its_log(tmp_path):
    cfg = _cfg(tmp_path)  # no [web.access]: the web agent exits 2 and launchd restarts it
    log = tmp_path / "logs" / "web.log"
    log.parent.mkdir()
    log.write_bytes(b"x" * 1_000_001)
    assert main(["serve", "--deployed", "--config", str(cfg)]) == 2
    assert log.stat().st_size == 0
