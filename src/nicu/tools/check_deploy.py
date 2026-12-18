"""`nicu check-deploy`: is every public path behind Cloudflare Access?

Requests the public host, `www.<host>` and a random subdomain without following redirects.
A request passes when it is a 302 to the Access team domain, or a 403 that carries
Cloudflare's own `cf-ray` header and no marker. Any response carrying the app's `X-NICU-App`
marker (the app sets it on every response, its 403s included), or any 2xx, fails. Findings name the target kind and path, never the host or team domain.
"""

import secrets
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

PATHS = ("/", "/healthz", "/patient/x", "/static/app.css", "/nope")
APP_MARKER = "x-nicu-app"


@dataclass(frozen=True)
class Finding:
    target: str  # "apex", "www" or "random"
    path: str
    ok: bool


def _passes(resp: httpx.Response, team_domain: str) -> bool:
    if APP_MARKER in resp.headers or 200 <= resp.status_code < 300:
        return False
    if resp.status_code == 302:
        location = resp.headers.get("location", "")
        return (urlsplit(location).hostname or "").lower() == team_domain.lower()
    return resp.status_code == 403 and "cf-ray" in resp.headers


def check(host: str, team_domain: str, http) -> list[Finding]:
    targets = (
        ("apex", host),
        ("www", f"www.{host}"),
        ("random", f"{secrets.token_hex(6)}.{host}"),
    )
    findings = []
    for kind, name in targets:
        for path in PATHS:
            try:
                resp = http.get(f"https://{name}{path}", follow_redirects=False)
                ok = _passes(resp, team_domain)
            except Exception:  # noqa: BLE001 - any error is the fixed FAIL line; never print it
                ok = False
            findings.append(Finding(kind, path, ok))
    return findings


def format_findings(findings: list[Finding]) -> list[str]:
    lines = [f"{'PASS' if f.ok else 'FAIL'} {f.target} {f.path}" for f in findings]
    lines.append(f"{sum(f.ok for f in findings)} of {len(findings)} passed")
    return lines
