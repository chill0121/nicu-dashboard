from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import respx

import nicu.sync as sync_mod
from nicu.config import Config, FhirConfig, PatientConfig
from nicu.fhir.oauth import AuthExpired, SmartEndpoints
from nicu.fhir.pull import PullResult
from nicu.secrets import TokenSet, TokenStore
from nicu.store.db import connect
from nicu.store.raw import binary_id, latest_resources, upsert_raw
from nicu.store.runs import start_run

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
    pull = lambda client, fid, **kw: PullResult(_resources(fid), ["procedures"])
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
    def pull(client, fid, **kw):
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
    def pull(client, fid, **kw):
        raise AuthExpired("x")

    cfg, store, conn = _setup(tmp_path, monkeypatch, memory_keyring, pull)
    rid = sync_mod.run_sync(cfg, conn, store, httpx.Client(), "manual", lambda: NOW)
    rows = _rows(conn, rid)
    assert rows["twin_a"]["status"] == "auth_expired"
    assert rows["twin_a"]["error"] is None


def test_missing_tokens_is_auth_expired(tmp_path, monkeypatch, memory_keyring):
    pull = lambda client, fid, **kw: PullResult(_resources(fid), [])
    cfg, store, conn = _setup(tmp_path, monkeypatch, memory_keyring, pull, keys=("twin_b",))
    rid = sync_mod.run_sync(cfg, conn, store, httpx.Client(), "manual", lambda: NOW)
    rows = _rows(conn, rid)
    assert rows["twin_a"]["status"] == "auth_expired"
    assert rows["twin_b"]["status"] == "ok"


def test_network_error_keeps_prior_data(tmp_path, monkeypatch, memory_keyring):
    state = {"fail": False}

    def pull(client, fid, **kw):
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
    cfg, store, conn = _setup(tmp_path, monkeypatch, memory_keyring, lambda c, f, **kw: None)

    def bad(http, base):
        raise httpx.ConnectError("nope")

    monkeypatch.setattr(sync_mod, "discover", bad)
    rid = sync_mod.run_sync(cfg, conn, store, httpx.Client(), "manual", lambda: NOW)
    rows = _rows(conn, rid)
    assert {r["error"] for r in rows.values()} == {"ConnectError"}
    assert conn.execute("SELECT status FROM sync_runs WHERE id=?", (rid,)).fetchone()[0] == "failed"


def test_run_sync_exits_with_already_running_status(tmp_path, monkeypatch, capsys):
    import nicu.cli as cli_mod
    from nicu.locking import file_lock

    data = tmp_path / "data"
    data.mkdir()
    cfg_file = tmp_path / "c.toml"
    cfg_file.write_text(
        f'data_dir = "{data}"\n[fhir]\nbase_url = "https://fhir.example.test/R4/"\n'
        'client_id = "c"\nredirect_uri = "http://127.0.0.1:8765/callback"\nscopes = "openid"\n'
        '[[patients]]\nkey = "twin_a"\nlabel = "Twin A"\nbirth_date = 2026-01-01\n'
        "ga_weeks = 30\nga_days = 0\n"
    )
    monkeypatch.setattr(
        cli_mod, "run_sync", lambda *a, **k: pytest.fail("sync must not start")
    )
    with file_lock(data / "sync.lock"):
        assert cli_mod.main(["sync", "--config", str(cfg_file)]) == 3
    out = capsys.readouterr().out
    assert len(out.strip().splitlines()) == 1
    assert str(data) not in out


BASE = "https://fhir.example.test/R4/"


def _docref(i="d1", note="a"):
    return {
        "resourceType": "DocumentReference",
        "id": i,
        "description": note,
        "content": [{"attachment": {"url": f"Binary/b-{i}"}}],
    }


def _binary(i, data="x"):
    return {"resourceType": "Binary", "id": f"b-{i}", "data": data}


def test_binary_is_current_false_when_binary_missing(tmp_path):
    conn = connect(tmp_path)
    doc = _docref()
    upsert_raw(conn, "twin_a", doc, NOW)
    assert not sync_mod.binary_is_current(conn, "twin_a", doc, "Binary/b-d1")


