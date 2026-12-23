"""Extraction test set: scorer, answer keys, and the run with a fake client. No network."""

import json

import pytest
from notes_fakes import FakeClient, response

from nicu import cli
from nicu.config import AiConfig
from nicu.evals import extract_run
from nicu.evals.extract_cases import CASES
from nicu.evals.extract_score import Case, Ev, answer_key, score_case
from nicu.extract.prompt import SYSTEM_PROMPT
from nicu.extract.quotes import guard_details
from nicu.extract.schema import NoteFacts

TEXT = ("Weight today 1,900 g. Weight yesterday 1,870 g. Eye exam booked for 11/24. "
        "Head ultrasound 11/8 was normal.")
CASE = Case(
    "sample", "weight and one follow-up", TEXT,
    {"measurements": [{"kind": "weight_g", "value": 1900, "quote": "Weight today 1,900 g"}],
     "events": [Ev("Eye exam booked for 11/24", "eye exam", ("test_planned", "procedure"), True),
                Ev("Head ultrasound 11/8 was normal", "head ultrasound", ("imaging_result",), False)]},
)


def outcomes(case, facts):
    return sorted((c.field, c.outcome) for c in score_case(case, facts))


def test_the_answer_key_scores_full_marks():
    assert {o for _, o in outcomes(CASE, answer_key(CASE))} == {"correct"}


def test_empty_answer_misses_every_expected_item():
    empty = answer_key(Case("e", "", "", {}))
    assert outcomes(CASE, empty) == [("brady_status", "correct"), ("events", "missed"),
                                     ("events", "missed"), ("measurements", "missed")]


def edit(case, **changes):
    return NoteFacts(**{**answer_key(case).model_dump(), **changes})


def test_wrong_value_is_wrong_once_and_says_what_was_got():
    facts = edit(CASE, measurements=[{"kind": "weight_g", "value": 1870, "quote": "q"}])
    (c,) = [c for c in score_case(CASE, facts) if c.field == "measurements"]
    assert c.outcome == "wrong" and "1900" in c.detail and "1870" in c.detail


def test_unexpected_item_is_extra():
    m = {"kind": "weight_g", "quote": "q"}
    facts = edit(CASE, measurements=[{**m, "value": 1870}, {**m, "value": 1900}])
    got = [o for f, o in outcomes(CASE, facts) if f == "measurements"]
    assert got == ["correct", "extra"]


def test_completed_result_flagged_as_followup_is_wrong():
    ev = [{"category": "test_planned", "needs_followup": True, "quote": "Eye exam booked for 11/24"},
          {"category": "imaging_result", "needs_followup": True,
           "quote": "Head ultrasound 11/8 was normal"}]
    got = [o for f, o in outcomes(CASE, edit(CASE, events=ev)) if f == "events"]
    assert sorted(got) == ["correct", "wrong"]


def test_unlisted_event_counts_only_when_flagged_for_followup():
    base = answer_key(CASE).model_dump()["events"]
    other = {"category": "other", "quote": "Weight yesterday 1,870 g"}
    plain = edit(CASE, events=[*base, {**other, "needs_followup": False}])
    flagged = edit(CASE, events=[*base, {**other, "needs_followup": True}])
    assert "extra" not in {o for _, o in outcomes(CASE, plain)}
    assert ("events", "extra") in outcomes(CASE, flagged)


def test_only_the_listed_keys_of_an_item_are_scored():
    case = Case("f", "", "Took 20 mL by bottle.",
                {"feeds": [{"volume_ml": 20, "route": "bottle", "quote": "Took 20 mL by bottle"}]})
    feeds = answer_key(case).model_dump()["feeds"]
    assert outcomes(case, edit(case, feeds=[{**feeds[0], "milk": "mother"}]))[-1][1] == "correct"


# --- the set itself ------------------------------------------------------------------
def test_set_size_split_and_ids():
    assert len(CASES) >= 40 and len({c.id for c in CASES}) == len(CASES)
    held = [c for c in CASES if c.split == "holdout"]
    assert {c.split for c in CASES} == {"tune", "holdout"} and 10 <= len(held) <= 14


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_every_answer_key_survives_the_real_guard(case):
    key = answer_key(case)
    result = guard_details(key, case.text)
    bad = [c for c in score_case(case, result.facts) if c.outcome != "correct"]
    assert bad == [] and not any(result.drops.values())


