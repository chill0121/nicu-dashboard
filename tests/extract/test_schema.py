import json
import traceback

import anthropic
import pytest
from pydantic import ValidationError

from nicu.extract import schema
from nicu.extract.schema import (
    OUTPUT_SCHEMA,
    PROMPT_VERSION,
    InvalidFacts,
    NoteFacts,
    parse_facts,
)

from .samples import INJECTION, NAME, NOTE, SENTINELS, payload

FREE_TEXT_FIELDS = {"quote", "idfs_text", "time_text", "period_text"}


def test_prompt_version():
    assert PROMPT_VERSION == "facts-v1"


def test_validates_canned_example():
    facts = NoteFacts.model_validate(payload())
    assert facts.author_role == "physician_neonatology"
    assert facts.feeds[0].volume_ml == 24 and facts.feeds[0].route == "bottle"
    assert facts.brady_events[0].count == 2
    assert [m.kind for m in facts.measurements] == ["weight_g", "head_cm"]
    assert facts.respiratory_support.mode == "nasal_cannula"
    assert facts.events[0].category == "test_planned" and facts.events[0].needs_followup


def test_nullable_values_and_empty_lists():
    facts = NoteFacts.model_validate(
        payload(feeds=[{"volume_ml": None, "duration_min": None, "route": "not_stated",
                        "milk": "not_stated", "idfs_text": None, "quote": "feeding plan unchanged"}],
                brady_events=[], measurements=[], events=[], respiratory_support=None)
    )
    assert facts.feeds[0].volume_ml is None and facts.respiratory_support is None


@pytest.mark.parametrize(
    "override",
    [
        {"author_role": "surgeon"},
        {"feeds": [{**payload()["feeds"][0], "route": "spoon"}]},
        {"feeds": [{**payload()["feeds"][0], "milk": "goat"}]},
        {"brady_events": [{**payload()["brady_events"][0], "stimulation": "vigorous"}]},
        {"measurements": [{"kind": "weight_kg", "value": 1.8, "quote": "Weight today 1,850 g"}]},
        {"respiratory_support": {"mode": "ecmo", "quote": "on nasal cannula 0.5 L"}},
        {"events": [{"category": "party", "needs_followup": False, "quote": "x" * 10}]},
    ],
)
def test_rejects_unknown_enum_value(override):
    with pytest.raises(ValidationError):
        NoteFacts.model_validate(payload(**override))


def test_rejects_extra_fields():
    with pytest.raises(ValidationError):
        NoteFacts.model_validate(payload(patient_name="x"))


def test_role_vocabulary_is_complete():
    roles = set(OUTPUT_SCHEMA["properties"]["author_role"]["enum"])
    assert roles == {
        "physician_neonatology", "physician_other", "nurse", "physical_therapy",
        "occupational_therapy", "speech_therapy", "music_therapy", "developmental_care",
        "lactation", "dietitian", "respiratory_therapy", "social_work", "case_management",
        "pharmacy", "radiology", "other", "unknown",
    }


def _walk(node, path=()):
    yield path, node
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _walk(v, (*path, k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _walk(v, (*path, i))


def test_schema_has_no_max_items_and_no_descriptions():
    text = json.dumps(OUTPUT_SCHEMA)
    assert "maxItems" not in text and "minItems" not in text
    assert "description" not in text


def test_schema_holds_only_fixed_vocabulary():
    text = json.dumps(OUTPUT_SCHEMA)
    for s in SENTINELS:
        assert s not in text
    assert "Twin" not in text and "24 mL" not in text
    # every free-text string in the schema is one of the named quote/text fields
    for path, node in _walk(OUTPUT_SCHEMA):
        if isinstance(node, dict) and node.get("type") == "string" and "enum" not in node:
            names = [p for p in path if isinstance(p, str) and p not in ("properties", "$defs", "anyOf", "items")]
            assert names and names[-1] in FREE_TEXT_FIELDS, path
    # leaf strings are identifiers or pydantic's auto titles of field names (no sentences)
    field_titles = {
        n.replace("_", " ").title()
        for _, node in _walk(OUTPUT_SCHEMA)
        if isinstance(node, dict) and isinstance(node.get("properties"), dict)
        for n in node["properties"]
    }
    for path, node in _walk(OUTPUT_SCHEMA):
        if isinstance(node, str):
            if path and path[-1] == "title":
                assert node in field_titles or " " not in node, node
            else:
                assert " " not in node, node


def test_schema_is_accepted_by_transform_schema():
    assert anthropic.transform_schema(NoteFacts) == OUTPUT_SCHEMA
    assert OUTPUT_SCHEMA["type"] == "object"
    assert set(OUTPUT_SCHEMA["properties"]) == set(payload())


def test_parse_facts_ok():
    assert parse_facts(json.dumps(payload())) == NoteFacts.model_validate(payload())


@pytest.mark.parametrize(
    "body",
    [
        "not json " + NAME,
        json.dumps(payload(author_role=NAME)),
        json.dumps(payload(feeds=[{"quote": INJECTION}])),
        json.dumps({"x": NOTE}),
    ],
)
def test_parse_facts_errors_never_carry_text(body):
    with pytest.raises(InvalidFacts) as info:
        parse_facts(body)
    exc = info.value
    rendered = "".join(traceback.format_exception(exc)) + repr(exc) + str(exc)
    for s in SENTINELS:
        assert s not in rendered
    assert exc.__context__ is None and exc.__cause__ is None


def test_repr_hides_text():
    facts = NoteFacts.model_validate(
        payload(events=[{"category": "other", "needs_followup": False, "quote": f"{NAME} {INJECTION}"}])
    )
    for obj in (facts, facts.events[0], facts.feeds[0], facts.respiratory_support):
        for s in SENTINELS + ("fortified maternal milk", "nasal cannula 0.5"):
            assert s not in repr(obj) and s not in str(obj)
    assert "NoteFacts" in repr(facts)


def test_module_exports():
    assert schema.OUTPUT_SCHEMA is OUTPUT_SCHEMA


def test_m7_parse_facts_is_the_only_parse_path():
    import pathlib

    import nicu.extract as pkg

    assert pkg.parse_facts is parse_facts and pkg.InvalidFacts is InvalidFacts
    assert "parse_facts" in schema.__all__
    pkg_dir = pathlib.Path(pkg.__file__).parent
    forbidden = ("model_validate", "messages.parse", "TypeAdapter", "parse_raw", "parse_obj")
    for path in pkg_dir.glob("*.py"):
        if path.name == "schema.py":
            continue
        text = path.read_text()
        for word in forbidden:
            assert word not in text, f"{path.name} must use parse_facts, not {word}"
    assert "parse_facts" in (schema.__doc__ or "")
