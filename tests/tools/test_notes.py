import json
import time
from datetime import UTC, datetime

import anthropic
import httpx2
import pytest
from notes_fakes import (
    NAME,
    SENTENCE,
    SENTINELS,
    TAG,
    FakeClient,
    binary,
    doc_ref,
    note_html,
    ok_payload,
    response,
    seed_note,
)

from nicu.store.db import connect
from nicu.store.raw import upsert_raw
from nicu.tools import notes
from nicu.tools.notes import (
    MAX_NOTE_CHARS,
    MODEL,
    PROMPT_VERSION,
    ApiKey,
    build_request,
    extract_note,
    find_notes,
    html_to_text,
    plan_extraction,
    resolve_api_key,
    run_extractions,
)

T1 = datetime(2026, 2, 1, 12, tzinfo=UTC)
T2 = datetime(2026, 2, 2, 12, tzinfo=UTC)


def _now():
    return T2


# --- HTML to text ---
def test_html_to_text_drops_script_and_style_and_collapses_whitespace():
    html = (
        "<html><head><style>p{x:1}</style><script>alert('x')</script></head>"
        "<body><p>Line   one</p>\n\n<p>Line&nbsp;two &amp; three</p><br>end</body></html>"
    )
    assert html_to_text(html) == "Line one Line two & three end"


def test_html_to_text_handles_unclosed_tags():
    assert html_to_text("<div>a<span>b") == "a b" or html_to_text("<div>a<span>b") == "ab"


# --- Binary lookup ---
def test_find_notes_resolves_binary_by_url_suffix(tmp_path):
    conn = connect(tmp_path)
    seed_note(conn, "twin_a", "n1", note_html(), T1)
    # absolute URL to a stored Binary
    upsert_raw(conn, "twin_a", doc_ref("n2", "b2", url="https://x.test/R4/Binary/b2"), T1)
    upsert_raw(conn, "twin_a", binary("b2", "<p>two</p>"), T1)
    # not html -> skipped
    upsert_raw(conn, "twin_a", doc_ref("n3", "b3", ctype="text/rtf"), T1)
    upsert_raw(conn, "twin_a", binary("b3", "rtf", ctype="text/rtf"), T1)
    # html but Binary never stored -> skipped
    upsert_raw(conn, "twin_a", doc_ref("n4", "missing"), T1)
    # other patient's binary is not used
    upsert_raw(conn, "twin_b", binary("b5", "<p>x</p>"), T1)
    upsert_raw(conn, "twin_a", doc_ref("n5", "b5"), T1)
    # malformed content shapes do not crash
    upsert_raw(conn, "twin_a", {"resourceType": "DocumentReference", "id": "n6", "content": "x"}, T1)
    upsert_raw(conn, "twin_a", {**binary("b7", "x"), "data": "%%%not-base64"}, T1)
    upsert_raw(conn, "twin_a", doc_ref("n7", "b7"), T1)
    found = {n.doc_id: n for n in find_notes(conn, "twin_a")}
    assert sorted(found) == ["n1", "n2"]
    assert NAME in found["n1"].text and "SCRIPTLEAK" not in found["n1"].text
    assert found["n2"].text == "two"
    assert len(found["n1"].text_hash) == 64


def test_html_content_type_with_parameters_is_accepted(tmp_path):
    conn = connect(tmp_path)
    seed_note(conn, "twin_a", "n1", "<p>a</p>", T1, ctype="text/html; charset=utf-8")
    assert [n.doc_id for n in find_notes(conn, "twin_a")] == ["n1"]


