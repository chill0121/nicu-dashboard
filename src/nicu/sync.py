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
from nicu.store.raw import upsert_raw
from nicu.store.runs import PatientResult, finish_run, record_patient_result, start_run


def run_sync(
    cfg: Config,
    conn: sqlite3.Connection,
    store: TokenStore,
    http: httpx.Client,
    trigger: str,
    now: Callable[[], datetime],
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
            result = _sync_patient(cfg, conn, store, http, endpoints, patient.key, now)
        record_patient_result(conn, run_id, patient.key, result)
    finish_run(conn, run_id, now())
    return run_id


def _sync_patient(cfg, conn, store, http, endpoints, key, now) -> PatientResult:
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
        pulled = pull_patient(client, tokens.patient_fhir_id)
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
