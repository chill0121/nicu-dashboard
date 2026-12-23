"""Extraction runner: pending selection, statuses, budget, Ctrl-C, guard, privacy. No network."""

import json
import math
import signal
import threading
import time
from datetime import UTC, datetime

import anthropic
import httpx2
import pytest
from notes_fakes import FakeClient, response

from nicu.ai.client import ApiKey, make_anthropic_client
from nicu.config import AiConfig
from nicu.extract import runner
from nicu.extract.prompt import SYSTEM_PROMPT
from nicu.extract.quotes import GuardResult
from nicu.extract.runner import (
    GUARD_KEYS,
    MAX_NOTE_CHARS,
    ExtractionStats,
    estimate_usd,
    pending_notes,
    price_per_mtok,
    reserve_usd,
    run_extraction,
)
from nicu.extract.schema import PROMPT_VERSION
from nicu.store.db import connect

from .samples import INJECTION, NAME, NOTE, SENTINELS, payload

MODEL = AiConfig().model
T1 = datetime(2026, 2, 1, 12, tzinfo=UTC)
MODEL_ONLY = "Xylophonequark"  # appears only in fake model output, never in a note


def _now():
    return T1


def add_note(conn, doc_id, text=NOTE, version="v1", key="twin_a", written_at="2026-02-01T08:00:00Z",
             status="ok"):
    with conn:
        conn.execute(
            "INSERT INTO notes (patient_key, doc_id, doc_version, written_at, status, text, text_hash)"
            " VALUES (?,?,?,?,?,?,?) ON CONFLICT (patient_key, doc_id) DO UPDATE SET"
            " doc_version=excluded.doc_version, text=excluded.text, status=excluded.status",
            (key, doc_id, version, written_at, status, text, "h-" + doc_id),
        )


def ok_response(**overrides):
    return response(payload=payload(**overrides), usage=(1000, 200))


def ok_client():
    return FakeClient(lambda kw: ok_response())


def rows(conn):
    return {r["doc_id"]: dict(r) for r in conn.execute("SELECT * FROM note_facts")}


def _req():
    return httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def api_error():
    msg = f"boom {NAME} {INJECTION}"
    return anthropic.InternalServerError(
        msg, response=httpx2.Response(500, request=_req()), body={"error": msg}
    )


def run(conn, client, notes=None, **kw):
    kw.setdefault("max_usd", 100.0)
    kw.setdefault("now", _now)
    if notes is None:
        notes = pending_notes(conn, "twin_a", MODEL)
    return run_extraction(conn, client, MODEL, notes, **kw)


