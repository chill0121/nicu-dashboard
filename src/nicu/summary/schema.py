"""Structured-output schema for the daily summary.

Same rules as nicu.extract.schema: the schema sent to the model holds field names only (no
descriptions or docstrings), has no nullable fields (so no anyOf) and requires every field.
Every field here is a required string or list, so no sentinels are needed.

parse_summary is the only public parse path; its error never carries input text, because
pydantic validation errors echo the input.
"""

import anthropic
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

__all__ = [
    "MAX_ITEMS",
    "OUTPUT_SCHEMA",
    "InvalidSummary",
    "SummaryFacts",
    "SummaryItem",
    "parse_summary",
]

MAX_ITEMS = 6


class SummaryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    refs: list[str]

    def __repr_args__(self):
        yield "refs", len(self.refs)  # item text never shows in repr


class SummaryFacts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    whats_new: list[SummaryItem] = []  # default: summaries stored before summary-v3 have none
    progress: list[SummaryItem]
    concerns: list[SummaryItem]
    goals: list[SummaryItem]
    questions_for_team: list[SummaryItem]

    @field_validator("*")
    @classmethod
    def _cap(cls, items: list[SummaryItem]) -> list[SummaryItem]:
        return items[:MAX_ITEMS]  # the prompt asks for at most 6; extras are cut, not an error

    def __repr_args__(self):
        for name in type(self).model_fields:
            yield name, len(getattr(self, name))


def _clean(node):
    """Every object requires all its properties; titles and descriptions go."""
    if isinstance(node, dict):
        if isinstance(node.get("properties"), dict):
            node["required"] = list(node["properties"])
            for prop in node["properties"].values():
                prop.pop("description", None)
        node.pop("description", None)
        node.pop("default", None)
        for value in node.values():
            _clean(value)
    elif isinstance(node, list):
        for value in node:
            _clean(value)
    return node


OUTPUT_SCHEMA = _clean(anthropic.transform_schema(SummaryFacts))


class InvalidSummary(ValueError):
    """The model output did not match SummaryFacts. Carries no input text."""

    def __init__(self):
        super().__init__("model output did not match the summary schema")


def parse_summary(body: str) -> SummaryFacts:
    try:
        return SummaryFacts.model_validate_json(body)
    except (ValidationError, ValueError, TypeError):
        pass
    raise InvalidSummary()  # outside the except block: no chained validation text
