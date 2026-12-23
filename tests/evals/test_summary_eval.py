"""The summary test set and its runner: no network, invented stays."""

import json

import pytest

from nicu import cli
from nicu.evals import summary_run
from nicu.evals.summary_cases import CASES
from nicu.summary.prompt import build_request
from nicu.summary.schema import SummaryFacts
from tests.summary.test_runner import FakeClient, reply

GOOD = {
    "whats_new": [
        {"text": "Calories went from 24 to 22 because the weight gain was faster than the goal.",
         "refs": ["note:m2"]},
        {"text": "Weight is now 2,075 g.", "refs": ["wt:2031-05-11"]}],
    "progress": [{"text": "Breathing room air.", "refs": ["note:m2"]}],
    "concerns": [], "goals": [], "questions_for_team": []}


def case(id):
    return next(c for c in CASES if c.id == id)


def test_cases_are_well_formed():
    assert len({c.id for c in CASES}) == len(CASES) >= 6
    for c in CASES:
        assert c.inputs.new_refs and len(c.checks) >= 2
        assert all(k.section == "any" or k.section in SummaryFacts.model_fields for k in c.checks)
        assert "status=\"new\"" in build_request("m", c.inputs)["messages"][0]["content"]


def test_a_good_answer_passes_and_a_bad_one_names_the_check():
    assert summary_run.score_case(case("change_with_reason"), GOOD)[0] == []
    bad = {**GOOD, "whats_new": [{"text": "Breathing room air.", "refs": ["note:m2"]}]}
    failed = summary_run.score_case(case("change_with_reason"), bad)[0]
    assert len(failed) == 4 and any("not news" in f for f in failed)


def test_scoring_sees_what_the_guard_leaves():
    raw = {**{k: [] for k in GOOD}, "goals": [{"text": "Home around May 24.", "refs": ["note:adm"]}]}
    failed, drops, _ = summary_run.score_case(case("old_discharge_estimate"), raw)
    assert drops == {"not_current": 1} and not any("current plan is not" in f for f in failed)


def test_run_saves_answers_within_the_cap(tmp_path):
    client = FakeClient(reply(json.dumps(GOOD)))
    path = summary_run.run(client, "claude-sonnet-5-6", "medium", CASES, runs=1, max_usd=5, out_dir=tmp_path)
    saved = json.loads(path.read_text())
    assert len(saved["answers"]) == len(CASES) and client.requests[0]["output_config"]["effort"] == "medium"
    assert "PARTIAL" not in summary_run.format_report(saved, CASES)
    capped = summary_run.run(client, "claude-sonnet-5-6", "low", CASES, runs=1, max_usd=0.0001, out_dir=tmp_path)
    assert "PARTIAL: 0 of" in summary_run.format_report(json.loads(capped.read_text()), CASES)


def test_cli_only_estimates_without_yes(capsys, monkeypatch):
    monkeypatch.setattr(cli.notes, "resolve_api_key", lambda: pytest.fail("no key needed"))
    assert cli.main(["eval-summary"]) == 0
    out = capsys.readouterr().out
    assert "estimated cost" in out and "--yes" in out
    assert cli.main(["eval-summary", "--yes", "--max-usd", "0.001"]) == 2
