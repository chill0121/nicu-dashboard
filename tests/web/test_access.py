"""Task 7: Cloudflare Access token verification (synthetic key, fake certs, no network)."""

import json
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import httpx
import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from nicu.cli import SERVE_NEEDS_ACCESS, main
from nicu.config import AccessConfig
from nicu.web.access import (
    FETCH_PHASE_TIMEOUT,
    FORCED_REFETCH_MIN,
    MAX_TOKEN_LIFETIME,
    REFRESH_AFTER,
    STALE_GRACE,
    TOKEN_HEADER,
    AccessDenied,
    CachedCertSource,
    certs_url,
    http_fetcher,
    parse_certs,
    verify_access_jwt,
)
from nicu.web.app import FORBIDDEN_BODY, MARKER_HEADER, create_app, is_loopback_host
from nicu.web.auth import HEADER, resolve_identity
from tests.test_cli_serve import CONFIG
from tests.web.access_keys import (
    ACCESS,
    AUD,
    DROP,
    ISS,
    KID,
    OTHER_PRIVATE,
    PRIVATE,
    PUBLIC,
    REAL_DEFAULT_CERT_SOURCE,
    TEAM,
    FakeCerts,
    as_user,
    claims_for,
    hs256_with_public_key,
    public_jwk,
    sign,
    tampered,
    unsigned_none,
)
from tests.web.test_app_skeleton import make_cfg

T0 = datetime(2026, 12, 18, 12, tzinfo=UTC)
TS = T0.timestamp()


def verify(token, certs=None, now=T0, access=ACCESS):
    return verify_access_jwt(token, access, certs or FakeCerts(), now)


def denied(token, certs=None, now=T0, access=ACCESS):
    with pytest.raises(AccessDenied) as e:
        verify(token, certs, now, access)
    assert str(e.value) == "" and e.value.args == ()  # no detail text, ever
    return True


# --- verify_access_jwt -----------------------------------------------------------------


def test_valid_token_returns_lowercase_email():
    assert verify(sign("P@Example.COM", TS)) == "p@example.com"


def test_aud_as_plain_string_also_accepted():
    assert verify(sign("p@example.com", TS, aud=AUD)) == "p@example.com"


def test_nbf_optional():
    assert verify(sign("p@example.com", TS, nbf=DROP)) == "p@example.com"


def test_expired():
    tok = sign("p@example.com", TS - 7 * 3600)  # exp = issue + 6 h
    assert denied(tok)


def test_expired_just_now_beyond_leeway():
    tok = sign("p@example.com", TS, exp=int(TS) - 61)
    assert denied(tok)


def test_not_yet_valid_nbf():
    assert denied(sign("p@example.com", TS, nbf=int(TS) + 600))


def test_issued_in_the_future():
    assert denied(sign("p@example.com", TS, iat=int(TS) + 600, nbf=DROP))


@pytest.mark.parametrize("aud", ["other-aud", ["other-aud"], [], AUD.upper(), [AUD + "x"]])
def test_wrong_aud(aud):
    assert denied(sign("p@example.com", TS, aud=aud))


@pytest.mark.parametrize(
    "iss",
    [
        "https://other.example.cloudflareaccess.com",
        TEAM,  # bare host, no scheme
        f"http://{TEAM}",
        f"https://{TEAM}/",
        [ISS],
    ],
)
def test_wrong_iss(iss):
    assert denied(sign("p@example.com", TS, iss=iss))


@pytest.mark.parametrize("claim", ["exp", "iat", "aud", "iss", "email"])
def test_required_claims(claim):
    assert denied(sign("p@example.com", TS, **{claim: DROP}))


@pytest.mark.parametrize("bad", ["", "   ", 5, None, ["p@example.com"], "no-at-sign"])
def test_bad_email_claim(bad):
    assert denied(sign("p@example.com", TS, email=bad))


@pytest.mark.parametrize("bad", ["123", True, None])
def test_bad_exp_type(bad):
    assert denied(sign("p@example.com", TS, exp=bad))


def test_alg_none():
    assert denied(unsigned_none("p@example.com", TS))


def test_hs256_with_public_key_as_secret():
    assert denied(hs256_with_public_key("p@example.com", TS))


def test_tampered_payload():
    assert denied(tampered("p@example.com", "f@example.com"))


def test_signed_by_other_key_same_kid():
    assert denied(sign("p@example.com", TS, key=OTHER_PRIVATE))


@pytest.mark.parametrize("tok", [None, "", "abc", "a.b.c", "x" * 20000])
def test_missing_or_garbage_token(tok):
    assert denied(tok)


