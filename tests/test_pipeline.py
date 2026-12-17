"""nicu.pipeline.run_pipeline on the synthetic stay. No network, no real API, no real data."""

from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

import nicu.sync as sync_mod
from nicu.config import AiConfig, Config, FhirConfig
from nicu.derive import brady, followups, visits
from nicu.derive.feeding import feeding_card, latest_feeding
from nicu.derive.growth import growth
from nicu.derive.timeutil import today
from nicu.extract.runner import ExtractionStats
from nicu.fhir.oauth import SmartEndpoints
from nicu.fhir.pull import PullResult
from nicu.locking import AlreadyRunning, file_lock
from nicu.pipeline import LOCK_NAME, run_pipeline
from nicu.secrets import TokenSet, TokenStore
from nicu.store.db import connect
from nicu.synthetic.fake_client import SyntheticFactsClient
from nicu.synthetic.generator import generate_stay
from nicu.synthetic.load import load_synthetic

TZ = "America/Los_Angeles"
STAY = generate_stay(days=12)
NOW = datetime(2031, 4, 1, 4, 0, tzinfo=UTC)  # evening of the last fake day, local time
EP = SmartEndpoints(authorize="https://x.test/a", token="https://x.test/t")
SENTINEL = "Jane Sentinelperson"
N_NOTES = sum(
    1 for rs in STAY.resources.values() for r in rs if r["resourceType"] == "DocumentReference"
)
DERIVED = ("notes", "labs", "stay", "measurements", "feeds", "brady_events", "visits",
           "note_events", "resp_support")


def _cfg(tmp_path, **ai):
    return Config(
        fhir=FhirConfig("https://fhir.example.test/R4/", "c", "http://127.0.0.1:1/cb", "s"),
        patients=STAY.patients,
        data_dir=tmp_path,
        keychain_service="svc-pipeline",
        timezone=TZ,
        ai=AiConfig(**{"max_notes_per_run": 500, "max_usd_per_run": 100.0, **ai}),
    )


@pytest.fixture
def env(tmp_path, monkeypatch, memory_keyring):
    def make(**ai):
        data = tmp_path / "data"
        cfg = _cfg(data, **ai)
        store = TokenStore(cfg.keychain_service)
        for p in cfg.patients:
            store.save(p.key, TokenSet("A", "R", NOW.replace(year=2035), f"fid-{p.key}", "s", {}))
        failing: set[str] = set()

        def pull(client, fid, **kw):
            key = fid.removeprefix("fid-")
            if key in failing:
                raise RuntimeError(f"boom {SENTINEL}")
            return PullResult(list(STAY.resources[key]), [])

        monkeypatch.setattr(sync_mod, "discover", lambda http, base: EP)
        monkeypatch.setattr(sync_mod, "pull_patient", pull)
        client = SyntheticFactsClient(STAY)
        made: list = []

        def factory():
            made.append(1)
            return client

        e = SimpleNamespace(cfg=cfg, conn=connect(data), store=store, client=client, made=made,
                            failing=failing, factory=factory)

        def run(**kw):
            kw.setdefault("client_factory", e.factory)
            return run_pipeline(e.cfg, e.conn, store=e.store, http=httpx.Client(),
                                now=lambda: NOW, **kw)

        e.run = run
        return e

    return make


def _calls(e) -> int:
    return e.client.messages.calls


def _derived(conn, key):
    return {
        "tracker": brady.tracker(conn, key, TZ, NOW),
        "feeding": latest_feeding(conn, key),
        "growth": growth(conn, key, TZ, today(NOW, TZ)),
        "last_seen": visits.last_seen(conn, key, NOW),
        "followups": followups.compute(conn, key, TZ, NOW),
        "card": feeding_card(conn, key, TZ, NOW),
    }


