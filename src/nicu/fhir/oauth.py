"""SMART on FHIR standalone launch: public client, PKCE S256.

Error messages carry status codes only, never response bodies or tokens.
"""

import base64
import hashlib
import secrets
import ssl
import threading
import time
import urllib.parse
import webbrowser
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx

from nicu.config import FhirConfig
from nicu.fhir.client_auth import ASSERTION_TYPE, SigningKeyStore, client_assertion
from nicu.secrets import TokenSet, TokenStore

LOGIN_TIMEOUT_SECONDS = 300
REFRESH_MARGIN_SECONDS = 60


class AuthExpired(Exception):
    """Re-login is required."""


class LoginError(Exception):
    """The interactive login did not complete."""


@contextmanager
def _step(name: str):
    """Turn an HTTP status error into a LoginError naming the step and status only."""
    try:
        yield
    except httpx.HTTPStatusError as exc:
        raise LoginError(
            f"HTTPStatusError during {name} (HTTP {exc.response.status_code})"
        ) from None


@dataclass(frozen=True)
class SmartEndpoints:
    authorize: str
    token: str


def discover(http: httpx.Client, base_url: str) -> SmartEndpoints:
    resp = http.get(
        f"{base_url}.well-known/smart-configuration",
        headers={"Accept": "application/json"},
    )
    with _step("discovery"):
        resp.raise_for_status()
    body = resp.json()
    return SmartEndpoints(
        authorize=body["authorization_endpoint"], token=body["token_endpoint"]
    )


def make_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)  # 86 chars
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def authorize_url(
    ep: SmartEndpoints, cfg: FhirConfig, state: str, challenge: str
) -> str:
    query = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": cfg.client_id,
            "redirect_uri": cfg.redirect_uri,
            "scope": cfg.scopes,
            "state": state,
            "aud": cfg.base_url,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{ep.authorize}?{query}"


def _tokenset_from_response(
    body: dict, now: datetime, previous: TokenSet | None = None
) -> TokenSet:
    extra = {
        k: v
        for k, v in body.items()
        if k.endswith("_expires_in") and k != "expires_in" and isinstance(v, int)
    }
    return TokenSet(
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token")
        or (previous.refresh_token if previous else None),
        expires_at=now + timedelta(seconds=int(body["expires_in"])),
        patient_fhir_id=body.get("patient")
        or (previous.patient_fhir_id if previous else ""),
        scope=body.get("scope") or (previous.scope if previous else ""),
        extra_expiry=extra or (previous.extra_expiry if previous else {}),
    )


def _with_assertion(form: dict, assertion: str | None) -> dict:
    if assertion is not None:
        form["client_assertion_type"] = ASSERTION_TYPE
        form["client_assertion"] = assertion
    return form


def _fresh_assertion(
    cfg: FhirConfig,
    ep: SmartEndpoints,
    signing_keys: SigningKeyStore | None,
    now: datetime,
) -> str | None:
    """A new signed assertion (fresh jti, iat) for one token request, or None."""
    if cfg.client_auth != "private_key_jwt":
        return None
    pem = signing_keys.load() if signing_keys is not None else None
    if not pem:
        raise LoginError("no signing key; run nicu keygen")
    return client_assertion(pem, cfg.client_id, ep.token, now)


def exchange_code(
    http: httpx.Client,
    ep: SmartEndpoints,
    cfg: FhirConfig,
    code: str,
    verifier: str,
    now: datetime,
    assertion: str | None = None,
) -> TokenSet:
    resp = http.post(
        ep.token,
        data=_with_assertion(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": cfg.redirect_uri,
                "client_id": cfg.client_id,
                "code_verifier": verifier,
            },
            assertion,
        ),
        headers={"Accept": "application/json"},
    )
    resp.raise_for_status()
    return _tokenset_from_response(resp.json(), now)


def refresh(
    http: httpx.Client,
    ep: SmartEndpoints,
    cfg: FhirConfig,
    tokens: TokenSet,
    now: datetime,
    assertion: str | None = None,
) -> TokenSet:
    if not tokens.refresh_token:
        raise AuthExpired("no refresh token available")
    resp = http.post(
        ep.token,
        data=_with_assertion(
            {
                "grant_type": "refresh_token",
                "refresh_token": tokens.refresh_token,
                "client_id": cfg.client_id,
            },
            assertion,
        ),
        headers={"Accept": "application/json"},
    )
    if resp.status_code in (400, 401):
        raise AuthExpired(f"refresh rejected (HTTP {resp.status_code})")
    resp.raise_for_status()
    return _tokenset_from_response(resp.json(), now, previous=tokens)


_CLOSE_PAGE = b"<!doctype html><html><body><p>You can close this tab.</p></body></html>"


