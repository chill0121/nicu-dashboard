import importlib.util
import pathlib

import httpx

from nicu import cli
from nicu.tools import check_deploy

ROOT = pathlib.Path(__file__).resolve().parents[2]
HOST = "dashboard.example.com"
TEAM = "team.example.cloudflareaccess.com"


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _gated(request):
    return httpx.Response(302, headers={"location": f"https://{TEAM}/cdn-cgi/access/login"})


def test_all_gated_passes():
    findings = check_deploy.check(HOST, TEAM, _client(_gated))
    assert len(findings) == 15 and all(f.ok for f in findings)
    assert {f.target for f in findings} == {"apex", "www", "random"}


def test_cloudflare_403_passes():
    def h(request):
        return httpx.Response(403, headers={"cf-ray": "abc-SJC"})

    assert all(f.ok for f in check_deploy.check(HOST, TEAM, _client(h)))


def test_ungated_path_fails_and_is_named_as_path():
    def h(request):
        if request.url.host == HOST and request.url.path == "/healthz":
            return httpx.Response(200, headers={"x-nicu-app": "1"}, text="ok")
        return _gated(request)

    bad = [f for f in check_deploy.check(HOST, TEAM, _client(h)) if not f.ok]
    assert [(f.target, f.path) for f in bad] == [("apex", "/healthz")]


def test_redirect_to_other_host_fails():
    def h(request):
        return httpx.Response(302, headers={"location": "https://evil.example.org/login"})

    assert not any(f.ok for f in check_deploy.check(HOST, TEAM, _client(h)))


def test_app_header_on_403_fails():
    def h(request):
        return httpx.Response(403, headers={"cf-ray": "x", "x-nicu-app": "1"})

    assert not any(f.ok for f in check_deploy.check(HOST, TEAM, _client(h)))


def test_apex_not_covered_by_access_fails_even_with_cf_ray():
    """The app's own denial (403 plus the marker) passes through Cloudflare, so it carries
    cf-ray too. Every apex probe must fail when Access does not cover the apex."""
    def h(request):
        if request.url.host == HOST:
            return httpx.Response(
                403, headers={"cf-ray": "abc-SJC", "x-nicu-app": "1"}, text="Not allowed.")
        return _gated(request)

    findings = check_deploy.check(HOST, TEAM, _client(h))
    assert {(f.target, f.path) for f in findings if not f.ok} == {
        ("apex", p) for p in check_deploy.PATHS}


def test_marker_constants_agree():
    from nicu.web.app import MARKER_HEADER

    assert check_deploy.APP_MARKER.lower() == MARKER_HEADER.lower()


def test_403_without_cf_ray_fails():
    assert not any(f.ok for f in check_deploy.check(
        HOST, TEAM, _client(lambda r: httpx.Response(403))))


def test_cloudflared_404_fails_even_with_cf_ray():
    assert not any(f.ok for f in check_deploy.check(
        HOST, TEAM, _client(lambda r: httpx.Response(404, headers={"cf-ray": "x"}))))


def test_2xx_fails_even_without_app_header():
    assert not any(f.ok for f in check_deploy.check(
        HOST, TEAM, _client(lambda r: httpx.Response(200))))


def test_network_error_is_a_fail_not_a_crash():
    def h(request):
        raise httpx.ConnectError("boom")

    findings = check_deploy.check(HOST, TEAM, _client(h))
    assert len(findings) == 15 and not any(f.ok for f in findings)


def test_malformed_host_is_a_fail_and_never_printed(capsys):
    bad = "bad host\u0000\ud800.example.com"
    findings = check_deploy.check(bad, TEAM, _client(_gated))
    assert len(findings) == 15 and not any(f.ok for f in findings)
    assert bad not in "\n".join(check_deploy.format_findings(findings))


def test_get_only_without_credentials():
    seen = []

    def h(request):
        seen.append(request)
        return _gated(request)

    check_deploy.check(HOST, TEAM, _client(h))
    assert len(seen) == 15 and {r.method for r in seen} == {"GET"}
    assert not any("authorization" in r.headers or "cookie" in r.headers for r in seen)


def test_cli_client_ignores_env_and_does_not_follow_redirects():
    client = cli._check_deploy_client()
    assert client.follow_redirects is False and client.trust_env is False
    client.close()


def test_does_not_follow_redirects():
    seen = []

    def h(request):
        seen.append(request.url.host)
        return _gated(request)

    check_deploy.check(HOST, TEAM, _client(h))
    assert TEAM not in seen


def test_random_label_differs_per_run():
    hosts = []

    def h(request):
        hosts.append(request.url.host)
        return _gated(request)

    check_deploy.check(HOST, TEAM, _client(h))
    check_deploy.check(HOST, TEAM, _client(h))
    random_hosts = {x for x in hosts if x not in (HOST, f"www.{HOST}")}
    assert len(random_hosts) == 2 and all(x.endswith("." + HOST) for x in random_hosts)


CONFIG = """
data_dir = "{d}"
keychain_service = "svc-check-deploy"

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
"""
WEB = """
[web]
public_host = "dashboard.example.com"
[web.users]
"parent@example.com" = { name = "P", role = "parent" }
[web.access]
team_domain = "team.example.cloudflareaccess.com"
audience = "aud-tag"
"""


def _cfg(tmp_path, web=True):
    p = tmp_path / "config.toml"
    p.write_text(CONFIG.format(d=tmp_path) + (WEB if web else ""))
    return p


def _patch_http(monkeypatch, handler):
    monkeypatch.setattr(cli, "_check_deploy_client", lambda: _client(handler))


def test_cli_prints_only_pass_fail_lines_and_count(tmp_path, monkeypatch, capsys):
    _patch_http(monkeypatch, _gated)
    assert cli.main(["check-deploy", "--config", str(_cfg(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert HOST not in out and TEAM not in out and "example.com" not in out
    assert "PASS apex /healthz" in out and "15 of 15 passed" in out


def test_cli_fails_with_nonzero_and_hides_host(tmp_path, monkeypatch, capsys):
    def h(request):
        if request.url.path == "/nope":
            return httpx.Response(200, headers={"x-nicu-app": "1"})
        return _gated(request)

    _patch_http(monkeypatch, h)
    assert cli.main(["check-deploy", "--config", str(_cfg(tmp_path))]) == 1
    out = capsys.readouterr().out
    assert "FAIL apex /nope" in out and HOST not in out and TEAM not in out
    assert "12 of 15 passed" in out


def test_cli_requires_public_host_and_access(tmp_path, capsys):
    assert cli.main(["check-deploy", "--config", str(_cfg(tmp_path, web=False))]) == 2
    assert "public_host" in capsys.readouterr().out


def test_deploy_docs_pass_privacy_gate():
    spec = importlib.util.spec_from_file_location(
        "privacy_check", ROOT / "scripts" / "privacy_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    files = {str(f): f.read_text() for f in (ROOT / "docs" / "deploy").rglob("*") if f.is_file()}
    files["parent-review-2"] = (ROOT / "docs/review/parent-review-2.md").read_text()
    assert len(files) >= 3
    assert mod.find_violations(files, {}) == []
