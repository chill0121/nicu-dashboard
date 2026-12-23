import json

import pytest

from nicu.summary.schema import (
    OUTPUT_SCHEMA,
    InvalidSummary,
    SummaryFacts,
    parse_summary,
)

GOOD = {
    "progress": [{"text": "Gaining weight.", "refs": ["wt:2026-12-09"]}],
    "concerns": [], "goals": [], "questions_for_team": [],
}


def test_schema_has_no_anyof_or_null_and_requires_everything():
    dumped = json.dumps(OUTPUT_SCHEMA)
    assert "anyOf" not in dumped and "null" not in dumped
    assert set(OUTPUT_SCHEMA["required"]) == {"whats_new", "progress", "concerns", "goals", "questions_for_team"}


def test_parse_valid():
    facts = parse_summary(json.dumps(GOOD))
    assert isinstance(facts, SummaryFacts)
    assert facts.progress[0].refs == ["wt:2026-12-09"]


def test_more_than_six_items_are_cut_to_six():
    body = dict(GOOD, concerns=[{"text": f"t{i}", "refs": []} for i in range(9)])
    assert len(parse_summary(json.dumps(body)).concerns) == 6


@pytest.mark.parametrize("make", [
    lambda s: '{"progress": "' + s + '"}',
    lambda s: "not json " + s,
    lambda s: json.dumps(dict(GOOD, extra=s)),
    lambda s: json.dumps(dict(GOOD, progress=[{"text": s, "refs": "x"}])),
])
def test_invalid_error_carries_no_body(make):
    with pytest.raises(InvalidSummary) as e:
        parse_summary(make("SENTINEL-BODY"))
    assert "SENTINEL-BODY" not in str(e.value) and "SENTINEL-BODY" not in repr(e.value)
    assert e.value.__cause__ is None and e.value.__context__ is None


def test_repr_hides_text():
    assert "Gaining" not in repr(parse_summary(json.dumps(GOOD)))