def tls_context(cert: Path, key: Path) -> ssl.SSLContext:
    """Server-side TLS context for the https callback (mkcert certificate)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        ctx.load_cert_chain(certfile=cert, keyfile=key)
    except (OSError, ssl.SSLError, ValueError):
        # Fixed message: never echo paths or file contents.
        raise LoginError("TLS certificate or key not found; see README") from None
    return ctx


def run_local_login(
    cfg: FhirConfig,
    store: TokenStore,
    patient_key: str,
    open_browser: Callable[[str], object] = webbrowser.open,
    signing_keys: SigningKeyStore | None = None,
    show_link: Callable[[str], object] | None = None,
) -> TokenSet:
    """Interactive login: serve exactly one OAuth callback on 127.0.0.1.

    show_link gets the login address just before the browser is asked to open it. It is good for
    this one login only and holds no code or token.
    """
    redirect = urllib.parse.urlparse(cfg.redirect_uri)
    if redirect.hostname not in ("127.0.0.1", "localhost") or not redirect.port:
        raise LoginError("redirect_uri must be http://127.0.0.1:<port>/<path>")
    callback_path = redirect.path or "/"
    tls_ctx = None
    if redirect.scheme == "https":
        if cfg.tls_cert is None or cfg.tls_key is None:
            raise LoginError("TLS certificate or key not found; see README")
        tls_ctx = tls_context(cfg.tls_cert, cfg.tls_key)  # fail before the browser opens
    if cfg.client_auth == "private_key_jwt" and not (
        signing_keys is not None and signing_keys.load()
    ):
        raise LoginError("no signing key; run nicu keygen")  # fail before the browser opens

    result: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        # Applied to the connection socket in StreamRequestHandler.setup, so an idle
        # connection (e.g. a browser preconnect) cannot block the login loop.
        timeout = 10

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != callback_path:
                self.send_response(404)
                self.end_headers()
                return
            q = urllib.parse.parse_qs(parsed.query)
            result.update(
                {k: v[0] for k, v in q.items() if k in ("code", "state", "error")}
            )
            result["done"] = "1"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(_CLOSE_PAGE)))
            self.end_headers()
            self.wfile.write(_CLOSE_PAGE)

        def log_message(self, format, *args):
            pass  # never log request lines (they carry the code)

    with httpx.Client(timeout=30) as http:
        ep = discover(http, cfg.base_url)
        verifier, challenge = make_pkce()
        state = secrets.token_urlsafe(32)

        server = HTTPServer(("127.0.0.1", redirect.port), Handler)
        try:
            if tls_ctx is not None:
                # Handshake lazily so it runs under the Handler's per-connection
                # timeout (an idle probe cannot block accept()).
                server.socket = tls_ctx.wrap_socket(
                    server.socket, server_side=True, do_handshake_on_connect=False
                )
            server.timeout = 1.0
            server.handle_error = lambda request, client_address: None  # no tracebacks
            url = authorize_url(ep, cfg, state, challenge)
            if show_link is not None:
                show_link(url)
            open_browser(url)
            deadline = time.monotonic() + LOGIN_TIMEOUT_SECONDS
            while "done" not in result:
                if time.monotonic() >= deadline:
                    raise LoginError("login timed out after 5 minutes")
                try:
                    server.handle_request()
                except OSError:  # includes socket timeouts from idle connections
                    continue
        finally:
            server.server_close()

        if "error" in result:
            raise LoginError("MyChart login was not completed")
        got_state = result.get("state", "")
        if not secrets.compare_digest(got_state.encode(), state.encode()):
            raise LoginError("state mismatch in OAuth callback")
        code = result.get("code")
        if not code:
            raise LoginError("OAuth callback had no code")
        with _step("token exchange"):
            now = datetime.now(UTC)
            tokens = exchange_code(
                http,
                ep,
                cfg,
                code,
                verifier,
                now,
                assertion=_fresh_assertion(cfg, ep, signing_keys, now),
            )
        if not tokens.patient_fhir_id:
            raise LoginError("no patient selected")
    store.save(patient_key, tokens)
    return tokens


class TokenManager:
    def __init__(
        self,
        store: TokenStore,
        patient_key: str,
        ep: SmartEndpoints,
        cfg: FhirConfig,
        http: httpx.Client,
        now: Callable[[], datetime],
        signing_keys: SigningKeyStore | None = None,
    ):
        self._store = store
        self._key = patient_key
        self._ep = ep
        self._cfg = cfg
        self._http = http
        self._now = now
        self._signing_keys = signing_keys
        self._lock = threading.Lock()

    def _load(self) -> TokenSet:
        tokens = self._store.load(self._key)
        if tokens is None:
            raise AuthExpired("no stored tokens; log in first")
        return tokens

    def access_token(self) -> str:
        with self._lock:
            tokens = self._load()
            remaining = (tokens.expires_at - self._now()).total_seconds()
            if remaining < REFRESH_MARGIN_SECONDS:
                tokens = self._refresh(tokens)
            return tokens.access_token

    def force_refresh(self) -> str:
        with self._lock:
            return self._refresh(self._load()).access_token

    def _refresh(self, tokens: TokenSet) -> TokenSet:
        now = self._now()
        assertion = _fresh_assertion(self._cfg, self._ep, self._signing_keys, now)
        new = refresh(self._http, self._ep, self._cfg, tokens, now, assertion=assertion)
        self._store.save(self._key, new)  # rolling: persist before the caller uses it
        return new