def test_end_to_end_matches_ground_truth(env, tmp_path):
    e = env()
    result = e.run()
    assert _calls(e) == N_NOTES
    assert result.extraction.status["ok"] == N_NOTES
    assert result.sync_run_id is not None
    assert result.patients == {"twin_a": "updated", "twin_b": "updated"}
    assert set(result.normalized) == {"twin_a", "twin_b"}
    assert result.derived_counts["visits"] == N_NOTES

    truth = connect(tmp_path / "truth")
    load_synthetic(truth, STAY, NOW)
    for key in ("twin_a", "twin_b"):
        got, want = _derived(e.conn, key), _derived(truth, key)
        assert any(v is not None for _, v in got["tracker"].strip_7d)
        assert got["feeding"] is not None and got["growth"].latest is not None
        assert got["last_seen"] and got["followups"]
        # task 14b: zero only from none_reported, silence is not stated, and the
        # copy-forward dated rows land on their own (earlier) day
        flags = set(got["tracker"].day_flags_7d.values())
        assert {"count", "none_reported", "not_stated"} <= flags, key
        assert got["tracker"].last_event_date is not None
        card = got["card"]
        assert card.order and card.order.volume_ml and card.idfs and card.intake, key
        assert got == want, key


def test_second_run_extracts_nothing_and_makes_no_calls(env):
    e = env()
    e.run()
    calls, made = _calls(e), len(e.made)
    result = e.run()
    assert _calls(e) == calls and len(e.made) == made  # no client is even built
    assert result.pending == 0
    assert result.extraction is None or sum(result.extraction.status.values()) == 0
    assert result.derived_counts["visits"] == N_NOTES


def _marker(conn, key):
    with conn:
        conn.execute("INSERT INTO feeds (patient_key, doc_id, at) VALUES (?, 'marker', NULL)", (key,))


def _snapshot(conn, key):
    return {
        t: sorted(map(tuple, conn.execute(f"SELECT * FROM {t} WHERE patient_key=?", (key,))), key=repr)
        for t in DERIVED
    }


def test_failed_sync_keeps_previous_derived_and_other_patient_updates(env):
    e = env()
    e.run()
    _marker(e.conn, "twin_a")
    _marker(e.conn, "twin_b")
    before = _snapshot(e.conn, "twin_a")
    e.failing.add("twin_a")
    result = e.run()
    assert result.patients["twin_a"] == "sync error"
    assert result.patients["twin_b"] == "updated"
    assert "twin_a" not in result.normalized
    assert _snapshot(e.conn, "twin_a") == before  # marker and everything else untouched
    assert e.conn.execute(
        "SELECT count(*) FROM feeds WHERE patient_key='twin_b' AND doc_id='marker'"
    ).fetchone()[0] == 0  # rebuilt


def test_failed_sync_patient_is_not_extracted(env):
    e = env()
    e.failing.add("twin_a")
    result = e.run()
    assert result.patients["twin_a"] == "sync error"
    n_b = sum(1 for r in STAY.resources["twin_b"] if r["resourceType"] == "DocumentReference")
    assert _calls(e) == n_b
    assert e.conn.execute("SELECT count(*) FROM visits WHERE patient_key='twin_a'").fetchone()[0] == 0


def test_skip_extract_makes_no_client_calls_but_estimates(env):
    e = env()
    result = e.run(skip_extract=True)
    assert _calls(e) == 0 and e.made == []
    assert result.extraction is None
    assert result.pending == N_NOTES and result.to_send == N_NOTES
    assert result.estimate_usd > 0
    assert result.normalized["twin_a"]["notes"] > 0
    assert result.derived_counts["visits"] == 0


def test_skip_sync_uses_stored_raw_for_every_patient(env):
    e = env()
    e.run(skip_extract=True)
    runs = e.conn.execute("SELECT count(*) FROM sync_runs").fetchone()[0]
    e.failing.update({"twin_a", "twin_b"})  # would fail if sync ran
    result = e.run(skip_sync=True)
    assert result.sync_run_id is None
    assert e.conn.execute("SELECT count(*) FROM sync_runs").fetchone()[0] == runs
    assert result.patients == {"twin_a": "updated", "twin_b": "updated"}
    assert _calls(e) == N_NOTES


def test_max_notes_is_capped_by_config(env):
    e = env(max_notes_per_run=3)
    result = e.run(max_notes=5)
    assert _calls(e) == 3 and result.to_send == 3 and result.pending == N_NOTES
    e2 = env()
    e2.run(max_notes=4)
    assert _calls(e2) == 4


