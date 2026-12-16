"""Sync orchestration. Stored errors are exception class names only."""

import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import datetime

import httpx

from nicu.config import Config
from nicu.fhir.client import FhirClient
from nicu.fhir.client_auth import SigningKeyStore
from nicu.fhir.oauth import AuthExpired, TokenManager, discover
from nicu.fhir.pull import pull_patient
from nicu.secrets import TokenStore
from nicu.store.raw import binary_id, content_hash, upsert_raw
from nicu.store.runs import PatientResult, finish_run, record_patient_result, start_run


def binary_is_current(conn: sqlite3.Connection, patient_key: str, docref: dict, url: str) -> bool:
    """True when the URL's Binary was fetched for the current DocumentReference version.

    The stored current DocumentReference must equal `docref`, and the Binary's newest
    last_seen must not predate that version becoming current (first seen, and after any
    other version was last seen). Reads only; never writes.
    """
    bid = binary_id(url)
    if bid is None or "id" not in docref:
        return False
    binary = conn.execute(
        "SELECT max(last_seen) AS seen FROM raw_resources "
        "WHERE patient_key=? AND resource_type='Binary' AND resource_id=?",
        (patient_key, bid),
    ).fetchone()
    if binary["seen"] is None:
        return False
    versions = conn.execute(
        "SELECT version_hash, first_seen, last_seen FROM raw_resources "
        "WHERE patient_key=? AND resource_type='DocumentReference' AND resource_id=? "
        "ORDER BY last_seen DESC, seq DESC",
        (patient_key, docref["id"]),
    ).fetchall()
    if not versions or versions[0]["version_hash"] != content_hash(docref):
        return False
    current, others = versions[0], versions[1:]
    if binary["seen"] < current["first_seen"]:
        return False
    return all(binary["seen"] > o["last_seen"] for o in others)


def run_sync(
    cfg: Config,
    conn: sqlite3.Connection,
    store: TokenStore,
    http: httpx.Client,
    trigger: str,
    now: Callable[[], datetime],
    full_binaries: bool = False,
) -> int:
    run_id = start_run(conn, trigger, now())
    try:
        endpoints = discover(http, cfg.fhir.base_url)
        discover_error = None
    except Exception as exc:  # noqa: BLE001 - class name only
        endpoints, discover_error = None, type(exc).__name__

    for patient in cfg.patients:
        if discover_error is not None:
            result = PatientResult(status="error", error=discover_error)
        else:
            result = _sync_patient(cfg, conn, store, http, endpoints, patient.key, now, full_binaries)
        record_patient_result(conn, run_id, patient.key, result)
    finish_run(conn, run_id, now())
    return run_id


def _sync_patient(cfg, conn, store, http, endpoints, key, now, full_binaries=False) -> PatientResult:
    try:
        tokens = store.load(key)
        if tokens is None:
            return PatientResult(status="auth_expired")
        manager = TokenManager(
            store,
            key,
            endpoints,
            cfg.fhir,
            http,
            now,
            signing_keys=SigningKeyStore(cfg.keychain_service),
        )
        client = FhirClient(http, cfg.fhir.base_url, manager)

        def skip_binary(docref: dict, url: str) -> bool:
            return not full_binaries and binary_is_current(conn, key, docref, url)

        pulled = pull_patient(client, tokens.patient_fhir_id, skip_binary=skip_binary)
        counts: Counter[str] = Counter()
        seen_at = now()
        for resource in pulled.resources:
            counts[upsert_raw(conn, key, resource, seen_at)] += 1
        return PatientResult(
            status="ok",
            new=counts["new"],
            changed=counts["changed"],
            unchanged=counts["unchanged"],
            unavailable=tuple(pulled.unavailable),
        )
    except AuthExpired:
        return PatientResult(status="auth_expired")
    except Exception as exc:  # noqa: BLE001 - class name only
        return PatientResult(status="error", error=type(exc).__name__)
