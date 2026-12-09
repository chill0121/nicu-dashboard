"""Confidential-client authentication: private_key_jwt (RS384).

The private key lives only in the macOS Keychain. It is never printed, logged,
written to a file or placed in an exception or repr. Only the public JWK is
ever written out (as the JWKS the app registers with Epic).
"""

import base64
import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import keyring
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

SIGNING_KEY_ACCOUNT = "__client_signing_key__"
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
ALG = "RS384"
ASSERTION_LIFETIME = timedelta(minutes=4)  # Epic allows at most 5


def _b64u(n: int) -> str:
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _load_private(pem: str) -> rsa.RSAPrivateKey:
    key = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise TypeError("signing key must be RSA")
    return key


def public_jwk(pem: str) -> dict:
    nums = _load_private(pem).public_key().public_numbers()
    n, e = _b64u(nums.n), _b64u(nums.e)
    thumb_input = json.dumps(
        {"e": e, "kty": "RSA", "n": n}, sort_keys=True, separators=(",", ":")
    )  # RFC 7638 required members, lexicographic order
    kid = (
        base64.urlsafe_b64encode(hashlib.sha256(thumb_input.encode()).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    return {"kty": "RSA", "n": n, "e": e, "kid": kid, "alg": ALG, "use": "sig"}


def generate_signing_key() -> tuple[str, dict]:
    """Return (private PEM, public JWK)."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    return pem, public_jwk(pem)


def jwks_document(pem: str) -> dict:
    return {"keys": [public_jwk(pem)]}


def client_assertion(
    pem: str,
    client_id: str,
    token_url: str,
    now: datetime,
    jti: str | None = None,
) -> str:
    iat = int(now.astimezone(UTC).timestamp())
    claims = {
        "iss": client_id,
        "sub": client_id,
        "aud": token_url,
        "jti": jti or str(uuid.uuid4()),
        "iat": iat,
        "nbf": iat,
        "exp": iat + int(ASSERTION_LIFETIME.total_seconds()),
    }
    headers = {"kid": public_jwk(pem)["kid"], "typ": "JWT"}
    return jwt.encode(claims, pem, algorithm=ALG, headers=headers)


class SigningKeyStore:
    def __init__(self, service: str):
        self._service = service

    def __repr__(self) -> str:
        return f"SigningKeyStore(service={self._service!r})"

    def save(self, pem: str) -> None:
        keyring.set_password(self._service, SIGNING_KEY_ACCOUNT, pem)

    def load(self) -> str | None:
        return keyring.get_password(self._service, SIGNING_KEY_ACCOUNT)

    def delete(self) -> None:
        try:
            keyring.delete_password(self._service, SIGNING_KEY_ACCOUNT)
        except keyring.errors.PasswordDeleteError:
            pass
