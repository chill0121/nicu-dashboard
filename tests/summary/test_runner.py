import json
from datetime import timedelta
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from nicu.config import SummaryConfig
from nicu.summary import store
from nicu.summary.runner import MAX_ATTEMPTS, summarize_patient

from .helpers import NOW, TZ, add_note, add_weight, make_db

KEY = "a"
SECRET = "Sentinel note text 42"


def cfg(max_usd=1.0):
    return SimpleNamespace(timezone=TZ, summary=SummaryConfig(
        model="claude-sonnet-5-5", max_usd_per_run=max_usd, recent_days=3))


def body(progress=None):
    items = progress if progress is not None else [
        {"text": "Weight 1,250 g.", "refs": ["wt:2026-12-10"]}]
    return json.dumps({"progress": items, "concerns": [], "goals": [], "questions_for_team": []})


class FakeClient:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.requests = []
        self.messages = self

    def create(self, **kw):
        self.requests.append(kw)
        out = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(out, BaseException):
            raise out
        return out


def reply(text=None, stop="end_turn", tin=1000, tout=200):
    content = [SimpleNamespace(type="text", text=text if text is not None else body())]
    return SimpleNamespace(stop_reason=stop, content=content,
                           usage=SimpleNamespace(input_tokens=tin, output_tokens=tout))


@pytest.fixture
def conn(tmp_path):
    c = make_db(tmp_path)
    add_weight(c, KEY, "2026-12-10T10:00:00+00:00", 1250)
    add_note(c, KEY, "n1", "2026-12-10T16:00:00+00:00", SECRET)
    return c


def test_ok_stores_guarded_facts_only(conn):
    text = body([{"text": "Weight 1,250 g.", "refs": ["wt:2026-12-10"]},
                 {"text": "Weight 52 g.", "refs": ["wt:2026-12-10"]},
                 {"text": "No refs.", "refs": []}])
    client = FakeClient(reply(text))
    res = summarize_patient(conn, client, cfg(), KEY, NOW)
    assert res.status == "ok" and res.drops["number_not_in_source"] == 1 and res.drops["no_refs"] == 1
    assert res.tokens == (1000, 200) and res.usd == pytest.approx(0.002 + 0.002)
    got = store.latest(conn, KEY)
    assert [i.text for i in got.facts.progress] == ["Weight 1,250 g."]
    assert got.through_note_at == "2026-12-10T16:00:00+00:00"
    assert got.row.prompt_version == "summary-v3.1" and got.attempts == 1
    assert "52" not in conn.execute("SELECT summary_json FROM summaries").fetchone()[0]


def test_request_has_note_text_and_no_forbidden_fields(conn):
    client = FakeClient(reply())
    summarize_patient(conn, client, cfg(), KEY, NOW)
    req = client.requests[0]
    assert SECRET in req["messages"][0]["content"] and "thinking" not in req


def test_skip_when_row_for_today_exists_unless_force(conn):
    client = FakeClient(reply())
    assert summarize_patient(conn, client, cfg(), KEY, NOW).status == "ok"
    assert summarize_patient(conn, client, cfg(), KEY, NOW).status == "skipped_exists"
    assert len(client.requests) == 1
    assert summarize_patient(conn, client, cfg(), KEY, NOW, force=True).status == "ok"
    assert len(client.requests) == 2
    assert store.today_row(conn, KEY, "2026-12-10").attempts == 2


def test_skip_when_no_newer_note_unless_force(conn):
    client = FakeClient(reply())
    summarize_patient(conn, client, cfg(), KEY, NOW)
    tomorrow = NOW + timedelta(days=1)
    assert summarize_patient(conn, client, cfg(), KEY, tomorrow).status == "skipped_no_new_notes"
    assert len(client.requests) == 1
    assert summarize_patient(conn, client, cfg(), KEY, tomorrow, force=True).status == "ok"
    add_note(conn, KEY, "n2", "2026-12-11T09:00:00+00:00", "newer")
    later = NOW + timedelta(days=2)
    assert summarize_patient(conn, client, cfg(), KEY, later).status == "ok"


def test_no_notes_at_all_skips(tmp_path):
    c = make_db(tmp_path)
    client = FakeClient(reply())
    assert summarize_patient(c, client, cfg(), KEY, NOW).status == "skipped_no_new_notes"
    assert client.requests == []


def test_budget_stops_before_the_call(conn):
    client = FakeClient(reply())
    res = summarize_patient(conn, client, cfg(max_usd=0.0001), KEY, NOW)
    assert res.status == "budget_stop" and client.requests == []
    assert store.today_row(conn, KEY, "2026-12-10") is None


