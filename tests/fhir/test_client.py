from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from nicu.config import FhirConfig
from nicu.fhir.client import FhirClient, QueryUnavailable
from nicu.fhir.oauth import AuthExpired, SmartEndpoints, TokenManager
from nicu.secrets import TokenSet, TokenStore

BASE = "https://fhir.example.test/R4/"
CFG = FhirConfig(
    base_url=BASE,
    client_id="client-1",
    redirect_uri="http://127.0.0.1:8765/callback",
    scopes="openid",
)
EP = SmartEndpoints(
    authorize="https://fhir.example.test/authorize",
    token="https://fhir.example.test/token",
)
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _setup(memory_keyring, expires_in=3600):
    store = TokenStore("svc-test")
    store.save(
        "k",
        TokenSet(
            access_token="OLD",
            refresh_token="R",
            expires_at=NOW + timedelta(seconds=expires_in),
            patient_fhir_id="P1",
            scope="openid",
            extra_expiry={},
        ),
    )
    http = httpx.Client()
    mgr = TokenManager(store, "k", EP, CFG, http, lambda: NOW)
    return FhirClient(http, BASE, mgr)


def _bundle(ids, next_url=None, mode=None):
    entry = []
    for i in ids:
        e = {"resource": {"resourceType": "Observation", "id": i}}
        if mode:
            e["search"] = {"mode": mode}
        entry.append(e)
    b = {"resourceType": "Bundle", "entry": entry, "link": []}
    if next_url:
        b["link"].append({"relation": "next", "url": next_url})
    return b


@respx.mock
def test_search_follows_next_links(memory_keyring):
    client = _setup(memory_keyring)
    p2, p3 = BASE + "Observation?page=2", BASE + "Observation?page=3"
    respx.get(BASE + "Observation", params={"patient": "P1"}).respond(
        200, json=_bundle(["1", "2"], p2)
    )
    respx.get(p2).respond(200, json=_bundle(["3"], p3))
    respx.get(p3).respond(200, json=_bundle(["4"]))
    got = [r["id"] for r in client.search("Observation", {"patient": "P1"})]
    assert got == ["1", "2", "3", "4"]


@respx.mock
def test_search_stops_on_repeated_next(memory_keyring):
    client = _setup(memory_keyring)
    p2 = BASE + "Observation?page=2"
    respx.get(BASE + "Observation", params={"patient": "P1"}).respond(
        200, json=_bundle(["1"], p2)
    )
    route = respx.get(p2).respond(200, json=_bundle(["2"], p2))
    got = [r["id"] for r in client.search("Observation", {"patient": "P1"})]
    assert got == ["1", "2"]
    assert route.call_count == 1


@respx.mock
def test_outcome_entries_are_skipped(memory_keyring):
    client = _setup(memory_keyring)
    b = _bundle(["1"], mode="match")
    b["entry"].append(
        {
            "resource": {"resourceType": "OperationOutcome", "id": "oo"},
            "search": {"mode": "outcome"},
        }
    )
    b["entry"].append({"resource": {"resourceType": "Observation", "id": "2"}})
    respx.get(BASE + "Observation").respond(200, json=b)
    got = [r["id"] for r in client.search("Observation", {})]
    assert got == ["1", "2"]


@respx.mock
def test_401_triggers_single_refresh_and_retry(memory_keyring):
    client = _setup(memory_keyring)
    token_route = respx.post(EP.token).respond(
        200, json={"access_token": "NEW", "expires_in": 3600}
    )
    route = respx.get(BASE + "Patient/P1").mock(
        side_effect=[
            httpx.Response(401),
            httpx.Response(200, json={"resourceType": "Patient", "id": "P1"}),
        ]
    )
    assert client.read("Patient/P1")["id"] == "P1"
    assert token_route.call_count == 1
    assert route.calls[0].request.headers["authorization"] == "Bearer OLD"
    assert route.calls[1].request.headers["authorization"] == "Bearer NEW"
    assert route.calls[1].request.headers["accept"] == "application/fhir+json"


@respx.mock
def test_second_401_raises_auth_expired(memory_keyring):
    client = _setup(memory_keyring)
    respx.post(EP.token).respond(200, json={"access_token": "NEW", "expires_in": 3600})
    respx.get(BASE + "Patient/P1").respond(401)
    with pytest.raises(AuthExpired):
        client.read("Patient/P1")


@respx.mock
def test_unsupported_query_is_recorded_not_fatal(memory_keyring):
    client = _setup(memory_keyring)
    respx.get(BASE + "Procedure").respond(
        403,
        json={"resourceType": "OperationOutcome", "issue": [{"diagnostics": "secret"}]},
    )
    with pytest.raises(QueryUnavailable) as ei:
        list(client.search("Procedure", {"patient": "P1"}))
    assert ei.value.resource_type == "Procedure"
    assert ei.value.status == 403
    assert "secret" not in str(ei.value)


@respx.mock
def test_access_token_refreshed_when_near_expiry(memory_keyring):
    client = _setup(memory_keyring, expires_in=30)
    token_route = respx.post(EP.token).respond(
        200, json={"access_token": "NEW", "expires_in": 3600}
    )
    route = respx.get(BASE + "Patient/P1").respond(
        200, json={"resourceType": "Patient", "id": "P1"}
    )
    client.read("Patient/P1")
    assert token_route.call_count == 1
    assert route.calls[0].request.headers["authorization"] == "Bearer NEW"