def test_missing_kid_denied_without_any_refetch():
    certs = FakeCerts()
    assert denied(sign("p@example.com", TS, kid=None), certs)
    assert all(not force for _, force in certs.calls)


def test_unknown_kid_triggers_exactly_one_forced_refetch():
    certs = FakeCerts()
    assert denied(sign("p@example.com", TS, kid="kid-unknown"), certs)
    assert [force for _, force in certs.calls] == [False, True]


def test_unknown_kid_found_after_refetch():
    class Rotating(FakeCerts):
        def get(self, now, force=False):
            self.calls.append((now, force))
            return {"kid-new": PUBLIC} if force else {KID: PUBLIC}

    certs = Rotating()
    assert verify(sign("p@example.com", TS, kid="kid-new"), certs) == "p@example.com"
    assert [force for _, force in certs.calls] == [False, True]


def test_cert_source_failure_denies():
    class Down:
        def get(self, now, force=False):
            raise AccessDenied

    assert denied(sign("p@example.com", TS), Down())


def test_wrong_team_config_denies():
    other = AccessConfig("other.example.cloudflareaccess.com", AUD)
    assert denied(sign("p@example.com", TS), access=other)


# --- review M1-M3: finite whole-number times, lifetime cap, ASCII emails ------------------


def _raw_token(payload_json: str) -> str:
    return jwt.api_jws.encode(payload_json.encode(), PRIVATE, algorithm="RS256",
                              headers={"kid": KID})


def _payload_with(claim: str, literal: str) -> str:
    body = json.loads(json.dumps(claims_for("p@example.com", TS)))
    body[claim] = "__X__"
    return json.dumps(body).replace('"__X__"', literal)


@pytest.mark.parametrize("claim", ["exp", "iat", "nbf"])
@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_non_finite_times_denied(claim, literal):
    assert denied(_raw_token(_payload_with(claim, literal)))


@pytest.mark.parametrize("claim", ["exp", "iat", "nbf"])
def test_non_integer_times_denied(claim):
    base = claims_for("p@example.com", TS)[claim]
    assert denied(sign("p@example.com", TS, **{claim: base + 0.5}))


def test_whole_number_float_time_accepted():
    assert verify(sign("p@example.com", TS, exp=float(int(TS) + 3600))) == "p@example.com"


def test_huge_int_exp_denied():
    assert denied(sign("p@example.com", TS, exp=10**400))


def test_lifetime_cap():
    day = 86400
    ok = sign("p@example.com", TS, iat=int(TS) - 29 * day, nbf=DROP, exp=int(TS) + day)
    assert verify(ok) == "p@example.com"  # 30 days
    long_ = sign("p@example.com", TS, iat=int(TS) - 31 * day, nbf=DROP, exp=int(TS) + day)
    assert denied(long_)  # 32 days
    assert denied(sign("p@example.com", TS, exp=int(TS) + 100 * 365 * day))
    assert MAX_TOKEN_LIFETIME == timedelta(days=31)


def test_iat_in_future_denied_even_within_a_day():
    assert denied(sign("p@example.com", TS, iat=int(TS) + 3600, nbf=DROP))
    assert denied(sign("p@example.com", TS, iat=int(TS) + 2 * 86400, nbf=DROP))


@pytest.mark.parametrize(
    "email", ["\u212aate@example.com", "p@ex\u00e1mple.com", "p\u0130@example.com",
              " p@example.com", "p@example.com\n"]
)
def test_non_ascii_or_padded_email_claim_denied(email):
    assert denied(sign("p@example.com", TS, email=email))


def test_non_ascii_header_denied():
    web = make_cfg().web
    assert resolve_identity({HEADER: "\u212a@example.com"}, web, True, "k@example.com") is None
    assert resolve_identity({HEADER: "p@example.com"}, web, True, "\u0440@example.com") is None


# --- CachedCertSource: 1 h refresh, 24 h stale grace, rate-limited forced refetch --------


class Fetcher:
    def __init__(self, doc=None):
        self.doc = doc if doc is not None else {"keys": [public_jwk()]}
        self.down = False
        self.count = 0

    def __call__(self):
        self.count += 1
        if self.down:
            raise httpx.ConnectError("synthetic outage")
        return self.doc


def test_constants():
    assert REFRESH_AFTER == timedelta(hours=1)
    assert STALE_GRACE == timedelta(hours=24)
    assert FORCED_REFETCH_MIN == timedelta(seconds=60)


