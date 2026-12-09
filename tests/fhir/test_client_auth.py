import base64
import hashlib
import json
from datetime import UTC, datetime

import jwt
import pytest

from nicu.fhir.client_auth import (
    SIGNING_KEY_ACCOUNT,
    SigningKeyStore,
    client_assertion,
    generate_signing_key,
    jwks_document,
    public_jwk,
)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
TOKEN_URL = "https://fhir.example.test/token"
PRIVATE_MEMBERS = {"d", "p", "q", "dp", "dq", "qi"}


@pytest.fixture(scope="module")
def key():
    return generate_signing_key()


def _verify(pem_jwk, token, **kw):
    pub = jwt.PyJWK(pem_jwk).key
    return jwt.decode(
        token,
        pub,
        algorithms=["RS384"],
        audience=TOKEN_URL,
        options={"verify_exp": False, "verify_iat": False, "verify_nbf": False},
        **kw,
    )


def test_generate_signing_key_shape(key):
    pem, jwk = key
    assert pem.startswith("-----BEGIN PRIVATE KEY-----")
    assert jwk["kty"] == "RSA" and jwk["alg"] == "RS384" and jwk["use"] == "sig"
    assert jwk["kid"]
    assert not PRIVATE_MEMBERS & set(jwk)
    assert public_jwk(pem) == jwk


def test_kid_is_rfc7638_thumbprint(key):
    _, jwk = key
    members = {"e": jwk["e"], "kty": jwk["kty"], "n": jwk["n"]}
    digest = hashlib.sha256(
        json.dumps(members, sort_keys=True, separators=(",", ":")).encode()
    ).digest()
    assert jwk["kid"] == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def test_jwks_document_public_members_only(key):
    pem, jwk = key
    doc = jwks_document(pem)
    assert list(doc) == ["keys"] and doc["keys"] == [jwk]
    assert set(doc["keys"][0]) == {"kty", "n", "e", "kid", "alg", "use"}
    assert pem not in json.dumps(doc)


def test_assertion_header_and_claims(key):
    pem, jwk = key
    token = client_assertion(pem, "client-1", TOKEN_URL, NOW, jti="J1")
    header = jwt.get_unverified_header(token)
    assert header["alg"] == "RS384" and header["typ"] == "JWT"
    assert header["kid"] == jwk["kid"]
    claims = _verify(jwk, token)
    iat = int(NOW.timestamp())
    assert claims == {
        "iss": "client-1",
        "sub": "client-1",
        "aud": TOKEN_URL,
        "jti": "J1",
        "iat": iat,
        "nbf": iat,
        "exp": iat + 240,
    }


def test_assertion_exp_within_five_minutes(key):
    pem, jwk = key
    claims = _verify(jwk, client_assertion(pem, "c", TOKEN_URL, NOW))
    assert 0 < claims["exp"] - claims["iat"] <= 300


def test_jti_unique_per_call(key):
    pem, jwk = key
    jtis = {
        _verify(jwk, client_assertion(pem, "c", TOKEN_URL, NOW))["jti"] for _ in range(5)
    }
    assert len(jtis) == 5


def test_signature_rejected_with_other_key(key):
    pem, _ = key
    _, other = generate_signing_key()
    with pytest.raises(jwt.InvalidSignatureError):
        _verify(other, client_assertion(pem, "c", TOKEN_URL, NOW))


def test_signing_key_store_roundtrip_and_repr(memory_keyring, key):
    pem, _ = key
    store = SigningKeyStore("svc-keys")
    assert store.load() is None
    store.save(pem)
    assert store.load() == pem
    assert memory_keyring.get_password("svc-keys", SIGNING_KEY_ACCOUNT) == pem
    assert pem not in repr(store) and "PRIVATE" not in repr(store)
    store.delete()
    assert store.load() is None
    store.delete()  # idempotent


def test_account_name_is_reserved_prefix():
    assert SIGNING_KEY_ACCOUNT.startswith("__")