def test_no_case_is_copied_from_the_prompt_examples():
    for case in CASES:
        for item in case.quotes():
            assert len(item) < 30 or item not in SYSTEM_PROMPT, case.id


# --- running it ----------------------------------------------------------------------
def answers(kw):
    sent = kw["messages"][0]["content"]
    case = next(c for c in CASES if extract_run.sent_text(c.text) == sent)
    return response(payload=answer_key(case).model_dump(), usage=(5000, 400))


def test_run_scores_saves_and_rescores_for_free(tmp_path):
    client = FakeClient(answers)
    path = extract_run.run(client, "claude-sonnet-5-5", CASES, runs=2, max_usd=5.0, out_dir=tmp_path)
    saved = json.loads(path.read_text())
    assert len(saved["answers"]) == 2 * len(CASES)
    report = extract_run.format_report(saved, CASES)
    assert "wrong 0" in report and "missed 0" in report and "extra 0" in report
    assert "held out" in report and "$" in report


def test_failed_call_counts_as_all_missed(tmp_path):
    client = FakeClient(lambda kw: response(stop_reason="refusal", usage=(10, 0)))
    path = extract_run.run(client, "claude-sonnet-5-5", CASES[:2], runs=1, max_usd=5.0, out_dir=tmp_path)
    report = extract_run.format_report(json.loads(path.read_text()), CASES)
    assert "refused=2" in report and "correct 0" in report


def test_cli_estimates_without_yes_and_never_loads_the_real_config(monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("must not be called")

    monkeypatch.setattr(cli, "load_config", boom)
    monkeypatch.setattr(cli.notes, "resolve_api_key", boom)
    assert cli.main(["eval-extract"]) == 0
    out = capsys.readouterr().out
    assert "estimated cost: $" in out and "--yes" in out


def test_cli_uses_the_pipeline_model_and_refuses_a_cap_below_the_estimate(monkeypatch, capsys):
    monkeypatch.setattr(cli.notes, "resolve_api_key", lambda: pytest.fail("no call may be made"))
    assert cli.main(["eval-extract"]) == 0
    assert AiConfig().model in capsys.readouterr().out
    assert cli.main(["eval-extract", "--yes", "--max-usd", "0.05"]) == 2
    assert "above the cap" in capsys.readouterr().out


def test_unsent_notes_make_the_score_partial(tmp_path):
    path = extract_run.run(FakeClient(answers), "claude-sonnet-5-5", CASES, runs=1, max_usd=0.2,
                           out_dir=tmp_path)
    assert "PARTIAL" in extract_run.format_report(json.loads(path.read_text()), CASES)


def test_holdout_failures_are_counted_but_not_detailed():
    held = next(c for c in CASES if c.split == "holdout")
    saved = {"model": "m", "prompt_version": "p", "usd": 0.0, "runs": 1, "status": {"ok": 1},
             "answers": [{"case": held.id, "run": 1, "raw": None}]}
    report = extract_run.format_report(saved, CASES)
    assert held.id not in report
    assert held.id in extract_run.format_report(saved, CASES, show_holdout=True)


# --- facts-v4 fields -----------------------------------------------------------------
V4 = Case("v4", "", "Brady at 01:10, self-resolved. Hearing screen scheduled for 11/24.",
          {"brady_status": "events",
           "brady_events": [{"time_text": "01:10", "kind": "current", "quote": "Brady at 01:10, self-resolved"}],
           "events": [Ev("Hearing screen scheduled for 11/24", "hearing screen", ("test_planned",), True,
                         due="11/24", topic="hearing_screen")]})


def test_kind_and_followup_details_are_scored_apart_from_the_item():
    good = answer_key(V4).model_dump()
    assert ("brady_kind", "correct") in outcomes(V4, NoteFacts(**good))
    assert ("followup_details", "correct") in outcomes(V4, NoteFacts(**good))
    good["brady_events"][0]["kind"] = "standing"
    good["events"][0]["due_text"] = None
    got = outcomes(V4, NoteFacts(**good))
    assert ("brady_events", "correct") in got and ("events", "correct") in got
    assert ("brady_kind", "wrong") in got and ("followup_details", "wrong") in got


def test_unasked_crib_caffeine_or_oral_total_is_extra():
    facts = edit(V4, crib={"quote": "q", "type": "isolette"})
    assert ("crib", "extra") in outcomes(V4, facts)