def test_cache_fetches_once_within_an_hour():
    f = Fetcher()
    src = CachedCertSource(f)
    assert KID in src.get(T0)
    assert KID in src.get(T0 + timedelta(minutes=59))
    assert f.count == 1
    src.get(T0 + timedelta(minutes=61))
    assert f.count == 2


def test_outage_with_fresh_cache_ok():
    f = Fetcher()
    src = CachedCertSource(f)
    src.get(T0)
    f.down = True
    assert verify(sign("p@example.com", TS + 1800), src, T0 + timedelta(minutes=30)) == "p@example.com"


def test_outage_with_stale_cache_under_24h_ok():
    f = Fetcher()
    src = CachedCertSource(f)
    src.get(T0)
    f.down = True
    later = T0 + timedelta(hours=23)
    assert verify(sign("p@example.com", later.timestamp()), src, later) == "p@example.com"


def test_outage_with_25h_old_cache_denied():
    f = Fetcher()
    src = CachedCertSource(f)
    src.get(T0)
    f.down = True
    later = T0 + timedelta(hours=25)
    assert denied(sign("p@example.com", later.timestamp()), src, later)


def test_outage_with_no_cache_denied():
    f = Fetcher()
    f.down = True
    assert denied(sign("p@example.com", TS), CachedCertSource(f))


def test_outage_retry_is_throttled():
    f = Fetcher()
    src = CachedCertSource(f)
    src.get(T0)
    f.down = True
    later = T0 + timedelta(hours=2)
    for s in range(30):
        src.get(later + timedelta(seconds=s))
    assert f.count == 2  # one failed retry, not one per request
    src.get(later + timedelta(seconds=61))
    assert f.count == 3


def test_recovers_after_outage():
    f = Fetcher()
    f.down = True
    src = CachedCertSource(f)
    with pytest.raises(AccessDenied):
        src.get(T0)
    f.down = False
    assert KID in src.get(T0 + timedelta(seconds=61))


def test_empty_or_bad_doc_does_not_replace_cache():
    f = Fetcher()
    src = CachedCertSource(f)
    src.get(T0)
    f.doc = {"keys": []}
    assert KID in src.get(T0 + timedelta(hours=2))
    f.doc = "not json object"
    assert KID in src.get(T0 + timedelta(hours=3))


def test_forced_refetch_rate_limited_to_once_per_minute():
    f = Fetcher()
    src = CachedCertSource(f)
    src.get(T0)
    for s in range(50):  # a burst of tokens with random kids
        src.get(T0 + timedelta(seconds=s), force=True)
    assert f.count == 2
    src.get(T0 + timedelta(seconds=60), force=True)
    assert f.count == 3


def test_unknown_kid_burst_is_not_a_dos_amplifier():
    f = Fetcher()
    src = CachedCertSource(f)
    for i in range(100):
        with pytest.raises(AccessDenied):
            verify_access_jwt(sign("p@example.com", TS, kid=f"kid-{i}"), ACCESS, src, T0)
    assert f.count == 2  # the initial fetch plus one forced refetch


def test_get_returns_a_copy():
    src = CachedCertSource(Fetcher())
    src.get(T0).clear()
    assert KID in src.get(T0)


class Gate:
    """A fetcher that blocks until released; counts calls."""

    def __init__(self, doc=None):
        import threading

        self.doc = doc if doc is not None else {"keys": [public_jwk()]}
        self.go = threading.Event()
        self.entered = threading.Event()
        self.count = 0

    def __call__(self):
        self.count += 1
        self.entered.set()
        self.go.wait(5)
        return self.doc


def test_refresh_is_single_flight_and_others_use_the_cache():
    import threading

    f = Fetcher()
    gate = Gate()
    src = CachedCertSource(f)
    src.get(T0)
    src._fetch = gate  # the next fetch blocks
    later = T0 + timedelta(hours=2)
    t = threading.Thread(target=src.get, args=(later,))
    t.start()
    assert gate.entered.wait(5)
    started = time.monotonic()
    for _ in range(20):
        assert KID in src.get(later)  # served from cache, no wait, no second fetch
    assert time.monotonic() - started < 1
    assert gate.count == 1
    gate.go.set()
    t.join(5)
    assert gate.count == 1


def test_empty_cache_waits_for_the_one_inflight_fetch():
    import threading

    gate = Gate()
    src = CachedCertSource(gate)
    results = []
    t = threading.Thread(target=lambda: results.append(src.get(T0)))
    t.start()
    assert gate.entered.wait(5)
    waiter = threading.Thread(target=lambda: results.append(src.get(T0)))
    waiter.start()
    gate.go.set()
    t.join(5)
    waiter.join(5)
    assert gate.count == 1 and len(results) == 2 and all(KID in r for r in results)


