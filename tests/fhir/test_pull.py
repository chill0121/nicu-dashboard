from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from nicu.config import FhirConfig
from nicu.fhir.client import FhirClient
from nicu.fhir.oauth import AuthExpired, SmartEndpoints, TokenManager
from nicu.fhir.pull import QUERIES, pull_patient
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


def _client(memory_keyring):
    store = TokenStore("svc-test")
    store.save(
        "k",
        TokenSet("OLD", "R", NOW + timedelta(hours=1), "P1", "openid", {}),
    )
    http = httpx.Client()
    return FhirClient(http, BASE, TokenManager(store, "k", EP, CFG, http, lambda: NOW))


def _bundle(resources):
    return {"resourceType": "Bundle", "entry": [{"resource": r} for r in resources]}


def _mock_all_empty():
    respx.get(url__regex=rf"{BASE}(?!Patient/|Binary/).*").respond(200, json=_bundle([]))


def test_queries_are_exact():
    assert [(q[0], q[1]) for q in QUERIES] == [
        ("encounters", "Encounter"),
        ("vitals", "Observation"),
        ("labs", "Observation"),
        ("reports", "DiagnosticReport"),
        ("notes", "DocumentReference"),
        ("medications", "MedicationRequest"),
        ("conditions", "Condition"),
        ("procedures", "Procedure"),
    ]


@respx.mock
def test_pull_reads_patient_queries_and_note_binaries(memory_keyring):
    client = _client(memory_keyring)
    respx.get(BASE + "Patient/P1").respond(
        200, json={"resourceType": "Patient", "id": "P1"}
    )
    docs = [
        {
            "resourceType": "DocumentReference",
            "id": "d1",
            "content": [{"attachment": {"url": "Binary/b1"}}],
        },
        {
            "resourceType": "DocumentReference",
            "id": "d2",
            "content": [{"attachment": {"url": BASE + "Binary/b2"}}],
        },
    ]
    respx.get(BASE + "DocumentReference").respond(200, json=_bundle(docs))
    respx.get(BASE + "Binary/b1").respond(
        200, json={"resourceType": "Binary", "id": "b1"}
    )
    respx.get(BASE + "Binary/b2").respond(
        200, json={"resourceType": "Binary", "id": "b2"}
    )
    respx.get(url__regex=rf"{BASE}(?!Patient/|Binary/|DocumentReference).*").respond(
        200, json=_bundle([])
    )
    result = pull_patient(client, "P1")
    got = {(r["resourceType"], r["id"]) for r in result.resources}
    assert got == {
        ("Patient", "P1"),
        ("DocumentReference", "d1"),
        ("DocumentReference", "d2"),
        ("Binary", "b1"),
        ("Binary", "b2"),
    }
    assert result.unavailable == []


@respx.mock
def test_unavailable_query_does_not_stop_others(memory_keyring):
    client = _client(memory_keyring)
    respx.get(BASE + "Patient/P1").respond(
        200, json={"resourceType": "Patient", "id": "P1"}
    )
    respx.get(BASE + "Procedure").respond(403)
    respx.get(BASE + "Condition").respond(
        200, json=_bundle([{"resourceType": "Condition", "id": "c1"}])
    )
    respx.get(url__regex=rf"{BASE}(?!Patient/|Procedure|Condition).*").respond(
        200, json=_bundle([])
    )
    result = pull_patient(client, "P1")
    assert result.unavailable == ["procedures"]
    assert {(r["resourceType"], r["id"]) for r in result.resources} == {
        ("Patient", "P1"),
        ("Condition", "c1"),
    }


@respx.mock
def test_unavailable_binary_recorded_once(memory_keyring):
    client = _client(memory_keyring)
    respx.get(BASE + "Patient/P1").respond(
        200, json={"resourceType": "Patient", "id": "P1"}
    )
    docs = [
        {
            "resourceType": "DocumentReference",
            "id": f"d{i}",
            "content": [{"attachment": {"url": f"Binary/b{i}"}}],
        }
        for i in (1, 2)
    ]
    respx.get(BASE + "DocumentReference").respond(200, json=_bundle(docs))
    respx.get(url__regex=rf"{BASE}Binary/.*").respond(403)
    respx.get(url__regex=rf"{BASE}(?!Patient/|Binary/|DocumentReference).*").respond(
        200, json=_bundle([])
    )
    result = pull_patient(client, "P1")
    assert result.unavailable == ["note-content"]


