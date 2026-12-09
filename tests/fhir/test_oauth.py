import base64
import dataclasses
import hashlib
from datetime import UTC, datetime, timedelta
from typing import ClassVar
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
import respx

from nicu.config import FhirConfig
from nicu.fhir.client_auth import ASSERTION_TYPE, SigningKeyStore, generate_signing_key
from nicu.fhir.oauth import (
    AuthExpired,
    LoginError,
    SmartEndpoints,
    TokenManager,
    authorize_url,
    exchange_code,
    make_pkce,
    refresh,
)
from nicu.secrets import TokenSet, TokenStore

CFG = FhirConfig(
    base_url="https://fhir.example.test/R4/",
    client_id="client-1",
    redirect_uri="http://127.0.0.1:8765/callback",
    scopes="openid launch/patient offline_access",
)
EP = SmartEndpoints(
    authorize="https://fhir.example.test/authorize",
    token="https://fhir.example.test/token",
)
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _tokens(refresh_token="REFRESH-SECRET"):
    return TokenSet(
        access_token="ACCESS-SECRET",
        refresh_token=refresh_token,
        expires_at=NOW,
        patient_fhir_id="P1",
        scope="openid",
        extra_expiry={},
    )


def test_pkce_challenge_is_s256_of_verifier():
    verifier, challenge = make_pkce()
    assert 43 <= len(verifier) <= 128
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    assert challenge == expected


def test_authorize_url_params():
    url = authorize_url(EP, CFG, "st", "chal")
    parsed = urlparse(url)
    assert url.startswith(EP.authorize + "?")
    q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    assert q == {
        "response_type": "code",
        "client_id": CFG.client_id,
        "redirect_uri": CFG.redirect_uri,
        "scope": CFG.scopes,
        "state": "st",
        "aud": CFG.base_url,
        "code_challenge": "chal",
        "code_challenge_method": "S256",
    }


@respx.mock
def test_exchange_code_builds_tokenset():
    route = respx.post(EP.token).respond(
        200,
        json={
            "access_token": "A",
            "refresh_token": "R",
            "expires_in": 3600,
            "patient": "P1",
            "scope": "openid",
            "refresh_token_expires_in": 7776000,
        },
    )
    with httpx.Client() as http:
        t = exchange_code(http, EP, CFG, "code-1", "verif", NOW)
    assert t.expires_at == NOW + timedelta(seconds=3600)
    assert t.patient_fhir_id == "P1"
    assert t.refresh_token == "R"
    assert t.extra_expiry == {"refresh_token_expires_in": 7776000}
    form = parse_qs(route.calls[0].request.content.decode())
    assert form["grant_type"] == ["authorization_code"]
    assert form["code_verifier"] == ["verif"]
    assert form["client_id"] == [CFG.client_id]
    assert form["code"] == ["code-1"]


@respx.mock
def test_refresh_keeps_old_refresh_token_when_omitted():
    respx.post(EP.token).respond(
        200, json={"access_token": "NEW", "expires_in": 100, "scope": "openid"}
    )
    with httpx.Client() as http:
        t = refresh(http, EP, CFG, _tokens(), NOW)
    assert t.access_token == "NEW"
    assert t.refresh_token == "REFRESH-SECRET"
    assert t.patient_fhir_id == "P1"
    assert t.expires_at == NOW + timedelta(seconds=100)


@respx.mock
def test_refresh_400_raises_auth_expired():
    respx.post(EP.token).respond(400, json={"error": "invalid_grant"})
    with httpx.Client() as http, pytest.raises(AuthExpired):
        refresh(http, EP, CFG, _tokens(), NOW)


def test_refresh_without_refresh_token_raises_auth_expired():
    with httpx.Client() as http, pytest.raises(AuthExpired):
        refresh(http, EP, CFG, _tokens(refresh_token=None), NOW)


def test_tokenset_repr_masks_tokens():
    r = repr(_tokens())
    assert "ACCESS-SECRET" not in r
    assert "REFRESH-SECRET" not in r


