"""FHIR R4 client. Errors carry resource types and status codes only."""

import random
import time
from collections.abc import Callable, Iterator

import httpx

from nicu.fhir.oauth import AuthExpired, TokenManager

MAX_PAGES = 200
ACCEPT = "application/fhir+json"
MAX_ATTEMPTS = 3
RETRY_STATUSES = (502, 503, 504)
RETRY_ERRORS = (
    httpx.ConnectTimeout,
    httpx.ConnectError,
    httpx.ReadTimeout,
    httpx.RemoteProtocolError,
)


class QueryUnavailable(Exception):
    def __init__(self, resource_type: str, status: int):
        super().__init__(f"{resource_type} query unavailable (HTTP {status})")
        self.resource_type = resource_type
        self.status = status


class FhirClient:
    def __init__(
        self,
        http: httpx.Client,
        base_url: str,
        tokens: TokenManager,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = lambda: random.uniform(0, 0.25),
    ):
        self._http = http
        self._base = base_url
        self._tokens = tokens
        self._sleep = sleep
        self._jitter = jitter

    def _get(self, url: str, params: dict[str, str] | None, resource_type: str) -> dict:
        if not url.startswith(self._base):
            # never send the bearer token outside the FHIR server
            raise ValueError("URL is outside the configured FHIR base")
        resp = self._send(url, params, self._tokens.access_token())
        if resp.status_code == 401:
            resp = self._send(url, params, self._tokens.force_refresh())
            if resp.status_code == 401:
                raise AuthExpired("access rejected after token refresh (HTTP 401)")
        if 400 <= resp.status_code < 500:
            raise QueryUnavailable(resource_type, resp.status_code)
        resp.raise_for_status()
        return resp.json()

    def _send(self, url: str, params, token: str) -> httpx.Response:
        """GET with up to MAX_ATTEMPTS tries on transient failures (1 s, then 2 s)."""
        headers = {"Accept": ACCEPT, "Authorization": f"Bearer {token}"}
        for attempt in range(MAX_ATTEMPTS):
            last = attempt == MAX_ATTEMPTS - 1
            try:
                resp = self._http.get(url, params=params, headers=headers)
            except RETRY_ERRORS:
                if last:
                    raise
            else:
                if resp.status_code not in RETRY_STATUSES or last:
                    return resp
            self._sleep(1 * 2**attempt + self._jitter())
        raise AssertionError("unreachable")

    def search(self, resource_type: str, params: dict[str, str]) -> Iterator[dict]:
        url: str = f"{self._base}{resource_type}"
        query: dict[str, str] | None = params
        seen = {url}
        for _ in range(MAX_PAGES):
            bundle = self._get(url, query, resource_type)
            for entry in bundle.get("entry", []):
                mode = entry.get("search", {}).get("mode")
                if mode in (None, "match") and "resource" in entry:
                    yield entry["resource"]
            next_url = next(
                (
                    link.get("url")
                    for link in bundle.get("link", [])
                    if link.get("relation") == "next"
                ),
                None,
            )
            if not next_url or next_url in seen:
                return
            seen.add(next_url)
            url, query = next_url, None

    def read(self, path: str) -> dict:
        url = (
            path if path.startswith(("http://", "https://")) else f"{self._base}{path}"
        )
        return self._get(url, None, path.removeprefix(self._base).split("/")[0])