def test_binary_is_current_false_when_docref_changed(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", _docref(note="a"), NOW)
    upsert_raw(conn, "twin_a", _binary("d1"), NOW)
    changed = _docref(note="b")
    assert not sync_mod.binary_is_current(conn, "twin_a", changed, "Binary/b-d1")


def test_binary_is_current_false_when_docref_not_stored(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", _binary("d1"), NOW)
    assert not sync_mod.binary_is_current(conn, "twin_a", _docref(), "Binary/b-d1")


def _t(n):
    return NOW + timedelta(minutes=n)


def test_binary_is_current_tracks_current_docref_version(tmp_path):
    conn = connect(tmp_path)
    v1, v2 = _docref(note="a"), _docref(note="b")
    upsert_raw(conn, "twin_a", v1, _t(0))
    upsert_raw(conn, "twin_a", v2, _t(1))
    upsert_raw(conn, "twin_a", _binary("d1"), _t(1))
    assert sync_mod.binary_is_current(conn, "twin_a", v2, "Binary/b-d1")
    assert not sync_mod.binary_is_current(conn, "twin_a", v1, "Binary/b-d1")


def test_binary_is_current_false_when_binary_older_than_current_docref(tmp_path):
    conn = connect(tmp_path)
    v1, v2 = _docref(note="a"), _docref(note="b")
    upsert_raw(conn, "twin_a", v1, _t(0))
    upsert_raw(conn, "twin_a", _binary("d1"), _t(0))
    upsert_raw(conn, "twin_a", v2, _t(1))
    assert not sync_mod.binary_is_current(conn, "twin_a", v2, "Binary/b-d1")


def test_binary_is_current_false_after_v1_v2_v1_touch_ordering(tmp_path):
    conn = connect(tmp_path)
    v1, v2 = _docref(note="a"), _docref(note="b")
    upsert_raw(conn, "twin_a", v1, _t(0))
    upsert_raw(conn, "twin_a", v2, _t(1))
    upsert_raw(conn, "twin_a", _binary("d1"), _t(1))  # fetched for v2
    upsert_raw(conn, "twin_a", v1, _t(2))  # v1 current again, Binary is v2's
    assert not sync_mod.binary_is_current(conn, "twin_a", v1, "Binary/b-d1")


def test_binary_is_current_false_for_query_string_or_no_binary_id(tmp_path):
    conn = connect(tmp_path)
    doc = _docref()
    upsert_raw(conn, "twin_a", doc, NOW)
    upsert_raw(conn, "twin_a", _binary("d1"), NOW)
    assert not sync_mod.binary_is_current(conn, "twin_a", doc, "Binary/b-d1?x=1")
    assert not sync_mod.binary_is_current(conn, "twin_a", doc, "https://other.test/doc/1")


def test_binary_is_current_true_with_several_stored_binary_versions(tmp_path):
    conn = connect(tmp_path)
    doc = _docref()
    upsert_raw(conn, "twin_a", doc, _t(0))
    upsert_raw(conn, "twin_a", _binary("d1", "x"), _t(0))
    upsert_raw(conn, "twin_a", _binary("d1", "y"), _t(1))
    upsert_raw(conn, "twin_a", doc, _t(1))
    assert sync_mod.binary_is_current(conn, "twin_a", doc, "Binary/b-d1")


def test_binary_id_helper():
    assert binary_id("Binary/abc") == "abc"
    assert binary_id("https://h.test/R4/Binary/abc") == "abc"
    assert binary_id("Binary/abc?x=1") is None
    assert binary_id("Binary/abc/extra") is None
    assert binary_id("https://h.test/other/abc") is None


def test_binary_is_current_true_when_unchanged_and_present(tmp_path):
    conn = connect(tmp_path)
    doc = _docref()
    upsert_raw(conn, "twin_a", doc, NOW)
    upsert_raw(conn, "twin_a", _binary("d1"), NOW)
    before = conn.total_changes
    assert sync_mod.binary_is_current(conn, "twin_a", dict(doc), "Binary/" + "b-d1")
    assert sync_mod.binary_is_current(conn, "twin_a", doc, BASE + "Binary/b-d1")
    assert conn.total_changes == before


def _real_pull_setup(tmp_path, monkeypatch, memory_keyring, docs):
    cfg, store, conn = _setup(tmp_path, monkeypatch, memory_keyring, sync_mod.pull_patient)
    cfg = Config(
        fhir=cfg.fhir, patients=cfg.patients[:1], data_dir=cfg.data_dir,
        keychain_service=cfg.keychain_service,
    )
    reads = []
    respx.get(url__regex=rf"{BASE}Patient/.*").respond(
        200, json={"resourceType": "Patient", "id": "id-twin_a"}
    )

    def docs_response(request):
        return httpx.Response(
            200,
            json={"resourceType": "Bundle", "entry": [{"resource": d} for d in docs()]},
        )

    respx.get(BASE + "DocumentReference").mock(side_effect=docs_response)
    respx.get(url__regex=rf"{BASE}(?!Patient/|Binary/|DocumentReference).*").respond(
        200, json={"resourceType": "Bundle", "entry": []}
    )

    def binary_response(request):
        bid = request.url.path.rsplit("/", 1)[1]
        reads.append(bid)
        # volatile payload: differs on every read
        return httpx.Response(
            200, json={"resourceType": "Binary", "id": bid, "data": str(len(reads))}
        )

    respx.get(url__regex=rf"{BASE}Binary/.*").mock(side_effect=binary_response)
    return cfg, store, conn, reads


@respx.mock
def test_second_sync_fetches_zero_binaries_when_nothing_changed(
    tmp_path, monkeypatch, memory_keyring
):
    docs = lambda: [_docref("d1"), _docref("d2")]
    cfg, store, conn, reads = _real_pull_setup(tmp_path, monkeypatch, memory_keyring, docs)
    http = httpx.Client()
    sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW)
    assert sorted(reads) == ["b-d1", "b-d2"]
    reads.clear()
    rid = sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW + timedelta(minutes=1))
    assert reads == []
    assert _rows(conn, rid)["twin_a"]["unavailable_json"] == "[]"
    assert len(latest_resources(conn, "twin_a", "Binary")) == 2
    assert _rows(conn, rid)["twin_a"]["status"] == "ok"