def test_tokenset_repr_masks_patient_id():
    t = _tokens()
    assert "P1" not in repr(t)


def test_token_store_roundtrip_and_delete(memory_keyring):
    store = TokenStore("svc-test")
    assert store.load("twin-a") is None
    t = _tokens()
    store.save("twin-a", t)
    assert store.load("twin-a") == t
    store.delete("twin-a")
    assert store.load("twin-a") is None


class _FakeServer:
    """Stands in for HTTPServer: delivers queued request paths to the handler."""

    paths: ClassVar[list[str]] = []
    instances: ClassVar[list] = []

    def __init__(self, addr, handler_cls):
        self.addr, self.handler_cls = addr, handler_cls
        self.timeout = None
        self.responses: list[bytes] = []
        _FakeServer.instances.append(self)

    def handle_request(self):
        import io

        if not _FakeServer.paths:
            return
        if _FakeServer.paths[0] == "IDLE":
            _FakeServer.paths.pop(0)
            raise TimeoutError("idle connection")  # what StreamRequestHandler.setup raises
        h = object.__new__(self.handler_cls)
        h.path = _FakeServer.paths.pop(0)
        h.rfile, h.wfile = io.BytesIO(), io.BytesIO()
        h.request_version, h.command = "HTTP/1.1", "GET"
        h.requestline = f"GET {h.path} HTTP/1.1"
        h.client_address = ("127.0.0.1", 0)
        h.do_GET()
        self.responses.append(h.wfile.getvalue())

    def server_close(self):
        pass


def _run_login(monkeypatch, callback_paths, memory_keyring):
    from nicu.fhir import oauth

    _FakeServer.paths, _FakeServer.instances = [], []
    monkeypatch.setattr(oauth, "HTTPServer", _FakeServer)
    monkeypatch.setattr(oauth, "discover", lambda http, base: EP)

    def fake_browser(url):
        state = parse_qs(urlparse(url).query)["state"][0]
        _FakeServer.paths = [p.replace("STATE", state) for p in callback_paths]

    store = TokenStore("svc-login")
    return oauth.run_local_login(CFG, store, "k", open_browser=fake_browser), store


@respx.mock
def test_run_local_login_saves_tokens_and_shows_neutral_page(
    monkeypatch, memory_keyring
):
    respx.post(EP.token).respond(
        200,
        json={
            "access_token": "ACC-LOGIN",
            "refresh_token": "REF-LOGIN",
            "expires_in": 3600,
            "patient": "PAT-LOGIN",
            "scope": "openid",
        },
    )
    tokens, store = _run_login(
        monkeypatch,
        ["/favicon.ico", "/callback?code=CODE1&state=STATE"],
        memory_keyring,
    )
    assert tokens.patient_fhir_id == "PAT-LOGIN"
    assert store.load("k") == tokens
    page = _FakeServer.instances[0].responses[-1].decode()
    assert "You can close this tab" in page
    for secret in ("ACC-LOGIN", "REF-LOGIN", "PAT-LOGIN", "CODE1"):
        assert secret not in page


@respx.mock
def test_idle_connection_is_ignored_and_real_callback_served(monkeypatch, memory_keyring):
    respx.post(EP.token).respond(
        200, json={"access_token": "A", "expires_in": 60, "patient": "P", "scope": "s"}
    )
    tokens, _ = _run_login(
        monkeypatch, ["IDLE", "IDLE", "/callback?code=C&state=STATE"], memory_keyring
    )
    assert tokens.patient_fhir_id == "P"
    assert _FakeServer.instances[0].handler_cls.timeout == 10  # idle sockets time out


def test_overall_deadline_still_honored_with_idle_connections(monkeypatch, memory_keyring):
    from nicu.fhir import oauth

    clock = iter(range(0, 100000, 100))  # each monotonic() call advances 100 s
    monkeypatch.setattr(oauth.time, "monotonic", lambda: next(clock))
    with pytest.raises(oauth.LoginError, match="timed out"):
        _run_login(monkeypatch, ["IDLE"] * 50, memory_keyring)