def test_empty_cache_wait_is_bounded(monkeypatch):
    import threading

    import nicu.web.access as access_mod

    monkeypatch.setattr(access_mod, "FETCH_WAIT_S", 0.2)
    gate = Gate()
    src = CachedCertSource(gate)
    t = threading.Thread(target=lambda: src.get(T0))  # the fetcher; gets keys once released
    t.start()
    assert gate.entered.wait(5)
    started = time.monotonic()
    with pytest.raises(AccessDenied):
        src.get(T0)
    assert time.monotonic() - started < 2
    gate.go.set()
    t.join(5)


def test_base_exception_in_fetch_does_not_leave_the_flight_stuck():
    class Cancelled(BaseException):
        pass

    calls = []

    def fetch():
        calls.append(1)
        if len(calls) == 1:
            raise Cancelled
        return {"keys": [public_jwk()]}

    src = CachedCertSource(fetch)
    with pytest.raises(Cancelled):
        src.get(T0)
    assert src._inflight is None  # flag cleared, waiters woken
    assert KID in src.get(T0 + timedelta(seconds=61))  # a later fetch runs
    assert len(calls) == 2


def test_waiter_is_woken_when_the_fetch_dies():
    import threading

    class Cancelled(BaseException):
        pass

    gate = Gate()

    def dying():
        gate()
        raise Cancelled

    src = CachedCertSource(dying)
    t = threading.Thread(target=lambda: pytest.raises(Cancelled, src.get, T0))
    t.start()
    assert gate.entered.wait(5)
    started = time.monotonic()
    waiter_result = []

    def waiter():
        try:
            src.get(T0)
        except AccessDenied:
            waiter_result.append("denied")

    w = threading.Thread(target=waiter)
    w.start()
    gate.go.set()
    t.join(5)
    w.join(5)
    assert waiter_result == ["denied"] and time.monotonic() - started < 2


def test_http_fetcher_deadline_checked_before_the_body(monkeypatch):
    import nicu.web.access as access_mod

    clock = iter([0.0] + [10.0] * 50)  # headers arrived after the deadline
    monkeypatch.setattr(access_mod.time, "monotonic", lambda: next(clock))
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"keys": []})))
    with pytest.raises(TimeoutError):
        http_fetcher(TEAM, client)()


def test_http_fetcher_passes_phase_timeouts_to_an_injected_client():
    seen = []

    def handler(request):
        seen.append(request.extensions["timeout"])
        return httpx.Response(200, json={"keys": [public_jwk()]})

    client = httpx.Client(transport=httpx.MockTransport(handler), timeout=60.0)
    http_fetcher(TEAM, client)()
    assert seen[0] == {"connect": 2.0, "read": 1.0, "write": 1.0, "pool": 1.0}


def test_fetch_does_not_hold_the_lock():
    import threading

    gate = Gate()
    src = CachedCertSource(gate)
    t = threading.Thread(target=lambda: src.get(T0))
    t.start()
    assert gate.entered.wait(5)
    assert src._lock.acquire(timeout=1)  # free while the fetch runs
    src._lock.release()
    gate.go.set()
    t.join(5)


# --- cert document parsing and the httpx fetcher ------------------------------------------


def _pem_cert(private, kid):
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private.public_key())
        .serial_number(1)
        .not_valid_before(T0 - timedelta(days=1))
        .not_valid_after(T0 + timedelta(days=365))
        .sign(private, hashes.SHA256())
    )
    return {"kid": kid, "cert": cert.public_bytes(serialization.Encoding.PEM).decode()}


def test_parse_jwks_keys():
    keys = parse_certs({"keys": [public_jwk()]})
    assert set(keys) == {KID}


def test_parse_cloudflare_full_shape():
    doc = {
        "keys": [public_jwk()],
        "public_cert": _pem_cert(PRIVATE, KID),
        "public_certs": [_pem_cert(PRIVATE, KID), _pem_cert(OTHER_PRIVATE, "kid-2")],
    }
    keys = parse_certs(doc)
    assert set(keys) == {KID, "kid-2"}


def test_parse_pem_only_shape():
    keys = parse_certs({"public_certs": [_pem_cert(PRIVATE, KID)]})
    assert verify(sign("p@example.com", TS), FakeCerts(keys)) == "p@example.com"