@respx.mock
def test_auth_expired_propagates(memory_keyring):
    client = _client(memory_keyring)
    respx.post(EP.token).respond(200, json={"access_token": "NEW", "expires_in": 3600})
    respx.get(BASE + "Patient/P1").respond(401)
    with pytest.raises(AuthExpired):
        pull_patient(client, "P1")


def _doc_setup(urls):
    respx.get(BASE + "Patient/P1").respond(
        200, json={"resourceType": "Patient", "id": "P1"}
    )
    docs = [
        {
            "resourceType": "DocumentReference",
            "id": f"d{i}",
            "content": [{"attachment": {"url": u}}],
        }
        for i, u in enumerate(urls)
    ]
    respx.get(BASE + "DocumentReference").respond(200, json=_bundle(docs))
    respx.get(url__regex=rf"{BASE}(?!Patient/|Binary/|DocumentReference).*").respond(
        200, json=_bundle([])
    )


@respx.mock
def test_off_base_attachment_is_unavailable_not_fatal(memory_keyring):
    client = _client(memory_keyring)
    _doc_setup(["https://other.example.test/Binary/x", "Binary/b1"])
    respx.get(BASE + "Binary/b1").respond(
        200, json={"resourceType": "Binary", "id": "b1"}
    )
    result = pull_patient(client, "P1")
    assert result.unavailable == ["note-content"]
    assert ("Binary", "b1") in {(r["resourceType"], r["id"]) for r in result.resources}


@respx.mock
def test_5xx_on_one_binary_keeps_other_resources(memory_keyring):
    client = _client(memory_keyring)
    _doc_setup(["Binary/bad", "Binary/b1"])
    respx.get(BASE + "Binary/bad").respond(500)
    respx.get(BASE + "Binary/b1").respond(
        200, json={"resourceType": "Binary", "id": "b1"}
    )
    result = pull_patient(client, "P1")
    assert result.unavailable == ["note-content"]
    types = {(r["resourceType"], r["id"]) for r in result.resources}
    assert ("Binary", "b1") in types and ("DocumentReference", "d0") in types


@respx.mock
def test_auth_expired_on_binary_propagates(memory_keyring):
    client = _client(memory_keyring)
    _doc_setup(["Binary/b1"])
    respx.post(EP.token).respond(200, json={"access_token": "NEW", "expires_in": 3600})
    respx.get(BASE + "Binary/b1").respond(401)
    with pytest.raises(AuthExpired):
        pull_patient(client, "P1")


@respx.mock
def test_pull_skips_binary_when_callback_says_current(memory_keyring):
    client = _client(memory_keyring)
    _doc_setup(["Binary/b1", "Binary/b2"])
    b1 = respx.get(BASE + "Binary/b1").respond(
        200, json={"resourceType": "Binary", "id": "b1"}
    )
    b2 = respx.get(BASE + "Binary/b2").respond(
        200, json={"resourceType": "Binary", "id": "b2"}
    )
    seen = []

    def skip(docref, url):
        seen.append((docref["id"], url))
        return url == "Binary/b1"

    result = pull_patient(client, "P1", skip_binary=skip)
    assert not b1.called and b2.called
    assert ("d0", "Binary/b1") in seen
    got = {(r["resourceType"], r["id"]) for r in result.resources}
    assert ("DocumentReference", "d0") in got and ("DocumentReference", "d1") in got
    assert ("Binary", "b1") not in got and ("Binary", "b2") in got


@respx.mock
def test_shared_binary_fetched_if_any_citing_docref_needs_it(memory_keyring):
    client = _client(memory_keyring)
    _doc_setup(["Binary/shared", "Binary/shared"])
    shared = respx.get(BASE + "Binary/shared").respond(
        200, json={"resourceType": "Binary", "id": "shared"}
    )
    asked = []

    def skip(docref, url):
        asked.append(docref["id"])
        return docref["id"] == "d0"

    pull_patient(client, "P1", skip_binary=skip)
    assert sorted(asked) == ["d0", "d1"] and shared.call_count == 1
