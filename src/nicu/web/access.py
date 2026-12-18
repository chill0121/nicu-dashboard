"""Cloudflare Access token verification (deployed mode).

Every request that reaches the app through the tunnel carries a `Cf-Access-Jwt-Assertion`
header: an RS256 JWT signed by the team's Access keys. The app trusts the identity only when
that token verifies against keys fetched from `https://<team_domain>/cdn-cgi/access/certs`,
its issuer is exactly `https://<team_domain>`, its audience contains the configured tag and
its time claims hold. Every failure raises `AccessDenied` with no detail; nothing here logs.
"""

import json
import math
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, Protocol

import httpx
import jwt
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa

from nicu.config import AccessConfig

TOKEN_HEADER = "Cf-Access-Jwt-Assertion"
CERTS_PATH = "/cdn-cgi/access/certs"
ALGORITHMS = ["RS256"]  # the only algorithm accepted; never taken from the token
REQUIRED_CLAIMS = ["exp", "iat", "aud", "iss", "email"]
LEEWAY_S = 60  # clock skew allowed on exp / nbf / iat
MAX_TOKEN_LEN = 8192
MIN_RSA_BITS = 2048

REFRESH_AFTER = timedelta(hours=1)  # refetch certs when the cache is older than this
STALE_GRACE = timedelta(hours=24)  # a cache this old or older is never used
FORCED_REFETCH_MIN = timedelta(seconds=60)  # unknown kid: at most one forced refetch a minute
RETRY_AFTER_FAILURE = timedelta(seconds=60)  # a failed fetch is not retried sooner
FETCH_TIMEOUT_S = 5.0  # overall deadline for one fetch, checked before and per chunk
# Per-phase limits, passed on every request (also to an injected client): even a stalled
# single read ends within READ_S of the deadline check. Worst case about 5 s + 1 s.
FETCH_PHASE_TIMEOUT = httpx.Timeout(connect=2.0, read=1.0, write=1.0, pool=1.0)
FETCH_WAIT_S = 5.0  # with no usable cache, how long a request waits for the in-flight fetch
MAX_CERTS_BYTES = 1024 * 1024
MAX_TOKEN_LIFETIME = timedelta(days=31)  # exp - iat; above Access's longest session option

Keys = dict[str, rsa.RSAPublicKey]  # kid -> RSA public key


class AccessDenied(Exception):
    """The request is not from a verified Access identity. Never carries detail text."""

    def __init__(self) -> None:
        super().__init__()


class CertSource(Protocol):
    def get(self, now: datetime, force: bool = False) -> Mapping[str, Any]:
        """Current kid -> public key map; raise AccessDenied when no usable keys exist."""
        ...


def certs_url(team_domain: str) -> str:
    return f"https://{team_domain}{CERTS_PATH}"


def http_fetcher(team_domain: str, client: httpx.Client | None = None) -> Callable[[], Any]:
    """Fetch the certs document over HTTPS (TLS verified, no redirects, size-capped)."""
    url = certs_url(team_domain)
    http = client or httpx.Client(
        timeout=FETCH_PHASE_TIMEOUT,
        follow_redirects=False,
        verify=True,
    )

    def fetch() -> Any:
        deadline = time.monotonic() + FETCH_TIMEOUT_S
        body = bytearray()
        with http.stream(
            "GET", url, follow_redirects=False, timeout=FETCH_PHASE_TIMEOUT
        ) as resp:
            if resp.status_code != 200:
                raise ValueError("certs status")
            if time.monotonic() > deadline:
                raise TimeoutError("certs deadline")
            for chunk in resp.iter_bytes():
                body.extend(chunk)
                if len(body) > MAX_CERTS_BYTES:
                    raise ValueError("certs size")  # streamed: never buffers past the cap
                if time.monotonic() > deadline:
                    raise TimeoutError("certs deadline")  # a slow drip cannot hold us
        return json.loads(bytes(body))

    return fetch