def test_parse_skips_bad_entries():
    small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    doc = {
        "keys": [
            {"kty": "oct", "k": "c2VjcmV0", "kid": "hmac"},  # symmetric: never
            {**public_jwk(), "kid": "enc", "use": "enc"},
            {**public_jwk(), "kid": "es", "alg": "ES256"},
            {**public_jwk(), "kid": ""},
            {k: v for k, v in public_jwk().items() if k != "kid"},
            public_jwk(small.public_key(), "small"),  # under 2048 bits
            "junk",
            public_jwk(),
        ],
        "public_certs": [{"kid": "bad", "cert": "not a pem"}, "junk"],
    }
    assert set(parse_certs(doc)) == {KID}


def test_parse_private_jwk_keeps_public_only():
    d = jwt.algorithms.RSAAlgorithm.to_jwk(PRIVATE, as_dict=True)
    d["kid"] = KID
    keys = parse_certs({"keys": [d]})
    assert isinstance(keys[KID], rsa.RSAPublicKey)


@pytest.mark.parametrize("doc", [None, [], "x", {"keys": "x"}, {"keys": [], "public_certs": []}])
def test_parse_garbage_is_empty(doc):
    assert parse_certs(doc) == {}


def test_certs_url():
    assert certs_url(TEAM) == "https://team.example.cloudflareaccess.com/cdn-cgi/access/certs"


def test_http_fetcher_uses_https_certs_url_and_no_redirects():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"keys": [public_jwk()]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    doc = http_fetcher(TEAM, client)()
    assert str(seen[0].url) == certs_url(TEAM)
    assert seen[0].method == "GET"
    assert set(parse_certs(doc)) == {KID}


@pytest.mark.parametrize(
    "resp",
    [
        httpx.Response(302, headers={"Location": "https://evil.example.com/certs"}),
        httpx.Response(500),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, content=b"{" + b" " * (2 * 1024 * 1024) + b"}"),
    ],
)
def test_http_fetcher_failures_raise(resp):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: resp))
    src = CachedCertSource(http_fetcher(TEAM, client))
    with pytest.raises(AccessDenied):
        src.get(T0)


def test_http_fetcher_overall_deadline(monkeypatch):
    import nicu.web.access as access_mod

    clock = iter([0.0] + [10.0] * 50)  # the deadline is passed after the first chunk
    monkeypatch.setattr(access_mod.time, "monotonic", lambda: next(clock))

    def handler(request):
        return httpx.Response(200, content=iter([b'{"keys":', b" []}"]))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(TimeoutError):
        http_fetcher(TEAM, client)()


def test_real_default_cert_source_end_to_end(monkeypatch):
    """Review M6: the real default_cert_source -> http_fetcher -> httpx path, on a mock
    transport (the autouse fake is bypassed by using the saved original)."""
    import sqlite3

    import nicu.web.access as access_mod

    seen, made = [], []
    real_client = httpx.Client

    def fake_client(**kwargs):
        made.append(kwargs)

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"keys": [public_jwk()]})

        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(access_mod.httpx, "Client", fake_client)
    source = REAL_DEFAULT_CERT_SOURCE(TEAM)
    assert isinstance(source, CachedCertSource)
    app = create_app(make_cfg(), conn_factory=lambda: sqlite3.connect(":memory:"),
                     deployed=True, refresh_run=lambda: 0, access_certs=source)
    c = TestClient(app)
    r = c.get("/", headers=as_user("p@example.com"))
    assert r.status_code == 200 and "Parent 1" in r.text
    assert [str(q.url) for q in seen] == [certs_url(TEAM)]
    assert made[0]["follow_redirects"] is False and made[0]["verify"] is True
    assert made[0]["timeout"] == FETCH_PHASE_TIMEOUT
    sent = seen[0].extensions["timeout"]  # the per-request limits actually used
    assert sent["read"] <= 1.0 and sent["connect"] <= 2.0 and sent["pool"] <= 1.0
    assert_denied(c.get("/", headers=as_user("p@example.com", sign("p@example.com", aud="x"))))


# --- resolve_identity in deployed mode ----------------------------------------------------


WEB = make_cfg().web


def test_deployed_needs_verified_email():
    assert resolve_identity({HEADER: "p@example.com"}, WEB, True) is None
    assert resolve_identity({HEADER: "p@example.com"}, WEB, True, None) is None


def test_deployed_header_must_match_claim_case_insensitive():
    ident = resolve_identity({HEADER: " P@Example.com "}, WEB, True, "p@example.com")
    assert ident is not None and ident.email == "p@example.com" and ident.role == "parent"