def test_capped_run_covers_both_patients(env):
    e = env()
    e.run(max_notes=4)
    keys = {r[0] for r in e.conn.execute("SELECT patient_key FROM note_facts")}
    assert keys == {"twin_a", "twin_b"}


def test_cost_cap_stops_extraction_and_says_so(env):
    e = env(max_usd_per_run=0.1)
    lines: list[str] = []
    result = e.run(progress=lines.append)
    assert result.extraction.budget_stopped
    assert 0 < _calls(e) < N_NOTES
    assert result.extraction.status["budget_stop"] == N_NOTES - _calls(e)
    assert any("cost cap" in line for line in lines)


def test_lock_prevents_overlapping_pipelines(env):
    e = env()
    with file_lock(e.cfg.data_dir / LOCK_NAME), pytest.raises(AlreadyRunning):
        e.run()
    assert _calls(e) == 0 and e.made == []
    assert e.conn.execute("SELECT count(*) FROM sync_runs").fetchone()[0] == 0
    assert LOCK_NAME == "sync.lock"  # the same lock as `nicu sync`
    e.run(skip_extract=True)  # released


def test_client_factory_error_is_a_class_name_and_facts_still_rebuild(env):
    e = env()

    def boom():
        raise RuntimeError(f"no key {SENTINEL}")

    result = e.run(client_factory=boom)
    assert result.extraction_error == "RuntimeError"
    assert _calls(e) == 0
    assert result.patients == {"twin_a": "updated", "twin_b": "updated"}
    assert SENTINEL not in repr(result)


def test_extraction_bug_is_a_class_name_and_results_so_far_are_used(env):
    e = env()
    real = e.client.messages.create
    state = {"n": 0}

    def flaky(**kw):
        state["n"] += 1
        if state["n"] == 3:
            raise ValueError(f"bug {SENTINEL}")
        return real(**kw)

    e.client.messages.create = flaky
    result = e.run()
    assert result.extraction_error == "ValueError"
    assert result.extraction.interrupted
    assert result.derived_counts["visits"] == result.extraction.status["ok"] > 0
    assert SENTINEL not in repr(result)


def test_keyboard_interrupt_propagates_keeps_spend_and_releases_lock(env):
    e = env()

    def stop(**kw):
        raise KeyboardInterrupt

    e.client.messages.create = stop
    stats = ExtractionStats()
    with pytest.raises(KeyboardInterrupt):
        e.run(stats=stats)
    assert stats.interrupted
    with file_lock(e.cfg.data_dir / LOCK_NAME):
        pass


def test_normalize_failure_keeps_that_patient(env, monkeypatch):
    import nicu.pipeline as pipeline_mod

    e = env()
    e.run(skip_extract=True)
    _marker(e.conn, "twin_a")
    before = _snapshot(e.conn, "twin_a")
    real = pipeline_mod.rebuild_normalized

    def flaky(conn, key):
        if key == "twin_a":
            raise ValueError(SENTINEL)
        return real(conn, key)

    monkeypatch.setattr(pipeline_mod, "rebuild_normalized", flaky)
    result = e.run()
    assert result.patients["twin_a"] == "failed ValueError"
    assert result.patients["twin_b"] == "updated"
    assert _snapshot(e.conn, "twin_a") == before
    assert SENTINEL not in repr(result)


def test_fact_rebuild_failure_is_reported_as_partly_updated(env, monkeypatch):
    import nicu.pipeline as pipeline_mod

    e = env()
    real = pipeline_mod.rebuild_fact_tables

    def flaky(conn, key):
        if key == "twin_a":
            raise ValueError(SENTINEL)
        return real(conn, key)

    monkeypatch.setattr(pipeline_mod, "rebuild_fact_tables", flaky)
    result = e.run()
    assert result.patients["twin_a"] == "facts failed ValueError"
    assert result.patients["twin_b"] == "updated"
    assert "twin_a" in result.normalized  # normalized tables were updated