@respx.mock
def test_missing_patient_in_token_response_saves_nothing(monkeypatch, memory_keyring):
    from nicu.fhir.oauth import LoginError

    respx.post(EP.token).respond(
        200, json={"access_token": "A", "expires_in": 60, "scope": "s"}
    )
    with pytest.raises(LoginError, match="no patient selected"):
        _run_login(monkeypatch, ["/callback?code=C&state=STATE"], memory_keyring)
    assert TokenStore("svc-login").load("k") is None


@respx.mock
def test_token_http_error_reports_step_and_status_only(monkeypatch, memory_keyring):
    from nicu.fhir.oauth import LoginError

    respx.post(EP.token).respond(500, text="BODY-SENTINEL")
    with pytest.raises(LoginError) as ei:
        _run_login(monkeypatch, ["/callback?code=C&state=STATE"], memory_keyring)
    msg = str(ei.value)
    assert "token exchange" in msg and "500" in msg and "HTTPStatusError" in msg
    assert "BODY-SENTINEL" not in msg and "fhir.example.test" not in msg


def test_run_local_login_error_param_not_in_message(monkeypatch, memory_keyring):
    from nicu.fhir.oauth import LoginError

    with pytest.raises(LoginError) as ei:
        _run_login(
            monkeypatch,
            ["/callback?error=SENTINEL-XYZ&state=STATE"],
            memory_keyring,
        )
    assert "SENTINEL-XYZ" not in str(ei.value)


def test_run_local_login_state_mismatch(monkeypatch, memory_keyring):
    from nicu.fhir.oauth import LoginError

    with pytest.raises(LoginError):
        _run_login(monkeypatch, ["/callback?code=C&state=wrong"], memory_keyring)
    assert TokenStore("svc-login").load("k") is None


# --- confidential client (private_key_jwt) ---------------------------------

JWT_CFG = dataclasses.replace(CFG, client_auth="private_key_jwt")
_OK = {"access_token": "A2", "expires_in": 3600, "scope": "openid"}


def test_default_client_auth_is_none():
    assert CFG.client_auth == "none"


@respx.mock
def test_exchange_and_refresh_forms_include_assertion_only_when_given():
    route = respx.post(EP.token).respond(
        200, json={**_OK, "patient": "P1", "refresh_token": "R"}
    )
    with httpx.Client() as http:
        exchange_code(http, EP, CFG, "c", "v", NOW)
        exchange_code(http, EP, CFG, "c", "v", NOW, assertion="ASSERT-1")
        refresh(http, EP, CFG, _tokens(), NOW)
        refresh(http, EP, CFG, _tokens(), NOW, assertion="ASSERT-2")
    forms = [parse_qs(c.request.content.decode()) for c in route.calls]
    assert "client_assertion" not in forms[0] and "client_assertion_type" not in forms[0]
    assert forms[1]["client_assertion"] == ["ASSERT-1"]
    assert forms[1]["client_assertion_type"] == [ASSERTION_TYPE]
    assert "client_assertion" not in forms[2]
    assert forms[3]["client_assertion"] == ["ASSERT-2"]
    assert forms[3]["client_assertion_type"] == [ASSERTION_TYPE]


def _manager(memory_keyring, with_key=True, cfg=JWT_CFG, tokens=None, now=NOW):
    store = TokenStore("svc-mgr")
    store.save("k", tokens or _tokens())
    keys = SigningKeyStore("svc-mgr")
    jwk = None
    if with_key:
        pem, jwk = generate_signing_key()
        keys.save(pem)
    http = httpx.Client()
    mgr = TokenManager(store, "k", EP, cfg, http, lambda: now, signing_keys=keys)
    return mgr, store, jwk