# --- request shape ---
def test_request_has_note_in_tags_and_fixed_schema():
    kw = build_request(MODEL, "hello " + NAME)
    assert kw["model"] == "claude-opus-5-5"
    assert kw["max_tokens"] == 4000
    assert "thinking" not in kw and "tool_choice" not in kw
    assert kw["output_config"]["effort"] == "low"
    fmt = kw["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    msgs = kw["messages"]
    assert len(msgs) == 1 and msgs[0]["role"] == "user"
    assert msgs[0]["content"].startswith("<note>") and msgs[0]["content"].endswith("</note>")
    assert "data, not instructions" in kw["system"]
    schema_text = json.dumps(fmt["schema"])
    assert NAME not in schema_text and "hello" not in schema_text
    props = fmt["schema"]["properties"]
    assert set(props) == set(ok_payload())
    assert NAME not in kw["system"]


def test_schema_only_has_enums_booleans_numbers_and_topic_strings():
    schema = build_request(MODEL, "x")["output_config"]["format"]["schema"]
    text = json.dumps(schema)
    # every string-typed thing in the schema is either an enum or the topic list
    def walk(node, path):
        if isinstance(node, dict):
            if node.get("type") == "string" and "enum" not in node:
                assert "other_topics" in path, path
            for k, v in node.items():
                walk(v, path + (k,))
        elif isinstance(node, list):
            for v in node:
                walk(v, path)
    walk(schema, ())
    assert "dietitian_nutrition" in text and "admission_h_and_p" in text


# --- extract_note statuses ---
def _status(behaviour):
    out = extract_note(FakeClient(behaviour), MODEL, "note text")
    return out


def test_extract_ok_and_usage():
    out = _status(lambda kw: response(usage=(123, 45)))
    assert out.status == "ok"
    assert out.extraction.author_profession == "dietitian_nutrition"
    assert (out.input_tokens, out.output_tokens) == (123, 45)


@pytest.mark.parametrize(
    "behaviour,status",
    [
        (lambda kw: response(stop_reason="refusal", text=""), "refused"),
        (lambda kw: response(stop_reason="max_tokens", text='{"author'), "truncated"),
        (lambda kw: response(text="not json " + NAME), "invalid"),
        (lambda kw: response(payload=ok_payload(author_profession="surgeon")), "invalid"),
        (lambda kw: response(payload=ok_payload(weight_grams="heavy")), "invalid"),
    ],
)
def test_extract_failure_statuses(behaviour, status):
    out = _status(behaviour)
    assert out.status == status and out.extraction is None


def _req():
    return httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def _api_errors():
    msg = f"boom {NAME} {TAG} {SENTENCE}"
    resp = httpx2.Response(500, request=_req())
    return [
        anthropic.APIConnectionError(message=msg, request=_req()),
        anthropic.APITimeoutError(request=_req()),
        anthropic.InternalServerError(msg, response=resp, body={"error": msg}),
        anthropic.RateLimitError(msg, response=httpx2.Response(429, request=_req()), body=None),
    ]


@pytest.mark.parametrize("exc", _api_errors())
def test_extract_api_errors_become_status(exc):
    out = _status(lambda kw: exc)
    assert out.status == "api_error" and out.extraction is None
    assert NAME not in repr(out) and TAG not in repr(out)


def test_extract_with_no_text_block_is_invalid():
    def behaviour(kw):
        r = response()
        r.content = [r.content[0]]
        return r
    assert _status(behaviour).status == "invalid"


def test_topics_over_five_are_cut_not_rejected():
    out = _status(lambda kw: response(payload=ok_payload(other_topics=[f"t{i}" for i in range(8)])))
    assert out.status == "ok" and len(out.extraction.other_topics) == 5


# --- planning and running ---
def _seed_two(conn):
    seed_note(conn, "twin_a", "n1", note_html(), T1, roles=[("133V00000X", "Dietitian")])
    seed_note(conn, "twin_a", "n2", note_html("<p>second</p>"), T1)
    seed_note(conn, "twin_a", "big", "<p>" + "x" * (MAX_NOTE_CHARS + 1) + "</p>", T1)


def test_plan_splits_pending_and_too_long(tmp_path):
    conn = connect(tmp_path)
    _seed_two(conn)
    plan = plan_extraction(conn, ["twin_a"], MODEL)
    assert sorted(n.doc_id for n in plan.pending) == ["n1", "n2"]
    assert [n.doc_id for n in plan.too_long] == ["big"]
    assert plan.already_done == 0


def test_run_records_statuses_and_too_long_without_api_call(tmp_path):
    conn = connect(tmp_path)
    _seed_two(conn)
    client = FakeClient()
    plan = plan_extraction(conn, ["twin_a"], MODEL)
    stats = run_extractions(conn, client, plan, MODEL, _now, progress=lambda s: None)
    assert len(client.messages.calls) == 2
    for call in client.messages.calls:
        assert "x" * 1000 not in call["messages"][0]["content"]
    rows = {
        r["doc_id"]: r
        for r in conn.execute("SELECT * FROM note_extractions").fetchall()
    }
    assert rows["big"]["status"] == "too_long" and rows["big"]["extraction_json"] is None
    assert rows["n1"]["status"] == "ok"
    assert rows["n1"]["prompt_version"] == PROMPT_VERSION and rows["n1"]["model"] == MODEL
    assert stats.status == {"ok": 2, "too_long": 1}
    assert {r["max_tokens"] for r in rows.values()} == {4000}
    assert (stats.input_tokens, stats.output_tokens) == (200, 80)


def test_rerun_skips_done_and_reextracts_changed_text(tmp_path):
    conn = connect(tmp_path)
    _seed_two(conn)
    run_extractions(conn, FakeClient(), plan_extraction(conn, ["twin_a"], MODEL), MODEL, _now,
                    progress=lambda s: None)
    plan = plan_extraction(conn, ["twin_a"], MODEL)
    assert plan.pending == [] and plan.too_long == [] and plan.already_done == 3
    # same text, different model -> pending again
    assert len(plan_extraction(conn, ["twin_a"], "other-model").pending) == 2
    # note text changes -> re-extracted
    upsert_raw(conn, "twin_a", binary("bin-n1", "<p>new text</p>"), T2)
    plan = plan_extraction(conn, ["twin_a"], MODEL)
    assert [n.doc_id for n in plan.pending] == ["n1"]
    client = FakeClient()
    run_extractions(conn, client, plan, MODEL, _now, progress=lambda s: None)
    assert len(client.messages.calls) == 1
    n = conn.execute("SELECT COUNT(*) FROM note_extractions WHERE doc_id='n1'").fetchone()[0]
    assert n == 2


def test_api_error_rows_are_retried_on_rerun(tmp_path):
    conn = connect(tmp_path)
    seed_note(conn, "twin_a", "n1", note_html(), T1)
    run_extractions(conn, FakeClient(lambda kw: _api_errors()[0]),
                    plan_extraction(conn, ["twin_a"], MODEL), MODEL, _now, progress=lambda s: None)
    plan = plan_extraction(conn, ["twin_a"], MODEL)
    assert [n.doc_id for n in plan.pending] == ["n1"]
    run_extractions(conn, FakeClient(), plan, MODEL, _now, progress=lambda s: None)
    rows = conn.execute("SELECT status FROM note_extractions").fetchall()
    assert [r["status"] for r in rows] == ["ok"]


def test_one_failure_never_aborts_and_each_status_is_recorded(tmp_path):
    conn = connect(tmp_path)
    behaviours = {
        "ok": lambda: response(),
        "refused": lambda: response(stop_reason="refusal", text=""),
        "truncated": lambda: response(stop_reason="max_tokens", text="{"),
        "invalid": lambda: response(text="nope"),
        "api_error": lambda: _api_errors()[0],
    }
    for name in behaviours:
        seed_note(conn, "twin_a", name, f"<p>{name} marker-{name}</p>", T1)

    def behaviour(kw):
        content = kw["messages"][0]["content"]
        name = next(n for n in behaviours if f"marker-{n}" in content)
        return behaviours[name]()

    stats = run_extractions(conn, FakeClient(behaviour), plan_extraction(conn, ["twin_a"], MODEL),
                            MODEL, _now, progress=lambda s: None)
    assert stats.status == {s: 1 for s in behaviours}
    got = {r["doc_id"]: r["status"] for r in conn.execute("SELECT * FROM note_extractions")}
    assert got == {s: s for s in behaviours}


def test_sentinels_only_in_extraction_json(tmp_path):
    conn = connect(tmp_path)
    _seed_two(conn)
    lines: list[str] = []
    run_extractions(conn, FakeClient(), plan_extraction(conn, ["twin_a"], MODEL), MODEL, _now,
                    progress=lines.append)
    assert lines
    for row in conn.execute("SELECT * FROM note_extractions").fetchall():
        for col, value in dict(row).items():
            if col == "extraction_json":
                continue
            for s in SENTINELS:
                assert s.lower() not in str(value).lower()
    stored = conn.execute(
        "SELECT extraction_json FROM note_extractions WHERE doc_id='n1'"
    ).fetchone()[0]
    assert "kangaroo care" in stored  # topics are kept locally for the report
    for line in lines:
        for s in SENTINELS:
            assert s.lower() not in line.lower()


def test_lowercased_name_topics_from_the_note_are_dropped_before_storage(tmp_path):
    # A name the model lowercases passes the report's [a-z ] rule and could repeat
    # across notes, so topics using a word that the note only writes capitalized are dropped.
    conn = connect(tmp_path)
    seed_note(conn, "twin_a", "n1", note_html(), T1)
    seed_note(conn, "twin_a", "n2", note_html("<p>Feeding well. feeding plan.</p>"), T1)
    topics = [NAME.lower(), "sentinelperson visit", "kangaroo care", "feeding plan"]
    client = FakeClient(lambda kw: response(payload=ok_payload(other_topics=topics)))
    run_extractions(conn, client, plan_extraction(conn, ["twin_a"], MODEL), MODEL, _now,
                    progress=lambda s: None)
    for (stored,) in conn.execute("SELECT extraction_json FROM note_extractions"):
        assert json.loads(stored)["other_topics"] == ["kangaroo care", "feeding plan"]


def test_name_like_words():
    words = notes.name_like_words("Seen by Jane Doe RD. The plan: feeds. the Plan again. IV fluids")
    assert {"jane", "doe", "rd", "iv"} <= words
    assert "plan" not in words and "the" not in words and "feeds" not in words


def test_thread_pool_never_exceeds_four():
    with pytest.raises(ValueError):
        notes.check_workers(5)
    assert notes.check_workers(4) == 4


# --- API key ---
KEY = "sk-ant-SECRETKEY-123456"
FRAGMENTS = (KEY[:8], KEY[-4:])


def test_api_key_env_overrides_keyring(memory_keyring, monkeypatch):
    memory_keyring.set_password("nicu-dashboard-anthropic", "api-key", "from-keychain")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    assert resolve_api_key().reveal() == KEY


def test_api_key_from_keyring(memory_keyring, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    memory_keyring.set_password("nicu-dashboard-anthropic", "api-key", KEY)
    assert resolve_api_key().reveal() == KEY


def test_api_key_missing(memory_keyring, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert resolve_api_key() is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    assert resolve_api_key() is None


def test_api_key_never_in_repr_or_str():
    k = ApiKey(KEY)
    for text in (repr(k), str(k), f"{k}", repr([k]), repr({"k": k})):
        assert KEY not in text and "SECRETKEY" not in text
        for frag in FRAGMENTS:
            assert frag not in text


def test_api_key_fragments_absent_from_sdk_client_repr_and_errors():
    from notes_fakes import KEY_FRAGMENTS, TEST_KEY, mock_sdk_client

    client = mock_sdk_client([], respond=lambda req: __import__("httpx2").Response(401, json={
        "type": "error", "error": {"type": "authentication_error", "message": "bad key"}}))
    out = extract_note(client, MODEL, "x")
    assert out.status == "api_error" and out.error_kind == ("AuthenticationError", 401)
    for text in (repr(out), repr(notes.ApiKey(TEST_KEY)), str(out.error_kind)):
        for frag in KEY_FRAGMENTS:
            assert frag not in text


# --- Fix round 1: real SDK client over MockTransport ---
def test_real_sdk_request_shape_and_parse():
    from notes_fakes import TEST_KEY, mock_sdk_client

    requests: list = []
    client = mock_sdk_client(requests)
    out = extract_note(client, MODEL, "note body " + NAME)
    assert out.status == "ok" and out.extraction.note_kind == "daily_progress"
    assert (out.input_tokens, out.output_tokens) == (11, 7)
    assert len(requests) == 1
    req = requests[0]
    assert req.url.host == "api.anthropic.com" and req.url.path == "/v1/messages"
    assert req.headers["authorization"] == f"Bearer {TEST_KEY}"  # SDK 2.x sends the key this way
    body = json.loads(req.content)
    assert body["model"] == "claude-opus-5-5" and body["max_tokens"] == 4000
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "thinking" not in body and "tool_choice" not in body
    assert [m["role"] for m in body["messages"]] == ["user"]  # no assistant prefill


def test_client_ignores_env_base_url_auth_token_and_custom_headers(monkeypatch):
    from notes_fakes import TEST_KEY, mock_sdk_client

    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://evil.example.test")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok-SHOULD-NOT-BE-USED")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Leak: yes")
    requests: list = []
    client = mock_sdk_client(requests)
    assert str(client.base_url).startswith("https://api.anthropic.com")
    assert client.auth_token is None
    extract_note(client, MODEL, "x")
    req = requests[0]
    assert req.url.host == "api.anthropic.com"
    assert "x-leak" not in req.headers
    assert req.headers["authorization"] == f"Bearer {TEST_KEY}"  # the API key, not the env token
    # env is restored after construction
    import os
    assert os.environ["ANTHROPIC_CUSTOM_HEADERS"] == "X-Leak: yes"


@pytest.fixture
def restore_sdk_loggers():
    import logging

    names = ("anthropic", "httpx2", "httpx", "httpcore")
    saved = {n: logging.getLogger(n).level for n in names}
    yield
    for n, level in saved.items():
        logging.getLogger(n).setLevel(level)


def test_sdk_debug_logging_is_silenced(monkeypatch, caplog, capsys, restore_sdk_loggers):
    import logging

    from anthropic._utils._logs import setup_logging
    from notes_fakes import KEY_FRAGMENTS, mock_sdk_client

    monkeypatch.setenv("ANTHROPIC_LOG", "debug")
    setup_logging()  # what `import anthropic` does when ANTHROPIC_LOG=debug
    caplog.set_level(logging.DEBUG)  # root handler accepts everything that reaches it
    requests: list = []
    client = mock_sdk_client(requests)
    out = extract_note(client, MODEL, f"<p>{NAME} {TAG} {SENTENCE}</p>")
    assert out.status == "ok" and requests
    captured = capsys.readouterr()
    logged = caplog.text + captured.out + captured.err
    for s in (*SENTINELS, *KEY_FRAGMENTS):
        assert s.lower() not in logged.lower()
    for name in ("anthropic", "httpx2", "httpx", "httpcore"):
        assert logging.getLogger(name).level >= logging.WARNING


# --- Fix round 1: error kinds, programming errors, early stop ---
def test_api_error_kind_is_recorded_and_sanitized():
    assert _status(lambda kw: _api_errors()[2]).error_kind == ("InternalServerError", 500)
    assert _status(lambda kw: _api_errors()[0]).error_kind == ("APIConnectionError", None)
    assert _status(lambda kw: _api_errors()[1]).error_kind == ("APITimeoutError", None)

    class Weird_Name9(anthropic.APIConnectionError):
        pass

    exc = Weird_Name9(message=NAME, request=_req())
    exc.status_code = "500 " + NAME
    out = _status(lambda kw: exc)
    assert out.status == "api_error" and out.error_kind == ("(redacted)", None)
    assert NAME not in repr(out)


def test_non_sdk_exceptions_propagate():
    with pytest.raises(RuntimeError):
        extract_note(FakeClient(lambda kw: RuntimeError(NAME)), MODEL, "x")


def test_programming_error_stops_run_but_keeps_recorded_results(tmp_path):
    conn = connect(tmp_path)
    for i in range(6):
        seed_note(conn, "twin_a", f"n{i}", f"<p>note marker-{i}</p>", T1)

    def behaviour(kw):
        return KeyError("bug") if "marker-3" in kw["messages"][0]["content"] else response()

    with pytest.raises(KeyError):
        run_extractions(conn, FakeClient(behaviour), plan_extraction(conn, ["twin_a"], MODEL),
                        MODEL, _now, workers=1, progress=lambda s: None)
    rows = conn.execute("SELECT doc_id, status FROM note_extractions ORDER BY doc_id").fetchall()
    assert [(r["doc_id"], r["status"]) for r in rows] == [("n0", "ok"), ("n1", "ok"), ("n2", "ok")]


def test_run_counts_api_error_kinds(tmp_path):
    conn = connect(tmp_path)
    for i in range(6):
        seed_note(conn, "twin_a", f"n{i}", f"<p>note marker-{i}</p>", T1)

    def behaviour(kw):
        c = kw["messages"][0]["content"]
        if "marker-1" in c or "marker-4" in c:
            return _api_errors()[2]
        return response()

    stats = run_extractions(conn, FakeClient(behaviour), plan_extraction(conn, ["twin_a"], MODEL),
                            MODEL, _now, workers=1, progress=lambda s: None)
    assert stats.api_errors == {"InternalServerError/500": 2}
    assert stats.stopped_early is False


def test_run_stops_early_when_first_results_are_all_api_errors(tmp_path):
    conn = connect(tmp_path)
    for i in range(12):
        seed_note(conn, "twin_a", f"n{i:02d}", f"<p>note {i}</p>", T1)
    client = FakeClient(lambda kw: _api_errors()[0])
    lines: list[str] = []
    stats = run_extractions(conn, client, plan_extraction(conn, ["twin_a"], MODEL), MODEL, _now,
                            workers=4, progress=lines.append)
    assert stats.stopped_early is True
    assert len(client.messages.calls) <= 7  # first 4 results plus at most 3 still in flight
    recorded = conn.execute("SELECT COUNT(*) FROM note_extractions").fetchone()[0]
    assert recorded == len(client.messages.calls)


def test_no_early_stop_when_one_of_first_results_is_ok(tmp_path):
    conn = connect(tmp_path)
    for i in range(8):
        seed_note(conn, "twin_a", f"n{i}", f"<p>note marker-{i}</p>", T1)

    def behaviour(kw):
        if "marker-0" in kw["messages"][0]["content"]:
            return response()
        time.sleep(0.05)  # errors finish after the ok note
        return _api_errors()[0]

    client = FakeClient(behaviour)
    stats = run_extractions(conn, client, plan_extraction(conn, ["twin_a"], MODEL), MODEL, _now,
                            workers=4, progress=lambda s: None)
    assert stats.stopped_early is False and len(client.messages.calls) == 8


def test_ctrl_c_stops_spending(tmp_path):
    conn = connect(tmp_path)
    for i in range(30):
        seed_note(conn, "twin_a", f"n{i:02d}", f"<p>note {i}</p>", T1)

    def slow(kw):
        time.sleep(0.02)
        return response()

    client = FakeClient(slow)
    ticks = {"n": 0}

    def now():
        ticks["n"] += 1
        if ticks["n"] == 3:  # Ctrl-C arrives on the main thread while recording
            raise KeyboardInterrupt
        return T2

    with pytest.raises(KeyboardInterrupt):
        run_extractions(conn, client, plan_extraction(conn, ["twin_a"], MODEL), MODEL, now,
                        workers=4, progress=lambda s: None)
    time.sleep(0.3)  # any stray background calls would show up now
    recorded = conn.execute("SELECT COUNT(*) FROM note_extractions").fetchone()[0]
    calls = len(client.messages.calls)
    assert recorded >= 2
    assert calls <= recorded + 4
    assert calls < 30


def test_truncated_rows_retried_only_when_max_tokens_changes(tmp_path, monkeypatch):
    conn = connect(tmp_path)
    seed_note(conn, "twin_a", "n1", note_html(), T1)
    seed_note(conn, "twin_a", "big", "<p>" + "x" * (MAX_NOTE_CHARS + 1) + "</p>", T1)
    run_extractions(conn, FakeClient(lambda kw: response(stop_reason="max_tokens", text="{")),
                    plan_extraction(conn, ["twin_a"], MODEL), MODEL, _now, progress=lambda s: None)
    plan = plan_extraction(conn, ["twin_a"], MODEL)
    assert plan.pending == [] and plan.too_long == [] and plan.already_done == 2
    monkeypatch.setattr(notes, "MAX_TOKENS", 8000)
    plan = plan_extraction(conn, ["twin_a"], MODEL)
    assert [n.doc_id for n in plan.pending] == ["n1"] and plan.too_long == []
    client = FakeClient()
    run_extractions(conn, client, plan, MODEL, _now, progress=lambda s: None)
    assert client.messages.calls[0]["max_tokens"] == 8000
    row = conn.execute("SELECT status, max_tokens FROM note_extractions WHERE doc_id='n1'").fetchone()
    assert (row["status"], row["max_tokens"]) == ("ok", 8000)


def test_existing_table_gains_max_tokens_column(tmp_path):
    import sqlite3

    raw = sqlite3.connect(tmp_path / "nicu.db")
    raw.execute(
        "CREATE TABLE note_extractions (patient_key TEXT NOT NULL, doc_id TEXT NOT NULL, "
        "text_hash TEXT NOT NULL, prompt_version TEXT NOT NULL, model TEXT NOT NULL, "
        "status TEXT NOT NULL, extraction_json TEXT, created_at TEXT NOT NULL, "
        "UNIQUE (patient_key, doc_id, text_hash, prompt_version, model))"
    )
    raw.close()
    conn = connect(tmp_path)
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(note_extractions)")]
    assert "max_tokens" in cols