def test_deployed_header_claim_mismatch():
    assert resolve_identity({HEADER: "f@example.com"}, WEB, True, "p@example.com") is None


def test_deployed_missing_header_with_claim():
    assert resolve_identity({}, WEB, True, "p@example.com") is None


def test_deployed_claim_not_in_config():
    assert resolve_identity({HEADER: "z@example.com"}, WEB, True, "z@example.com") is None


def test_local_mode_ignores_verified_email():
    web = make_cfg(dev_user="f@example.com").web
    ident = resolve_identity({}, web, False, "p@example.com")
    assert ident is not None and ident.email == "f@example.com"


# --- the app -------------------------------------------------------------------------------


LOOPBACK = "http://127.0.0.1:8000"


def app_client(certs=None, deployed=True, public_host=None, access_clock=None, dev_user=None,
               base_url=None):
    import dataclasses
    import sqlite3

    cfg = make_cfg(dev_user)  # public_host "testserver" unless overridden
    if public_host is not None:
        cfg = dataclasses.replace(cfg, web=dataclasses.replace(cfg.web, public_host=public_host))
    kwargs = {"access_certs": certs if certs is not None else FakeCerts()}
    if access_clock is not None:
        kwargs["access_clock"] = access_clock
    app = create_app(
        cfg,
        conn_factory=lambda: sqlite3.connect(":memory:"),
        clock=lambda: T0,
        deployed=deployed,
        refresh_run=lambda: 0,
        **kwargs,
    )
    url = base_url or ("http://testserver" if deployed else LOOPBACK)
    return TestClient(app, raise_server_exceptions=False, base_url=url)


def assert_denied(r):
    assert r.status_code == 403
    assert r.text == FORBIDDEN_BODY
    assert r.headers[MARKER_HEADER] == "1"  # the app marks its 403s too
    assert r.headers["cache-control"] == "no-store"


def test_app_valid_token_200_with_marker():
    r = app_client().get("/", headers=as_user("p@example.com"))
    assert r.status_code == 200
    assert r.headers[MARKER_HEADER] == "1"
    assert "Parent 1" in r.text


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {HEADER: "p@example.com"},  # header alone is no longer enough
        {TOKEN_HEADER: sign("p@example.com")},  # token without the email header
        as_user("p@example.com", sign("f@example.com")),  # header and claim differ
        as_user("z@example.com"),  # valid token, email not in config
        as_user("p@example.com", sign("p@example.com", time.time() - 7 * 3600)),
        as_user("p@example.com", sign("p@example.com", aud="other-aud")),
        as_user("p@example.com", sign("p@example.com", iss="https://other.example.com")),
        as_user("p@example.com", unsigned_none()),
        as_user("p@example.com", hs256_with_public_key()),
        as_user("f@example.com", tampered("p@example.com", "f@example.com")),
        as_user("p@example.com", sign("p@example.com", kid="kid-unknown")),
    ],
)
def test_app_denials_are_generic(headers):
    c = app_client()
    for path in ("/", "/patient/x", "/static/app.css", "/nope"):
        assert_denied(c.get(path, headers=headers))
    assert_denied(c.post("/refresh", headers={**headers, "Origin": "http://testserver"}))


def test_app_denial_has_no_detail_about_the_request():
    tok = sign("z@example.com")
    r = app_client().get("/", headers=as_user("z@example.com", tok))
    assert_denied(r)
    assert "z@example.com" not in r.text and tok not in r.text


def test_app_duplicate_token_headers_denied():
    c = app_client()
    tok = sign("p@example.com")
    r = c.get("/", headers=[(HEADER, "p@example.com"), (TOKEN_HEADER, tok), (TOKEN_HEADER, tok)])
    assert_denied(r)


def test_app_duplicate_email_headers_denied():
    c = app_client()
    tok = sign("p@example.com")
    r = c.get("/", headers=[(HEADER, "p@example.com"), (HEADER, "f@example.com"),
                            (TOKEN_HEADER, tok)])
    assert_denied(r)


def test_app_uses_access_clock_for_expiry():
    tok = sign("p@example.com", TS)
    ok = app_client(access_clock=lambda: T0 + timedelta(hours=1))
    assert ok.get("/", headers=as_user("p@example.com", tok)).status_code == 200
    late = app_client(access_clock=lambda: T0 + timedelta(hours=7))
    assert_denied(late.get("/", headers=as_user("p@example.com", tok)))


def test_app_cert_outage_no_cache_denied():
    f = Fetcher()
    f.down = True
    c = app_client(certs=CachedCertSource(f))
    assert_denied(c.get("/", headers=as_user("p@example.com")))