def _usable_rsa(key: Any) -> rsa.RSAPublicKey | None:
    if isinstance(key, rsa.RSAPrivateKey):
        key = key.public_key()  # only ever verify with the public half
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < MIN_RSA_BITS:
        return None
    return key


def _from_jwk(entry: Any) -> tuple[str, rsa.RSAPublicKey] | None:
    if not isinstance(entry, dict):
        return None
    kid = entry.get("kid")
    if not isinstance(kid, str) or not kid:
        return None
    if entry.get("kty") != "RSA":
        return None
    if entry.get("use", "sig") != "sig" or entry.get("alg", "RS256") != "RS256":
        return None
    try:
        key = jwt.algorithms.RSAAlgorithm.from_jwk(entry)
    except Exception:  # noqa: BLE001 - malformed entry: skip it
        return None
    key = _usable_rsa(key)
    return (kid, key) if key is not None else None


def _from_pem(entry: Any) -> tuple[str, rsa.RSAPublicKey] | None:
    if not isinstance(entry, dict):
        return None
    kid, pem = entry.get("kid"), entry.get("cert")
    if not isinstance(kid, str) or not kid or not isinstance(pem, str):
        return None
    try:
        key = x509.load_pem_x509_certificate(pem.encode()).public_key()
    except Exception:  # noqa: BLE001 - malformed entry: skip it
        return None
    key = _usable_rsa(key)
    return (kid, key) if key is not None else None


def parse_certs(doc: Any) -> Keys:
    """kid -> RSA public key from Cloudflare's certs document.

    Accepts the JWKS `keys` list and the PEM `public_cert` / `public_certs` entries the
    endpoint also returns. A JWKS entry wins when both carry the same kid. Entries that are
    not RSA signing keys of at least 2048 bits are skipped.
    """
    if not isinstance(doc, dict):
        return {}
    keys: Keys = {}
    pems = doc.get("public_certs")
    pem_entries = list(pems) if isinstance(pems, list) else []
    if isinstance(doc.get("public_cert"), dict):
        pem_entries.append(doc["public_cert"])
    for entry in pem_entries:
        found = _from_pem(entry)
        if found:
            keys[found[0]] = found[1]
    jwks = doc.get("keys")
    for entry in jwks if isinstance(jwks, list) else []:
        found = _from_jwk(entry)
        if found:
            keys[found[0]] = found[1]
    return keys


class CachedCertSource:
    """Certs cache: refetch after 1 h; on failure use a cache under 24 h old, else deny.

    Forced refetches (a token with an unknown kid) happen at most once a minute, and a failed
    fetch is not retried for a minute, so neither forged tokens nor an outage turn requests
    into a stream of fetches. Fetches are single-flight and run outside the lock: while one
    runs, other requests keep using the cached keys; only when no usable cache exists (or a
    forced refetch is wanted) do they wait for it, at most FETCH_WAIT_S. Thread-safe.
    """

    def __init__(self, fetch: Callable[[], Any]):
        self._fetch = fetch
        self._lock = threading.Lock()
        self._keys: Keys = {}
        self._fetched_at: datetime | None = None
        self._last_failure: datetime | None = None
        self._last_forced: datetime | None = None
        self._inflight: threading.Event | None = None

    def _age(self, now: datetime) -> timedelta | None:
        if not self._keys or self._fetched_at is None:
            return None
        return abs(now - self._fetched_at)  # a clock that went backwards counts as age too

    def _usable(self, now: datetime) -> bool:
        age = self._age(now)
        return age is not None and age < STALE_GRACE

    @staticmethod
    def _elapsed(since: datetime | None, now: datetime, gap: timedelta) -> bool:
        return since is None or abs(now - since) >= gap

    def _run_fetch(self, now: datetime, done: threading.Event) -> None:
        """The single flight: fetch without the lock, then swap the result in under it."""
        keys: Keys = {}
        try:
            keys = parse_certs(self._fetch())
        except Exception:  # noqa: BLE001 - outage or bad document: keep the cache
            keys = {}
        finally:  # even on a BaseException (cancellation): never leave the flight stuck
            with self._lock:
                if keys:
                    self._keys = keys
                    self._fetched_at = now
                    self._last_failure = None
                else:
                    self._last_failure = now
                self._inflight = None
            done.set()

    def get(self, now: datetime, force: bool = False) -> Keys:
        with self._lock:
            mine = False
            waiting_on = self._inflight
            if waiting_on is None:
                if force:
                    mine = self._elapsed(self._last_forced, now, FORCED_REFETCH_MIN)
                    if mine:
                        self._last_forced = now
                else:
                    age = self._age(now)
                    mine = (age is None or age >= REFRESH_AFTER) and self._elapsed(
                        self._last_failure, now, RETRY_AFTER_FAILURE
                    )
                if mine:
                    waiting_on = self._inflight = threading.Event()
            usable = self._usable(now)
        if mine:
            self._run_fetch(now, waiting_on)
        elif waiting_on is not None and (force or not usable):
            waiting_on.wait(FETCH_WAIT_S)
        with self._lock:
            if not self._usable(now):
                raise AccessDenied  # fail closed: no keys, or only keys too old to trust
            return dict(self._keys)


