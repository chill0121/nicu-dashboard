"""Shared Claude API client helpers: key handling, client factory, SDK log silencing.

Privacy: nothing here prints, logs or raises the API key or request/response text.
"""

import logging
import os
import re
from collections.abc import Iterable
from contextlib import contextmanager

import anthropic
import keyring

_SDK_LOGGERS = ("anthropic", "httpx2", "httpx", "httpcore")


def quiet_sdk_logs() -> None:
    """The SDK can log request bodies (ANTHROPIC_LOG=debug); keep its loggers at WARNING."""
    for name in _SDK_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def sdk_debug_logging_requested() -> bool:
    return os.environ.get("ANTHROPIC_LOG", "").strip().lower() == "debug"


quiet_sdk_logs()  # after `import anthropic`, which configures logging on import

KEYRING_SERVICE = "nicu-dashboard-anthropic"
KEYRING_USERNAME = "api-key"


# --- API key -------------------------------------------------------------------
class ApiKey:
    """Holds the key; repr/str never show it. Only reveal() returns it."""

    __slots__ = ("_value",)

    def __init__(self, value: str):
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "ApiKey(***)"

    __str__ = __repr__


def resolve_api_key() -> ApiKey | None:
    """ANTHROPIC_API_KEY (when set and non-empty) overrides the Keychain entry."""
    env = os.environ.get("ANTHROPIC_API_KEY")
    if env:
        return ApiKey(env)
    stored = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
    return ApiKey(stored) if stored else None


API_BASE_URL = "https://api.anthropic.com"
# Env vars the SDK would otherwise honour to redirect requests or add credentials/headers.
_IGNORED_SDK_ENV = (
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_CUSTOM_HEADERS",
    "ANTHROPIC_PROFILE",
)


@contextmanager
def _without_env(names: Iterable[str]):
    saved = {n: os.environ.pop(n) for n in names if n in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def make_anthropic_client(key: ApiKey, http_client=None):
    """Official host, API key only, no env-supplied headers/tokens, no OpenTelemetry."""
    quiet_sdk_logs()
    with _without_env(_IGNORED_SDK_ENV):
        return anthropic.Anthropic(
            api_key=key.reveal(),
            auth_token=None,
            base_url=API_BASE_URL,
            default_headers={},
            open_telemetry=False,
            http_client=http_client,
        )


_ERROR_NAME = re.compile(r"[A-Za-z]{1,40}")


def error_kind(exc: BaseException) -> tuple[str, int | None]:
    name = type(exc).__name__
    code = getattr(exc, "status_code", None)
    return (
        name if _ERROR_NAME.fullmatch(name) else "(redacted)",
        code if type(code) is int and 100 <= code <= 599 else None,
    )