def test_app_cert_source_crash_fails_closed():
    class Crash:
        def get(self, now, force=False):
            raise RuntimeError("sentinel-crash")

    r = app_client(certs=Crash()).get("/", headers=as_user("p@example.com"))
    assert_denied(r)
    assert "sentinel" not in r.text


def test_app_family_role_403_unchanged():
    r = app_client().post(
        "/refresh", headers={**as_user("f@example.com"), "Origin": "http://testserver"}
    )
    assert r.status_code == 403
    assert r.headers[MARKER_HEADER] == "1"  # the app marks its 403s too


def test_app_404_for_signed_in_user_has_marker():
    r = app_client().get("/nope", headers=as_user("p@example.com"))
    assert r.status_code == 404 and r.headers[MARKER_HEADER] == "1"


def test_healthz_open_without_token_deployed_and_no_cert_fetch():
    certs = FakeCerts()
    r = app_client(certs=certs).get("/healthz")
    assert r.status_code == 200 and r.headers[MARKER_HEADER] == "1"
    assert certs.calls == []


def test_healthz_open_locally_without_token():
    r = app_client(deployed=False, dev_user=None).get("/healthz")
    assert r.status_code == 200


def test_local_mode_unchanged_no_token_needed():
    c = app_client(deployed=False, dev_user="p@example.com")
    r = c.get("/")
    assert r.status_code == 200 and r.headers[MARKER_HEADER] == "1"
    assert_denied(app_client(deployed=False, dev_user=None).get("/"))


@pytest.mark.parametrize(
    "missing",
    [
        {"access": None},
        {"public_host": None},
        {"public_host": ""},
        {"public_host": "   "},
        {"public_host": " dashboard.example.com"},
        {"public_host": "dashboard.example.com "},
        {"public_host": "dashboard.example.com\t"},
        {"public_host": "dashboard .example.com"},
    ],
)
def test_create_app_deployed_without_access_or_public_host_refuses(missing):
    import dataclasses
    import sqlite3

    cfg = make_cfg()
    cfg = dataclasses.replace(cfg, web=dataclasses.replace(cfg.web, **missing))
    with pytest.raises(ValueError):
        create_app(cfg, conn_factory=lambda: sqlite3.connect(":memory:"), deployed=True)
    create_app(cfg, conn_factory=lambda: sqlite3.connect(":memory:"), deployed=False)


def test_create_app_default_cert_source_is_https_team_certs(monkeypatch):
    import sqlite3

    import nicu.web.access as access_mod

    seen = []
    monkeypatch.setattr(access_mod, "default_cert_source", lambda team: seen.append(team) or FakeCerts())
    create_app(make_cfg(), conn_factory=lambda: sqlite3.connect(":memory:"), deployed=True)
    assert seen == [TEAM]


# --- Host header validation (deployed with public_host) ----------------------------------

PUBLIC_HOST = "dashboard.example.com"


@pytest.mark.parametrize(
    "host",
    [PUBLIC_HOST, "DASHBOARD.example.com", "127.0.0.1:8000", "127.0.0.1", "localhost:8000"],
)
def test_host_allowed(host):
    c = app_client(public_host=PUBLIC_HOST)
    assert c.get("/healthz", headers={"Host": host}).status_code == 200
    assert c.get("/", headers={**as_user("p@example.com"), "Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "evil.example.com",
        "dashboard.example.com.evil.example.com",
        "www.dashboard.example.com",
        "dashboard.example.com:8443",
        "testserver",
        "",
        "127.0.0.2",
    ],
)
def test_host_rejected(host):
    certs = FakeCerts()
    c = app_client(public_host=PUBLIC_HOST, certs=certs)
    assert_denied(c.get("/", headers={**as_user("p@example.com"), "Host": host}))
    assert_denied(c.get("/healthz", headers={"Host": host}))
    assert certs.calls == []  # rejected before any token work


@pytest.mark.parametrize("host", ["[::1]:8000", "[::1]", "localhost"])
def test_host_loopback_forms_allowed_deployed(host):
    c = app_client(public_host=PUBLIC_HOST)
    assert c.get("/healthz", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host", ["localhost:", "127.0.0.1:80:80", "[::1]x", "[::2]:8000", "::1"]
)
def test_host_odd_loopback_forms_rejected(host):
    assert_denied(app_client(public_host=PUBLIC_HOST).get("/healthz", headers={"Host": host}))


