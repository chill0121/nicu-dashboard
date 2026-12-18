"""Token storage in the macOS Keychain (via keyring). Tokens never leave it."""

import json
import os
from dataclasses import dataclass, field
from datetime import datetime

import keyring


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    refresh_token: str | None
    expires_at: datetime
    patient_fhir_id: str
    scope: str
    extra_expiry: dict[str, int] = field(default_factory=dict)

    def __repr__(self) -> str:
        return (
            f"TokenSet(access_token='***', "
            f"refresh_token={'***' if self.refresh_token else None}, "
            f"expires_at={self.expires_at.isoformat()}, "
            f"patient_fhir_id='***', scope={self.scope!r})"
        )


class TokenStore:
    def __init__(self, service: str):
        self._service = service

    def save(self, patient_key: str, tokens: TokenSet) -> None:
        payload = {
            "access_token": tokens.access_token,
            "refresh_token": tokens.refresh_token,
            "expires_at": tokens.expires_at.isoformat(),
            "patient_fhir_id": tokens.patient_fhir_id,
            "scope": tokens.scope,
            "extra_expiry": tokens.extra_expiry,
        }
        keyring.set_password(self._service, patient_key, json.dumps(payload))

    def load(self, patient_key: str) -> TokenSet | None:
        raw = keyring.get_password(self._service, patient_key)
        if raw is None:
            return None
        d = json.loads(raw)
        return TokenSet(
            access_token=d["access_token"],
            refresh_token=d["refresh_token"],
            expires_at=datetime.fromisoformat(d["expires_at"]),
            patient_fhir_id=d["patient_fhir_id"],
            scope=d["scope"],
            extra_expiry=dict(d.get("extra_expiry", {})),
        )

    def delete(self, patient_key: str) -> None:
        try:
            keyring.delete_password(self._service, patient_key)
        except keyring.errors.PasswordDeleteError:
            pass


GOOGLE_KEYRING_SERVICE = "nicu-dashboard-google-routes"
GOOGLE_KEYRING_USERNAME = "api-key"
GOOGLE_ENV_VAR = "GOOGLE_ROUTES_API_KEY"


class GoogleKey:
    """Holds the Routes key; repr/str never show it. Only reveal() returns it."""

    __slots__ = ("_value",)

    def __init__(self, value: str):
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "GoogleKey(***)"

    __str__ = __repr__


def resolve_google_key() -> GoogleKey | None:
    """GOOGLE_ROUTES_API_KEY (when set and non-empty) overrides the Keychain entry."""
    env = os.environ.get(GOOGLE_ENV_VAR)
    if env:
        return GoogleKey(env)
    stored = keyring.get_password(GOOGLE_KEYRING_SERVICE, GOOGLE_KEYRING_USERNAME)
    return GoogleKey(stored) if stored else None


def store_google_key(value: str) -> None:
    keyring.set_password(GOOGLE_KEYRING_SERVICE, GOOGLE_KEYRING_USERNAME, value)