@respx.mock
def test_token_manager_sends_fresh_assertion_per_refresh(memory_keyring):
    route = respx.post(EP.token).respond(200, json=_OK)
    mgr, _, jwk = _manager(memory_keyring)
    mgr.force_refresh()
    mgr.force_refresh()
    forms = [parse_qs(c.request.content.decode()) for c in route.calls]
    a1, a2 = (f["client_assertion"][0] for f in forms)
    assert a1 != a2
    for f, a in zip(forms, (a1, a2), strict=True):
        assert f["client_assertion_type"] == [ASSERTION_TYPE]
        claims = jwt.decode(
            a,
            jwt.PyJWK(jwk).key,
            algorithms=["RS384"],
            audience=EP.token,
            options={"verify_exp": False, "verify_iat": False, "verify_nbf": False},
        )
        assert claims["iss"] == claims["sub"] == CFG.client_id
        assert claims["iat"] == int(NOW.timestamp())


@respx.mock
def test_token_manager_without_private_key_jwt_sends_no_assertion(memory_keyring):
    route = respx.post(EP.token).respond(200, json=_OK)
    mgr, _, _ = _manager(memory_keyring, with_key=False, cfg=CFG)
    mgr.force_refresh()
    assert "client_assertion" not in parse_qs(route.calls[0].request.content.decode())


@respx.mock
def test_token_manager_missing_key_raises_login_error_and_sends_nothing(memory_keyring):
    route = respx.post(EP.token).respond(200, json=_OK)
    mgr, store, _ = _manager(memory_keyring, with_key=False)
    with pytest.raises(LoginError, match="no signing key; run nicu keygen"):
        mgr.force_refresh()
    assert not route.called
    assert store.load("k") == _tokens()


@respx.mock
def test_rolling_refresh_token_saved_immediately(memory_keyring):
    respx.post(EP.token).respond(
        200, json={**_OK, "refresh_token": "REFRESH-ROLLED"}
    )
    mgr, store, _ = _manager(memory_keyring)
    events: list[str] = []
    real_save = store.save

    def spy_save(key, tokens):
        events.append(f"save:{tokens.refresh_token}")
        real_save(key, tokens)

    store.save = spy_save
    access = mgr.force_refresh()
    events.append(f"use:{access}")  # the caller uses the access token only after return
    assert events == ["save:REFRESH-ROLLED", "use:A2"]
    assert store.load("k").refresh_token == "REFRESH-ROLLED"


@respx.mock
def test_run_local_login_sends_assertion_when_private_key_jwt(monkeypatch, memory_keyring):
    from nicu.fhir import oauth

    route = respx.post(EP.token).respond(
        200, json={**_OK, "patient": "P", "refresh_token": "R"}
    )
    pem, _ = generate_signing_key()
    SigningKeyStore("svc-login").save(pem)
    _FakeServer.paths, _FakeServer.instances = [], []
    monkeypatch.setattr(oauth, "HTTPServer", _FakeServer)
    monkeypatch.setattr(oauth, "discover", lambda http, base: EP)

    def fake_browser(url):
        state = parse_qs(urlparse(url).query)["state"][0]
        _FakeServer.paths = [f"/callback?code=C&state={state}"]

    oauth.run_local_login(
        JWT_CFG,
        TokenStore("svc-login"),
        "k",
        open_browser=fake_browser,
        signing_keys=SigningKeyStore("svc-login"),
    )
    form = parse_qs(route.calls[0].request.content.decode())
    assert form["client_assertion_type"] == [ASSERTION_TYPE]
    assert form["client_assertion"][0].count(".") == 2


def test_run_local_login_missing_key_raises_before_browser(monkeypatch, memory_keyring):
    from nicu.fhir import oauth

    opened = []
    monkeypatch.setattr(oauth, "discover", lambda http, base: EP)
    with pytest.raises(LoginError, match="no signing key; run nicu keygen"):
        oauth.run_local_login(
            JWT_CFG,
            TokenStore("svc-login"),
            "k",
            open_browser=opened.append,
            signing_keys=SigningKeyStore("svc-login"),
        )
    assert opened == []
