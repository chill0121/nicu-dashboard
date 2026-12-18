"""Synthetic Cloudflare Access setup for tests: a throwaway RSA key, signed tokens, fake certs.

The key is generated in-process for each test session; nothing here is a real key, team or
audience, and nothing touches the network.
"""

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from nicu.config import AccessConfig
from nicu.web import access as _access
from nicu.web.access import TOKEN_HEADER
from nicu.web.auth import HEADER

# The real factory, saved before the autouse conftest fixture swaps it for a fake.
REAL_DEFAULT_CERT_SOURCE = _access.default_cert_source

TEAM = "team.example.cloudflareaccess.com"
ISS = f"https://{TEAM}"
AUD = "aud-synthetic-0001"
ACCESS = AccessConfig(team_domain=TEAM, audience=AUD)
KID = "kid-synthetic-1"

PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC = PRIVATE.public_key()
OTHER_PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def public_jwk(key=PUBLIC, kid=KID) -> dict:
    d = jwt.algorithms.RSAAlgorithm.to_jwk(key, as_dict=True)
    d.update({"kid": kid, "alg": "RS256", "use": "sig"})
    return d


def claims_for(who: str, now: float | None = None, **overrides) -> dict:
    t = int(time.time() if now is None else now)
    c = {
        "aud": [AUD],
        "iss": ISS,
        "email": who,
        "iat": t,
        "nbf": t,
        "exp": t + 6 * 3600,
        "sub": "synthetic-subject",
        "type": "app",
    }
    for k, v in overrides.items():
        if v is DROP:
            c.pop(k, None)
        else:
            c[k] = v
    return c


DROP = object()  # pass as a claim override to remove that claim


def sign(who: str = "p@example.com", now: float | None = None, *, key=PRIVATE, kid=KID,
         **overrides) -> str:
    """RS256 token for `who`; claim overrides (or DROP) are signed as given, unvalidated."""
    headers = {"kid": kid} if kid is not None else {}
    payload = json.dumps(claims_for(who, now, **overrides)).encode()
    return jwt.api_jws.encode(payload, key, algorithm="RS256", headers=headers)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unsigned_none(email: str = "p@example.com", now: float | None = None) -> str:
    head = _b64(json.dumps({"alg": "none", "typ": "JWT", "kid": KID}).encode())
    body = _b64(json.dumps(claims_for(email, now)).encode())
    return f"{head}.{body}."


def hs256_with_public_key(email: str = "p@example.com", now: float | None = None) -> str:
    """The classic key-confusion forgery: HMAC-signed with the RSA public key as the secret."""
    from cryptography.hazmat.primitives import serialization

    secret = PUBLIC.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": KID}).encode())
    body = _b64(json.dumps(claims_for(email, now)).encode())
    sig = hmac.new(secret, f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{_b64(sig)}"


def tampered(email: str = "p@example.com", to: str = "f@example.com") -> str:
    """A valid token for `email` whose payload is swapped for `to` (signature kept)."""
    head, _body, sig = sign(email).split(".")
    body = _b64(json.dumps(claims_for(to)).encode())
    return f"{head}.{body}.{sig}"


def as_user(email: str, token: str | None = None) -> dict[str, str]:
    """The two headers Cloudflare Access adds for a signed-in user."""
    return {HEADER: email, TOKEN_HEADER: token if token is not None else sign(email)}


class FakeCerts:
    """CertSource stand-in: a fixed kid -> public key map; records each call."""

    def __init__(self, keys: dict | None = None):
        self.keys = {KID: PUBLIC} if keys is None else keys
        self.calls: list[tuple[datetime, bool]] = []

    def get(self, now: datetime, force: bool = False) -> dict:
        self.calls.append((now, force))
        return dict(self.keys)


TEST_CERTS = FakeCerts()