# --- pending selection ------------------------------------------------------------
def test_pending_lists_notes_with_content_only(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    add_note(conn, "n2", written_at="2026-02-02T08:00:00Z")
    add_note(conn, "empty", text="", status="no_content")
    add_note(conn, "other", key="twin_b")
    got = pending_notes(conn, "twin_a", MODEL)
    assert [n.doc_id for n in got] == ["n2", "n1"]  # newest first
    assert got[0].doc_version == "v1" and got[0].patient_key == "twin_a"
    assert NAME not in repr(got[0]) and "Twin A" not in repr(got[0])


def test_resume_skips_ok_rows_and_retries_failures(tmp_path):
    conn = connect(tmp_path)
    statuses = ["ok", "refused", "too_long", "truncated", "invalid", "api_error"]
    for s in statuses:
        add_note(conn, s)
        with conn:
            conn.execute(
                "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model,"
                " status, created_at) VALUES ('twin_a',?,?,?,?,?,?)",
                (s, "v1", PROMPT_VERSION, MODEL, s, T1.isoformat()),
            )
    got = sorted(n.doc_id for n in pending_notes(conn, "twin_a", MODEL))
    assert got == ["api_error", "invalid", "truncated"]
    # another model is not done
    assert len(pending_notes(conn, "twin_a", "claude-haiku-5-5")) == 6


def test_prompt_version_change_reextracts(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    with conn:
        conn.execute(
            "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model,"
            " status, created_at) VALUES ('twin_a','n1','v1','facts-v0',?, 'ok', ?)",
            (MODEL, T1.isoformat()),
        )
    assert [n.doc_id for n in pending_notes(conn, "twin_a", MODEL)] == ["n1"]


def test_rerun_makes_no_calls_after_ok(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    run(conn, ok_client())
    client = ok_client()
    stats = run(conn, client)
    assert client.messages.calls == [] and sum(stats.status.values()) == 0


def test_changed_doc_version_reextracts_but_changed_text_same_version_does_not(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    run(conn, ok_client())
    add_note(conn, "n1", text=NOTE + " Extra line.")  # same doc_version
    assert pending_notes(conn, "twin_a", MODEL) == []
    add_note(conn, "n1", version="v2")
    assert [(n.doc_id, n.doc_version) for n in pending_notes(conn, "twin_a", MODEL)] == [("n1", "v2")]
    run(conn, ok_client())
    versions = [r["doc_version"] for r in conn.execute("SELECT doc_version FROM note_facts ORDER BY 1")]
    assert versions == ["v1", "v2"]


# --- statuses ---------------------------------------------------------------------
def test_every_status_is_recorded_and_the_run_continues(tmp_path):
    conn = connect(tmp_path)
    behaviours = {
        "ok": lambda: ok_response(),
        "refused": lambda: response(stop_reason="refusal", text="", usage=(10, 1)),
        "truncated": lambda: response(stop_reason="max_tokens", text="{", usage=(10, 4000)),
        "invalid": lambda: response(text="not json " + MODEL_ONLY, usage=(10, 5)),
        "api_error": lambda: api_error(),
    }
    for name in behaviours:
        add_note(conn, name, text=f"{NOTE} marker-{name}")
    add_note(conn, "too_long", text="x" * (MAX_NOTE_CHARS + 1))

    def behaviour(kw):
        content = kw["messages"][0]["content"]
        return behaviours[next(n for n in behaviours if f"marker-{n}" in content)]()

    client = FakeClient(behaviour)
    stats = run(conn, client, workers=2)
    assert len(client.messages.calls) == 5  # too_long is never sent
    assert stats.status == {s: 1 for s in [*behaviours, "too_long"]}
    got = rows(conn)
    assert {d: r["status"] for d, r in got.items()} == {d: d for d in got}
    for d, r in got.items():
        assert (r["facts_json"] is None) == (d != "ok")
        assert r["prompt_version"] == PROMPT_VERSION and r["model"] == MODEL
        assert r["created_at"] == T1.isoformat()
    assert (got["ok"]["input_tokens"], got["ok"]["output_tokens"]) == (1000, 200)
    assert got["ok"]["usd"] == pytest.approx(1000 * 2 / 1e6 + 200 * 10 / 1e6)
    assert got["truncated"]["output_tokens"] == 4000
    assert (got["too_long"]["input_tokens"], got["too_long"]["usd"]) == (0, 0.0)
    assert got["api_error"]["usd"] == 0.0
    assert stats.api_errors == {"InternalServerError/500": 1}
    assert stats.input_tokens == 1030 and stats.output_tokens == 4206
    assert stats.usd == pytest.approx(sum(r["usd"] for r in got.values()))


def test_missing_text_block_is_invalid(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    resp = ok_response()
    resp.content = [c for c in resp.content if c.type != "text"]
    stats = run(conn, FakeClient(lambda kw: resp))
    assert stats.status == {"invalid": 1}


def test_programming_errors_propagate(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    with pytest.raises(KeyError):
        run(conn, FakeClient(lambda kw: KeyError("bug")))


def test_early_stop_when_first_results_are_all_api_errors(tmp_path):
    conn = connect(tmp_path)
    for i in range(10):
        add_note(conn, f"n{i}")
    client = FakeClient(lambda kw: api_error())
    stats = run(conn, client, workers=2)
    assert stats.stopped_early is True
    calls = len(client.messages.calls)
    assert calls <= 2 * 2 - 1  # sliding window: at most workers - 1 more
    assert stats.status["api_error"] == calls
    assert stats.not_sent == 10 - calls


def bad_request():
    msg = f"bad {NAME}"
    return anthropic.BadRequestError(
        msg, response=httpx2.Response(400, request=_req()), body={"error": msg}
    )


def test_note_specific_errors_never_stop_the_run(tmp_path):
    # Newest-first ordering: a note that always fails with 400 must not starve older notes.
    conn = connect(tmp_path)
    add_note(conn, "new", text=f"{NOTE} marker-bad", written_at="2026-02-03T08:00:00Z")
    for i in range(5):
        add_note(conn, f"old{i}")

    def behaviour(kw):
        return bad_request() if "marker-bad" in kw["messages"][0]["content"] else ok_response()

    stats = run(conn, FakeClient(behaviour), workers=1)
    assert stats.stopped_early is False and stats.not_sent == 0
    assert stats.status == {"api_error": 1, "ok": 5}
    assert stats.api_errors == {"BadRequestError/400": 1}


def test_transient_streak_mid_run_stops(tmp_path):
    conn = connect(tmp_path)
    for i in range(8):
        add_note(conn, f"n{i}", text=f"{NOTE} marker-{i}")

    def behaviour(kw):
        content = kw["messages"][0]["content"]
        return ok_response() if "marker-0" in content or "marker-1" in content else api_error()

    stats = run(conn, FakeClient(behaviour), workers=1)
    assert stats.stopped_early is True
    assert stats.status == {"ok": 2, "api_error": 1} and stats.not_sent == 5


def test_workers_bounds(tmp_path):
    conn = connect(tmp_path)
    for bad in (0, 9, True, 2.0):
        with pytest.raises(ValueError):
            run(conn, ok_client(), notes=[], workers=bad)
    run(conn, ok_client(), notes=[], workers=8)


@pytest.mark.parametrize("bad", [0, -1.0, math.nan, math.inf, True, "2"])
def test_max_usd_must_be_finite_and_positive(tmp_path, bad):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    client = ok_client()
    with pytest.raises(ValueError):
        run(conn, client, max_usd=bad)
    assert client.messages.calls == []


def test_sliding_window_never_exceeds_workers(tmp_path):
    import threading

    conn = connect(tmp_path)
    for i in range(12):
        add_note(conn, f"n{i:02d}")
    lock = threading.Lock()
    state = {"now": 0, "max": 0}

    def slow(kw):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.01)
        with lock:
            state["now"] -= 1
        return ok_response()

    stats = run(conn, FakeClient(slow), workers=3)
    assert stats.status == {"ok": 12} and state["max"] <= 3


# --- budget -----------------------------------------------------------------------
def test_price_table():
    assert price_per_mtok("claude-sonnet-5-5") == (2.0, 10.0)
    assert price_per_mtok("claude-haiku-5-5") == (0.10, 0.50)
    assert price_per_mtok("claude-opus-5-5") == (4.0, 20.0)
    assert price_per_mtok("claude-sonnet-5-5-20261101") == (2.0, 10.0)
    assert price_per_mtok("some-unknown-model") == (4.0, 20.0)  # unknown: priced as the dearest


def test_estimate_is_conservative_and_text_free(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    notes = pending_notes(conn, "twin_a", MODEL)
    est = estimate_usd(notes, MODEL)
    assert est > (len(SYSTEM_PROMPT) + len(NOTE)) / 4 * 2 / 1e6
    assert estimate_usd([], MODEL) == 0
    # the reservation used by the budget covers the full output limit
    assert reserve_usd(notes[0], MODEL) >= 4000 * 10 / 1e6 + (len(SYSTEM_PROMPT) + len(NOTE)) / 4 * 2 / 1e6


def test_reservation_uses_the_escaped_text_actually_sent(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "plain", text="a" * 50_000)
    add_note(conn, "amps", text="&" * 50_000)
    notes = {n.doc_id: n for n in pending_notes(conn, "twin_a", MODEL)}
    extra = reserve_usd(notes["amps"], MODEL) - reserve_usd(notes["plain"], MODEL)
    assert extra >= 50_000 * 4 / 4 * 2 / 1e6 * 0.99  # "&" is sent as "&amp;"


def test_budget_stop_at_max_usd(tmp_path):
    conn = connect(tmp_path)
    for i in range(10):
        add_note(conn, f"n{i}")
    notes = pending_notes(conn, "twin_a", MODEL)
    per_note = reserve_usd(notes[0], MODEL)
    client = FakeClient(lambda kw: response(payload=payload(), usage=(1000, 2000)))  # 0.022 USD
    stats = run(conn, client, notes=notes, workers=1, max_usd=per_note * 3.5)
    sent = len(client.messages.calls)
    assert 3 <= sent < 10
    assert stats.budget_stopped is True
    assert stats.status["budget_stop"] == 10 - sent and stats.status["ok"] == sent
    assert stats.usd <= per_note * 3.5
    # budget-stopped notes are not recorded and stay pending
    assert len(rows(conn)) == sent
    assert len(pending_notes(conn, "twin_a", MODEL)) == 10 - sent


def test_budget_never_exceeded_with_parallel_workers(tmp_path):
    conn = connect(tmp_path)
    for i in range(10):
        add_note(conn, f"n{i}")
    notes = pending_notes(conn, "twin_a", MODEL)
    per_note = reserve_usd(notes[0], MODEL)
    client = FakeClient(lambda kw: response(payload=payload(), usage=(10**6, 10**5)))  # 3 USD each
    stats = run(conn, client, notes=notes, workers=4, max_usd=per_note * 2.5)
    assert len(client.messages.calls) == 2  # committed estimate caps in-flight calls
    assert stats.budget_stopped and stats.status["budget_stop"] == 8


def test_budget_too_small_sends_nothing(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    client = ok_client()
    stats = run(conn, client, max_usd=1e-9)
    assert client.messages.calls == [] and stats.status == {"budget_stop": 1}


def test_budget_boundary_exactly_at_max_usd_is_allowed(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    add_note(conn, "n2")
    notes = pending_notes(conn, "twin_a", MODEL)
    cap = reserve_usd(notes[0], MODEL)
    client = ok_client()
    stats = run(conn, client, notes=notes, workers=1, max_usd=cap)
    # the first reservation equals the cap and is sent; the second would pass it
    assert len(client.messages.calls) == 1
    assert stats.status == {"ok": 1, "budget_stop": 1}


def test_too_long_boundary(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "at_limit", text="x" * MAX_NOTE_CHARS)
    add_note(conn, "over", text="x" * (MAX_NOTE_CHARS + 1))
    client = ok_client()
    stats = run(conn, client)
    assert MAX_NOTE_CHARS == 60_000
    assert len(client.messages.calls) == 1
    assert {d: r["status"] for d, r in rows(conn).items()} == {"at_limit": "ok", "over": "too_long"}
    assert stats.status == {"ok": 1, "too_long": 1}


# --- Ctrl-C ---------------------------------------------------------------------
@pytest.fixture
def default_sigint():
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, previous)


def test_real_sigint_records_every_paid_call(tmp_path, default_sigint):
    conn = connect(tmp_path)
    for i in range(30):
        add_note(conn, f"n{i:02d}", text=f"{NOTE} marker-{i:02d}")
    main = threading.main_thread().ident
    assert threading.get_ident() == main

    def behaviour(kw):
        if "marker-05" in kw["messages"][0]["content"]:
            time.sleep(0.03)
            signal.pthread_kill(main, signal.SIGINT)  # a real Ctrl-C while calls are in flight
        time.sleep(0.1)
        return ok_response()

    client = FakeClient(behaviour)
    stats = ExtractionStats()
    with pytest.raises(KeyboardInterrupt):
        run(conn, client, workers=4, stats=stats)
    time.sleep(0.3)  # stray background calls would show up now
    got = rows(conn)
    calls = len(client.messages.calls)
    assert 5 < calls < 30
    assert len(got) == calls  # every in-flight result is stored
    assert {r["status"] for r in got.values()} == {"ok"}
    assert stats.interrupted is True and stats.status["ok"] == calls
    assert stats.usd == pytest.approx(sum(r["usd"] for r in got.values()))


def test_interrupt_while_recording_keeps_the_result(tmp_path, monkeypatch):
    conn = connect(tmp_path)
    for i in range(10):
        add_note(conn, f"n{i}")
    real_guard = runner.guard_details
    hits = {"n": 0}

    def guard(facts, text):
        hits["n"] += 1
        if hits["n"] == 3:  # Ctrl-C after the result was taken but before it was stored
            raise KeyboardInterrupt
        return real_guard(facts, text)

    monkeypatch.setattr(runner, "guard_details", guard)
    client = FakeClient(lambda kw: (time.sleep(0.01), ok_response())[1])
    stats = ExtractionStats()
    with pytest.raises(KeyboardInterrupt):
        run(conn, client, workers=2, stats=stats)
    time.sleep(0.2)
    calls = len(client.messages.calls)
    assert len(rows(conn)) == calls and calls < 10
    assert stats.interrupted is True


def test_interrupt_from_clock_keeps_every_result(tmp_path):
    conn = connect(tmp_path)
    for i in range(30):
        add_note(conn, f"n{i:02d}")

    def slow(kw):
        time.sleep(0.02)
        return ok_response()

    client = FakeClient(slow)
    ticks = {"n": 0}

    def now():
        ticks["n"] += 1
        if ticks["n"] == 3:  # Ctrl-C arrives on the main thread while recording
            raise KeyboardInterrupt
        return T1

    with pytest.raises(KeyboardInterrupt):
        run(conn, client, workers=4, now=now)
    time.sleep(0.3)
    calls = len(client.messages.calls)
    assert len(rows(conn)) == calls and calls < 30


def test_programming_error_returns_partial_stats(tmp_path):
    conn = connect(tmp_path)
    for i in range(6):
        add_note(conn, f"n{i}", text=f"{NOTE} marker-{i}")

    def behaviour(kw):
        return KeyError("bug") if "marker-3" in kw["messages"][0]["content"] else ok_response()

    stats = ExtractionStats()
    with pytest.raises(KeyError):
        run(conn, FakeClient(behaviour), workers=1, stats=stats)
    assert stats.interrupted is True and stats.status == {"ok": 3}
    assert stats.usd > 0


# --- quote guard ------------------------------------------------------------------
def test_guard_is_applied_before_storing_and_counts_are_in_stats(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    bad_measure = {"kind": "weight_g", "value": 999, "quote": f"Weight today 999 g {MODEL_ONLY}"}
    bad_event = {"category": "other", "needs_followup": False, "quote": f"{MODEL_ONLY} said so"}
    out = payload(
        measurements=[*payload()["measurements"], bad_measure],
        events=[*payload()["events"], payload()["events"][0], bad_event],
    )
    stats = run(conn, FakeClient(lambda kw: response(payload=out)))
    facts = json.loads(rows(conn)["n1"]["facts_json"])
    assert len(facts["measurements"]) == 2 and len(facts["events"]) == 1
    assert MODEL_ONLY not in json.dumps(facts)
    assert set(stats.guard_drops) == set(GUARD_KEYS)
    assert stats.guard_drops["measurements"] == 1
    assert stats.guard_drops["events"] == 1
    assert stats.guard_drops["duplicates"] == 1
    assert sum(stats.guard_drops.values()) == 3


def test_guard_drop_keys_are_fixed(monkeypatch, tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    real = runner.guard_details

    def odd(facts, text):
        r = real(facts, text)
        return GuardResult(r.facts, {NAME: 2, "feeds": 1}, r.reasons, r.ungrounded_by_field)

    monkeypatch.setattr(runner, "guard_details", odd)
    stats = run(conn, FakeClient(lambda kw: ok_response()))
    assert set(stats.guard_drops) == set(GUARD_KEYS)
    assert stats.guard_drops["other"] == 2 and stats.guard_drops["feeds"] == 1
    stored = json.loads(rows(conn)["n1"]["guard_json"])
    assert NAME not in json.dumps(stored) and stored["other"] == 2


# --- privacy ----------------------------------------------------------------------
def test_sentinels_never_leave_facts_json(tmp_path, capsys):
    conn = connect(tmp_path)
    behaviours = [
        lambda: response(payload=payload(events=[
            {"category": "other", "needs_followup": False, "quote": f"{MODEL_ONLY} {NAME}"}])),
        lambda: response(text=f'{{"author_role": "{MODEL_ONLY}"}}'),
        lambda: api_error(),
        lambda: response(stop_reason="refusal", text=MODEL_ONLY),
    ]
    for i in range(len(behaviours)):
        add_note(conn, f"n{i}", text=f"{NOTE} marker-{i}")

    def behaviour(kw):
        content = kw["messages"][0]["content"]
        return behaviours[next(i for i in range(len(behaviours)) if f"marker-{i}" in content)]()

    lines: list[str] = []
    stats = run(conn, FakeClient(behaviour), progress=lines.append)
    printed = capsys.readouterr()
    rendered = repr(stats) + str(stats) + printed.out + printed.err + "\n".join(lines)
    assert lines
    for s in (*SENTINELS, MODEL_ONLY, "boom"):
        assert s not in rendered
    for r in rows(conn).values():
        for col, value in r.items():
            if col not in ("facts_json", "raw_json"):
                for s in (*SENTINELS, MODEL_ONLY):
                    assert s not in str(value)
        assert MODEL_ONLY not in str(r["facts_json"])
    # raw_json (local only, like facts_json) keeps the pre-guard output of the ok row only
    stored = rows(conn)
    assert MODEL_ONLY in stored["n0"]["raw_json"]
    assert all(stored[d]["raw_json"] is None for d in ("n1", "n2", "n3"))


# --- pre-guard facts (task 13) ----------------------------------------------------
def test_raw_json_keeps_pre_guard_facts_and_facts_json_only_guarded(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    bad_measure = {"kind": "weight_g", "value": 999, "quote": f"Weight today 999 g {MODEL_ONLY}"}
    out = payload(measurements=[*payload()["measurements"], bad_measure])
    run(conn, FakeClient(lambda kw: response(payload=out)))
    r = rows(conn)["n1"]
    raw = json.loads(r["raw_json"])
    assert len(raw["measurements"]) == 3 and MODEL_ONLY in r["raw_json"]
    assert raw["measurements"][2]["value"] == 999
    assert len(json.loads(r["facts_json"])["measurements"]) == 2
    guard = json.loads(r["guard_json"])
    assert guard["measurements"] == 1
    assert guard["reasons"]["measurements"]["quote_not_in_note"] == 1
    assert set(guard["ungrounded_by_field"]) == {"time_text", "event_date_text", "period_text",
                                                 "route", "count", "due_text", "date_text"}
    for key in GUARD_KEYS:
        assert type(guard[key]) is int


def test_raw_json_is_null_for_failed_rows_and_replaced_on_retry(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    run(conn, FakeClient(lambda kw: response(text="not json")))
    assert rows(conn)["n1"]["status"] == "invalid" and rows(conn)["n1"]["raw_json"] is None
    run(conn, ok_client())
    r = rows(conn)["n1"]
    assert r["status"] == "ok" and json.loads(r["raw_json"])["author_role"] == "physician_neonatology"


def test_stats_is_counts_only():
    stats = ExtractionStats()
    assert stats.usd == 0 and stats.budget_stopped is False and stats.stopped_early is False
    assert stats.interrupted is False and stats.not_sent == 0


# --- real SDK over MockTransport --------------------------------------------------
def test_real_sdk_wire_body(tmp_path):
    requests: list = []

    def handler(request):
        requests.append(request)
        return httpx2.Response(200, json={
            "id": "msg_test", "type": "message", "role": "assistant", "model": MODEL,
            "content": [{"type": "text", "text": json.dumps(payload())}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 11, "output_tokens": 7},
        })

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    client = make_anthropic_client(ApiKey("sk-ant-test-only"), http_client=http)
    conn = connect(tmp_path)
    add_note(conn, "n1")
    stats = run(conn, client)
    assert stats.status == {"ok": 1}
    assert len(requests) == 1
    req = requests[0]
    assert req.url.host == "api.anthropic.com" and req.url.path == "/v1/messages"
    body = json.loads(req.content)
    assert body["model"] == "claude-sonnet-5-6" == MODEL
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "thinking" not in body and "tool_choice" not in body and "tools" not in body
    assert [m["role"] for m in body["messages"]] == ["user"]
    assert body["messages"][0]["content"].startswith("<note>")
    assert body["system"] == SYSTEM_PROMPT
    r = rows(conn)["n1"]
    assert (r["input_tokens"], r["output_tokens"]) == (11, 7)


def test_guard_drops_are_stored_per_row_with_fixed_keys(tmp_path, monkeypatch):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    add_note(conn, "n2", text=f"{NOTE} second")
    real = runner.guard_details
    monkeypatch.setattr(runner, "guard_details", lambda facts, text: GuardResult(
        facts, {NAME: 2, "feeds": 1}, real(facts, text).reasons, real(facts, text).ungrounded_by_field))
    seq = iter([ok_response(), response(stop_reason="refusal", text="")])
    run(conn, FakeClient(lambda kw: next(seq)), workers=1)
    stored = {k: r["guard_json"] for k, r in rows(conn).items()}
    ok_doc = next(k for k, r in rows(conn).items() if r["status"] == "ok")
    other = next(k for k in stored if k != ok_doc)
    drops = json.loads(stored[ok_doc])
    assert set(drops) == {*GUARD_KEYS, "reasons", "ungrounded_by_field"}
    assert drops["other"] == 2 and drops["feeds"] == 1
    assert NAME not in stored[ok_doc]
    assert stored[other] is None  # no facts, no guard


# --- attempts and auth stop (task 12 fix round) -------------------------------------
def truncated_client():
    return FakeClient(lambda kw: response(stop_reason="max_tokens", text=""))


def _attempts(conn, doc_id="n1"):
    return conn.execute(
        "SELECT doc_version, attempts FROM note_facts WHERE doc_id=? ORDER BY doc_version", (doc_id,)
    ).fetchall()


def test_retryable_failures_are_final_after_three_attempts(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    client = truncated_client()
    for _ in range(5):
        run(conn, client)
    assert len(client.messages.calls) == runner.MAX_ATTEMPTS == 3
    assert [tuple(r) for r in _attempts(conn)] == [("v1", 3)]
    assert pending_notes(conn, "twin_a", MODEL) == []


@pytest.mark.parametrize("make", [
    lambda: response(text="not json"),  # invalid
    api_error,  # transient api_error
])
def test_invalid_and_api_error_also_stop_after_three(tmp_path, make):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    client = FakeClient(lambda kw: make())
    for _ in range(4):
        run(conn, client)
    assert len(client.messages.calls) == 3


def test_doc_version_change_resets_attempts(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    client = truncated_client()
    for _ in range(3):
        run(conn, client)
    add_note(conn, "n1", version="v2")
    assert [n.doc_id for n in pending_notes(conn, "twin_a", MODEL)] == ["n1"]
    run(conn, client)
    assert len(client.messages.calls) == 4
    assert [tuple(r) for r in _attempts(conn)] == [("v1", 3), ("v2", 1)]


def test_prompt_version_change_resets_attempts(tmp_path, monkeypatch):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    client = truncated_client()
    for _ in range(3):
        run(conn, client)
    monkeypatch.setattr(runner, "PROMPT_VERSION", "facts-test-next")
    assert [n.doc_id for n in pending_notes(conn, "twin_a", MODEL)] == ["n1"]
    run(conn, client)
    assert len(client.messages.calls) == 4


def test_rows_without_attempts_count_as_one(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    with conn:
        conn.execute(
            "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model,"
            " status, created_at) VALUES ('twin_a','n1','v1',?,?,'truncated',?)",
            (PROMPT_VERSION, MODEL, T1.isoformat()),
        )
    client = truncated_client()
    for _ in range(4):
        run(conn, client)
    assert len(client.messages.calls) == 2
    assert [tuple(r) for r in _attempts(conn)] == [("v1", 3)]


def test_ok_and_refused_are_final_regardless_of_attempts(tmp_path):
    conn = connect(tmp_path)
    add_note(conn, "n1")
    add_note(conn, "n2", text=f"{NOTE} two")
    seq = iter([response(stop_reason="refusal", text=""), ok_response()])
    run(conn, FakeClient(lambda kw: next(seq)), workers=1)
    assert pending_notes(conn, "twin_a", MODEL) == []


def _auth_error(code):
    cls = anthropic.AuthenticationError if code == 401 else anthropic.PermissionDeniedError
    msg = f"denied {NAME} {INJECTION}"
    return cls(msg, response=httpx2.Response(code, request=_req()), body={"error": msg})


@pytest.mark.parametrize("code", [401, 403])
def test_auth_errors_stop_the_run_at_once(tmp_path, code):
    conn = connect(tmp_path)
    for i in range(6):
        add_note(conn, f"n{i}", text=f"{NOTE} marker-{i}")
    client = FakeClient(lambda kw: _auth_error(code))
    lines: list[str] = []
    stats = run(conn, client, workers=1, progress=lines.append)
    assert len(client.messages.calls) == 1
    assert stats.auth_failed == code
    assert stats.not_sent == 5
    assert any(f"authentication failed (HTTP {code})" in line for line in lines)
    for s in (*SENTINELS, "denied"):
        assert s not in "\n".join(lines) + repr(stats)


def test_other_4xx_errors_do_not_stop_the_run(tmp_path):
    conn = connect(tmp_path)
    for i in range(3):
        add_note(conn, f"n{i}", text=f"{NOTE} marker-{i}")
    client = FakeClient(lambda kw: bad_request())
    stats = run(conn, client, workers=1)
    assert len(client.messages.calls) == 3 and stats.auth_failed is None


def test_v2_guard_keys_are_fixed():
    assert GUARD_KEYS == ("feeds", "brady_events", "measurements", "events", "idfs", "intakes",
                          "respiratory_support", "feeding_order", "oral_total", "crib", "caffeine",
                          "brady_status",
                          "ungrounded_fields", "duplicates", "other")


def test_sonnet_5_6_is_priced_and_schema_failures_are_invalid():
    assert price_per_mtok("claude-sonnet-5-6") == (2.0, 10.0)
    assert price_per_mtok("claude-opus-5-6") == (4.0, 20.0)
    resp = response(payload=payload(), stop_reason="schema_enforcement_failed", usage=(1000, 200))
    out = runner.extract_one(FakeClient(lambda kw: resp), "claude-sonnet-5-6", NOTE)
    assert (out.status, out.facts, out.output_tokens) == ("invalid", None, 200)