def test_budget_counts_spend_already_made_this_run(conn):
    client = FakeClient(reply())
    res = summarize_patient(conn, client, cfg(max_usd=1.0), KEY, NOW, spent_usd=0.999999)
    assert res.status == "budget_stop" and client.requests == []


@pytest.mark.parametrize("stop,status", [("refusal", "refused"), ("max_tokens", "truncated")])
def test_refusal_and_truncation_keep_old_summary(conn, stop, status):
    add_note(conn, KEY, "n0", "2026-12-09T10:00:00+00:00", "older")
    old = summarize_patient(conn, FakeClient(reply(body([]))), cfg(), KEY, NOW - timedelta(days=1))
    assert old.status == "invalid"
    old = summarize_patient(
        conn, FakeClient(reply(body([{"text": "Fine.", "refs": ["note:n0"]}]))),
        cfg(), KEY, NOW - timedelta(days=1))
    assert old.status == "ok"
    res = summarize_patient(conn, FakeClient(reply(stop=stop)), cfg(), KEY, NOW)
    assert res.status == status
    assert store.today_row(conn, KEY, "2026-12-10").status == status
    assert store.latest(conn, KEY).local_date == "2026-12-09"


def test_invalid_json_and_all_dropped_are_invalid(conn):
    assert summarize_patient(conn, FakeClient(reply("not json")), cfg(), KEY, NOW).status == "invalid"
    bad = body([{"text": "Weight 52 g.", "refs": ["wt:2026-12-10"]}])
    res = summarize_patient(conn, FakeClient(reply(bad)), cfg(), KEY, NOW)
    assert res.status == "invalid" and store.latest(conn, KEY) is None
    assert store.today_row(conn, KEY, "2026-12-10").attempts == 2


def test_no_text_block_is_invalid(conn):
    r = SimpleNamespace(stop_reason="end_turn", content=[], usage=None)
    assert summarize_patient(conn, FakeClient(r), cfg(), KEY, NOW).status == "invalid"


def test_api_error_stores_status_not_text(conn):
    exc = anthropic.APIConnectionError(
        message=f"boom {SECRET}", request=httpx.Request("POST", "https://x.test"))
    res = summarize_patient(conn, FakeClient(exc), cfg(), KEY, NOW)
    assert res.status == "api_error" and res.usd == 0.0
    dump = repr(conn.execute("SELECT * FROM summaries").fetchall()[0]
                and [tuple(r) for r in conn.execute("SELECT * FROM summaries")])
    assert SECRET not in dump and "boom" not in dump and repr(res).count(SECRET) == 0


def test_unexpected_exception_is_api_error_without_text(conn):
    res = summarize_patient(conn, FakeClient(RuntimeError(SECRET)), cfg(), KEY, NOW)
    assert res.status == "api_error" and SECRET not in repr(res)


def test_keyboard_interrupt_propagates_and_stores_nothing(conn):
    with pytest.raises(KeyboardInterrupt):
        summarize_patient(conn, FakeClient(KeyboardInterrupt()), cfg(), KEY, NOW)
    assert store.today_row(conn, KEY, "2026-12-10") is None


def test_retry_cap_three_attempts_per_day(conn):
    client = FakeClient(reply("not json"))
    statuses = [summarize_patient(conn, client, cfg(), KEY, NOW).status for _ in range(5)]
    assert statuses == ["invalid"] * MAX_ATTEMPTS + ["skipped_exists"] * 2
    assert len(client.requests) == MAX_ATTEMPTS
    forced = summarize_patient(conn, client, cfg(), KEY, NOW, force=True)
    assert forced.status == "skipped_exists" and len(client.requests) == MAX_ATTEMPTS


def test_retry_after_failure_can_succeed_and_counts_attempts(conn):
    client = FakeClient(reply("not json"), reply())
    assert summarize_patient(conn, client, cfg(), KEY, NOW).status == "invalid"
    assert summarize_patient(conn, client, cfg(), KEY, NOW).status == "ok"
    assert store.today_row(conn, KEY, "2026-12-10").attempts == 2


def test_failed_forced_run_does_not_overwrite_todays_ok_row(conn):
    summarize_patient(conn, FakeClient(reply()), cfg(), KEY, NOW)
    res = summarize_patient(conn, FakeClient(reply(stop="refusal")), cfg(), KEY, NOW, force=True)
    assert res.status == "refused"
    assert store.today_row(conn, KEY, "2026-12-10").status == "ok"


def test_other_patient_unaffected(conn):
    add_note(conn, "b", "nb", "2026-12-10T16:00:00+00:00", "b note")
    summarize_patient(conn, FakeClient(reply()), cfg(), KEY, NOW)
    assert store.today_row(conn, "b", "2026-12-10") is None