def default_cert_source(team_domain: str) -> CertSource:
    return CachedCertSource(http_fetcher(team_domain))


def _num(value: Any) -> float | None:
    """A whole-number, finite NumericDate; None for anything else (bool, str, NaN, 1.5...)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float) and not (math.isfinite(value) and value.is_integer()):
        return None
    try:
        out = float(value)
    except OverflowError:  # an int too big for a float
        return None
    return out if math.isfinite(out) else None


def _check_times(claims: dict, now: datetime) -> None:
    t = now.timestamp()
    exp, iat = _num(claims.get("exp")), _num(claims.get("iat"))
    if exp is None or iat is None:
        raise AccessDenied
    if t >= exp + LEEWAY_S:
        raise AccessDenied  # expired
    if iat > t + LEEWAY_S:
        raise AccessDenied  # issued in the future
    if exp - iat > MAX_TOKEN_LIFETIME.total_seconds():
        raise AccessDenied  # longer-lived than any Access session
    if "nbf" in claims:
        nbf = _num(claims["nbf"])
        if nbf is None or nbf > t + LEEWAY_S:
            raise AccessDenied  # not yet valid


def verify_access_jwt(
    token: str | None, access: AccessConfig, certs: CertSource, now: datetime
) -> str:
    """The verified, lowercased `email` claim; AccessDenied (no detail) otherwise."""
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LEN:
        raise AccessDenied
    try:
        header = jwt.get_unverified_header(token)
    except Exception:  # noqa: BLE001
        raise AccessDenied from None
    kid = header.get("kid")
    if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
        raise AccessDenied
    key = certs.get(now).get(kid)
    if key is None:
        key = certs.get(now, force=True).get(kid)  # key rotation: one refetch, rate-limited
    if key is None:
        raise AccessDenied
    issuer = f"https://{access.team_domain}"
    try:
        claims = jwt.decode(
            token,
            key=key,
            algorithms=ALGORITHMS,
            audience=access.audience,
            issuer=issuer,
            options={
                "require": REQUIRED_CLAIMS,
                "verify_signature": True,
                "verify_aud": True,
                "verify_iss": True,
                # Times are checked below against the injected `now`, not PyJWT's clock.
                "verify_exp": False,
                "verify_nbf": False,
                "verify_iat": False,
            },
        )
    except Exception:  # noqa: BLE001 - any decode failure is a denial without detail
        raise AccessDenied from None
    if claims.get("iss") != issuer:  # belt and braces over PyJWT's own check
        raise AccessDenied
    aud = claims.get("aud")
    if not (aud == access.audience or (isinstance(aud, list) and access.audience in aud)):
        raise AccessDenied
    _check_times(claims, now)
    email = claims.get("email")
    if not isinstance(email, str) or not email.isascii() or email != email.strip():
        raise AccessDenied  # non-ASCII could case-fold onto a configured address
    email = email.lower()
    if not email or "@" not in email or not email.isascii():
        raise AccessDenied
    return email