@respx.mock
def test_unchanged_run_reports_changed_zero(tmp_path, monkeypatch, memory_keyring):
    docs = lambda: [_docref("d1"), _docref("d2")]
    cfg, store, conn, _reads = _real_pull_setup(tmp_path, monkeypatch, memory_keyring, docs)
    http = httpx.Client()
    sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW)
    rid = sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW)
    row = _rows(conn, rid)["twin_a"]
    assert row["changed_count"] == 0 and row["new_count"] == 0
    assert row["unchanged_count"] > 0


@respx.mock
def test_changed_docref_refetches_its_binary_only(tmp_path, monkeypatch, memory_keyring):
    state = {"note": "a"}
    docs = lambda: [_docref("d1", state["note"]), _docref("d2")]
    cfg, store, conn, reads = _real_pull_setup(tmp_path, monkeypatch, memory_keyring, docs)
    http = httpx.Client()
    sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW)
    reads.clear()
    state["note"] = "b"
    sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW)
    assert reads == ["b-d1"]


@respx.mock
def test_full_binaries_flag_refetches_all(tmp_path, monkeypatch, memory_keyring):
    docs = lambda: [_docref("d1"), _docref("d2")]
    cfg, store, conn, reads = _real_pull_setup(tmp_path, monkeypatch, memory_keyring, docs)
    http = httpx.Client()
    sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW)
    reads.clear()
    sync_mod.run_sync(cfg, conn, store, http, "manual", lambda: NOW, full_binaries=True)
    assert sorted(reads) == ["b-d1", "b-d2"]


def test_cli_full_binaries_flag_passed_to_run_sync(tmp_path, monkeypatch):
    import nicu.cli as cli_mod

    data = tmp_path / "data"
    data.mkdir()
    cfg_file = tmp_path / "c.toml"
    cfg_file.write_text(
        f'data_dir = "{data}"\n[fhir]\nbase_url = "https://fhir.example.test/R4/"\n'
        'client_id = "c"\nredirect_uri = "http://127.0.0.1:8765/callback"\nscopes = "openid"\n'
        '[[patients]]\nkey = "twin_a"\nlabel = "Twin A"\nbirth_date = 2026-01-01\n'
        "ga_weeks = 30\nga_days = 0\n"
    )
    seen = []

    def fake(cfg, conn, store, http, trigger, now, full_binaries=False):
        seen.append(full_binaries)
        return start_run(conn, trigger, now())

    monkeypatch.setattr(cli_mod, "run_sync", fake)
    monkeypatch.setattr(cli_mod, "TokenStore", lambda svc: None)
    cli_mod.main(["sync", "--config", str(cfg_file)])
    cli_mod.main(["sync", "--full-binaries", "--config", str(cfg_file)])
    assert seen == [False, True]


