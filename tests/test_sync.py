from datetime import UTC, date, datetime

import httpx

import nicu.sync as sync_mod
from nicu.config import Config, FhirConfig, PatientConfig
from nicu.fhir.oauth import AuthExpired, SmartEndpoints
from nicu.fhir.pull import PullResult
from nicu.secrets import TokenSet, TokenStore
from nicu.store.db import connect
from nicu.store.raw import latest_resources

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
EP = SmartEndpoints(authorize="https://x.test/a", token="https://x.test/t")


def _cfg(tmp_path):
    return Config(
        fhir=FhirConfig("https://fhir.example.test/R4/", "c", "http://127.0.0.1:1/cb", "s"),
        patients=(
            PatientConfig("twin_a", "Twin A", date(2026, 1, 1), 30, 0),
            PatientConfig("twin_b", "Twin B", date(2026, 1, 1), 30, 0),
        ),
        data_dir=tmp_path,
        keychain_service="svc-sync",
    )


def _tokens(store, keys=("twin_a", "twin_b")):
    for k in keys:
        store.save(k, TokenSet("A", "R", NOW.replace(year=2030), f"id-{k}", "s", {}))


def _resources(fid, n=3):
    return [{"resourceType": "Condition", "id": f"{fid}-{i}"} for i in range(n)]


def _setup(tmp_path, monkeypatch, memory_keyring, pull, keys=("twin_a", "twin_b")):
    cfg = _cfg(tmp_path)
    store = TokenStore(cfg.keychain_service)
    _tokens(store, keys)
    monkeypatch.setattr(sync_mod, "discover", lambda http, base: EP)
    monkeypatch.setattr(sync_mod, "pull_patient", pull)
    return cfg, store, connect(tmp_path)


def _rows(conn, run_id):
    return {
        r["patient_key"]: r
        for r in conn.execute("SELECT * FROM sync_patient_results WHERE run_id=?", (run_id,))
    }


def test_sync_records_counts_per_patient(tmp_path, monkeypatch, memory_keyring):
    pull = lambda client, fid: PullResult(_resources(fid), ["procedures"])
    cfg, store, conn = _setup(tmp_path, monkeypatch, memory_keyring, pull)
    http = httpx.Client()
    r1 = sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW)
    rows = _rows(conn, r1)
    assert rows["twin_a"]["new_count"] == 3 and rows["twin_a"]["status"] == "ok"
    assert rows["twin_a"]["unavailable_json"] == '["procedures"]'
    r2 = sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW)
    rows = _rows(conn, r2)
    assert rows["twin_a"]["unchanged_count"] == 3 and rows["twin_a"]["new_count"] == 0
    assert conn.execute("SELECT status FROM sync_runs WHERE id=?", (r2,)).fetchone()[0] == "ok"


def test_one_patient_failing_does_not_block_other(tmp_path, monkeypatch, memory_keyring):
    def pull(client, fid):
        if fid == "id-twin_a":
            raise RuntimeError("boom id-twin_a")
        return PullResult(_resources(fid), [])

    cfg, store, conn = _setup(tmp_path, monkeypatch, memory_keyring, pull)
    rid = sync_mod.run_sync(cfg, conn, store, httpx.Client(), "manual", lambda: NOW)
    assert conn.execute("SELECT status FROM sync_runs WHERE id=?", (rid,)).fetchone()[0] == "partial"
    rows = _rows(conn, rid)
    assert rows["twin_a"]["status"] == "error"
    assert rows["twin_a"]["error"] == "RuntimeError"
    assert len(latest_resources(conn, "twin_b", "Condition")) == 3


def test_auth_expired_marks_auth_expired(tmp_path, monkeypatch, memory_keyring):
    def pull(client, fid):
        raise AuthExpired("x")

    cfg, store, conn = _setup(tmp_path, monkeypatch, memory_keyring, pull)
    rid = sync_mod.run_sync(cfg, conn, store, httpx.Client(), "manual", lambda: NOW)
    rows = _rows(conn, rid)
    assert rows["twin_a"]["status"] == "auth_expired"
    assert rows["twin_a"]["error"] is None


def test_missing_tokens_is_auth_expired(tmp_path, monkeypatch, memory_keyring):
    pull = lambda client, fid: PullResult(_resources(fid), [])
    cfg, store, conn = _setup(tmp_path, monkeypatch, memory_keyring, pull, keys=("twin_b",))
    rid = sync_mod.run_sync(cfg, conn, store, httpx.Client(), "manual", lambda: NOW)
    rows = _rows(conn, rid)
    assert rows["twin_a"]["status"] == "auth_expired"
    assert rows["twin_b"]["status"] == "ok"


def test_network_error_keeps_prior_data(tmp_path, monkeypatch, memory_keyring):
    state = {"fail": False}

    def pull(client, fid):
        if state["fail"]:
            raise httpx.ConnectError("https://secret-url/Patient/id")
        return PullResult(_resources(fid), [])

    cfg, store, conn = _setup(tmp_path, monkeypatch, memory_keyring, pull)
    http = httpx.Client()
    sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW)
    state["fail"] = True
    rid = sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW)
    rows = _rows(conn, rid)
    assert rows["twin_a"]["error"] == "ConnectError"
    assert len(latest_resources(conn, "twin_a", "Condition")) == 3


def test_discover_failure_errors_every_patient(tmp_path, monkeypatch, memory_keyring):
    cfg, store, conn = _setup(tmp_path, monkeypatch, memory_keyring, lambda c, f: None)

    def bad(http, base):
        raise httpx.ConnectError("nope")

    monkeypatch.setattr(sync_mod, "discover", bad)
    rid = sync_mod.run_sync(cfg, conn, store, httpx.Client(), "manual", lambda: NOW)
    rows = _rows(conn, rid)
    assert {r["error"] for r in rows.values()} == {"ConnectError"}
    assert conn.execute("SELECT status FROM sync_runs WHERE id=?", (rid,)).fetchone()[0] == "failed"