@pytest.mark.parametrize(
    ("host", "ok"),
    [("127.0.0.1", True), ("[::1]:1", True), ("localhost:65535", True),
     ("127.0.0.1:8\u00b2", False), ("localhost:", False), ("[::1]:", False), ("LOCALHOST", False)],
)
def test_is_loopback_host_unit(host, ok):
    assert is_loopback_host(host) is ok  # callers lowercase first


# --- local mode answers loopback only (review I1) ------------------------------------------


def local_client(public_host=PUBLIC_HOST):
    return app_client(deployed=False, dev_user="p@example.com", public_host=public_host)


@pytest.mark.parametrize("host", ["127.0.0.1:8000", "127.0.0.1", "localhost:8000", "[::1]:8000"])
def test_local_loopback_is_the_dev_user(host):
    r = local_client().get("/", headers={"Host": host})
    assert r.status_code == 200 and "Parent 1" in r.text


@pytest.mark.parametrize(
    "host", [PUBLIC_HOST, "testserver", "evil.example.com", "127.0.0.1.evil.example.com", ""]
)
def test_local_public_or_foreign_host_denied(host):
    c = local_client()
    for path in ("/", "/healthz", "/static/app.css"):
        assert_denied(c.get(path, headers={"Host": host}))


@pytest.mark.parametrize(
    "headers",
    [
        {"Cf-Ray": "synthetic-ray"},
        {"Cf-Connecting-Ip": "192.0.2.1"},
        {"CF-Access-Jwt-Assertion": "x"},
        {TOKEN_HEADER: sign("p@example.com")},
        {HEADER: "f@example.com"},
        {"cf-anything": "1"},
    ],
)
def test_local_cloudflare_header_denied(headers):
    c = local_client()
    for path in ("/", "/healthz"):
        assert_denied(c.get(path, headers=headers))  # loopback Host, but tunnel headers


def test_local_public_host_and_cloudflare_headers_denied():
    r = local_client().get("/", headers={"Host": PUBLIC_HOST, **as_user("f@example.com")})
    assert_denied(r)


def test_local_guard_holds_without_public_host_configured():
    import dataclasses
    import sqlite3

    cfg = make_cfg("p@example.com")
    cfg = dataclasses.replace(cfg, web=dataclasses.replace(cfg.web, public_host=None))
    app = create_app(cfg, conn_factory=lambda: sqlite3.connect(":memory:"), refresh_run=lambda: 0)
    c = TestClient(app, base_url=LOOPBACK)
    assert c.get("/").status_code == 200
    assert_denied(c.get("/", headers={"Host": PUBLIC_HOST}))
    assert_denied(c.get("/", headers={"Cf-Ray": "synthetic-ray"}))


# --- nicu serve --deployed ------------------------------------------------------------------


ACCESS_TOML = f"""
[web.access]
team_domain = "{TEAM}"
audience = "{AUD}"
"""


def _cfg_file(tmp_path, with_access, with_public_host=True):
    f = tmp_path / "c.toml"
    text = CONFIG.format(d=tmp_path)
    if with_public_host:
        text = text.replace("[web]\n", f'[web]\npublic_host = "{PUBLIC_HOST}"\n')
    f.write_text(text + (ACCESS_TOML if with_access else ""))
    return f


@pytest.mark.parametrize(("with_access", "with_host"), [(False, True), (True, False), (False, False)])
def test_serve_deployed_without_access_or_host_refuses(tmp_path, capsys, with_access, with_host):
    with patch("uvicorn.run") as run, patch("nicu.web.app.create_app") as ca:
        code = main(["serve", "--config", str(_cfg_file(tmp_path, with_access, with_host)),
                     "--deployed"])
    assert code == 2
    run.assert_not_called()
    ca.assert_not_called()
    assert capsys.readouterr().out.strip() == SERVE_NEEDS_ACCESS  # fixed message


def test_serve_deployed_with_access_starts(tmp_path):
    with patch("uvicorn.run") as run, patch("nicu.web.app.create_app") as ca:
        code = main(["serve", "--config", str(_cfg_file(tmp_path, True)), "--deployed"])
    assert code == 0
    assert ca.call_args.kwargs["deployed"] is True
    assert run.call_args.kwargs["host"] == "127.0.0.1"


def test_serve_local_without_access_still_starts(tmp_path):
    with patch("uvicorn.run") as run:
        assert main(["serve", "--config", str(_cfg_file(tmp_path, False))]) == 0
    run.assert_called_once()


def test_fixtures_are_synthetic():
    assert TEAM.endswith(".example.cloudflareaccess.com")
    assert json.dumps(public_jwk())  # serialisable, public parts only
    assert "d" not in public_jwk()