@respx.mock
def test_stale_binary_is_refetched_after_failed_refetch(tmp_path, monkeypatch, memory_keyring):
    state = {"note": "a", "fail": False}
    docs = lambda: [_docref("d1", state["note"])]
    cfg, store, conn, _reads = _real_pull_setup(tmp_path, monkeypatch, memory_keyring, docs)
    http = httpx.Client()
    ticks = iter(range(100))
    clock = lambda: NOW + timedelta(minutes=next(ticks))
    sync_mod.run_sync(cfg, conn, store, http, "manual", clock)
    state["note"] = "b"
    respx.get(url__regex=rf"{BASE}Binary/.*").respond(500)
    rid = sync_mod.run_sync(cfg, conn, store, http, "manual", clock)
    assert _rows(conn, rid)["twin_a"]["unavailable_json"] == '["note-content"]'
    respx.get(url__regex=rf"{BASE}Binary/.*").mock(
        return_value=httpx.Response(200, json=_binary("d1", "fresh"))
    )
    rid = sync_mod.run_sync(cfg, conn, store, http, "manual", clock)
    assert _rows(conn, rid)["twin_a"]["unavailable_json"] == "[]"
    assert latest_resources(conn, "twin_a", "Binary")[0]["data"] == "fresh"


@respx.mock
def test_failed_binary_reported_only_for_that_fetch(tmp_path, monkeypatch, memory_keyring):
    docs = lambda: [_docref("d1"), _docref("d2")]
    cfg, store, conn, _reads = _real_pull_setup(tmp_path, monkeypatch, memory_keyring, docs)
    http = httpx.Client()
    ticks = iter(range(100))
    clock = lambda: NOW + timedelta(minutes=next(ticks))
    sync_mod.run_sync(cfg, conn, store, http, "manual", clock)
    conn.execute("DELETE FROM raw_resources WHERE resource_id='b-d2'")
    conn.commit()
    attempts = []

    def fail(request):
        attempts.append(request.url.path.rsplit("/", 1)[1])
        return httpx.Response(500)

    respx.get(url__regex=rf"{BASE}Binary/.*").mock(side_effect=fail)
    rid = sync_mod.run_sync(cfg, conn, store, http, "manual", clock)
    assert attempts == ["b-d2"]  # b-d1 was skipped, only b-d2 was tried
    assert _rows(conn, rid)["twin_a"]["unavailable_json"] == '["note-content"]'


def test_binary_is_current_false_when_binary_predates_docref(tmp_path):
    conn = connect(tmp_path)
    doc = _docref()
    upsert_raw(conn, "twin_a", _binary("d1"), _t(0))
    upsert_raw(conn, "twin_a", doc, _t(1))
    assert not sync_mod.binary_is_current(conn, "twin_a", doc, "Binary/b-d1")


def test_steady_state_walk_never_refetches_endlessly(tmp_path):
    conn = connect(tmp_path)
    v1, v2 = _docref(note="a"), _docref(note="b")
    # (docref served by the server, expect the Binary to be skipped)
    steps = [
        (v1, False),  # first sync
        (v2, False),  # addendum
        (v2, True),
        (v2, True),
        (v1, False),  # reverted
        (v1, True),
        (v1, True),
        (v2, False),  # addendum again
        (v2, True),
    ]
    for n, (doc, skipped) in enumerate(steps):
        assert sync_mod.binary_is_current(conn, "twin_a", doc, "Binary/b-d1") is skipped, n
        if not skipped:
            upsert_raw(conn, "twin_a", _binary("d1", str(n)), _t(n))
        upsert_raw(conn, "twin_a", doc, _t(n))
