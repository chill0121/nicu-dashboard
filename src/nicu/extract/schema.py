"""Structured-output schema for per-note fact extraction.

Privacy: the generated JSON schema holds field names and fixed vocabularies only (no
docstrings, descriptions or examples), because schemas are cached outside PHI
protections. Model reprs never show free text, and parse errors never carry input.

parse_facts is the only public parse path. Other code must not call
NoteFacts.model_validate / model_validate_json or the SDK's messages.parse, because
pydantic validation errors echo the input (note text). A test enforces this for the
other modules in nicu.extract.
"""

from typing import Literal

import anthropic
from pydantic import BaseModel, ConfigDict, ValidationError

__all__ = [
    "OUTPUT_SCHEMA",
    "PROMPT_VERSION",
    "BradyEvent",
    "Feed",
    "InvalidFacts",
    "NoteEvent",
    "NoteFacts",
    "NoteMeasurement",
    "RespSupport",
    "parse_facts",
]

PROMPT_VERSION = "facts-v1"

AuthorRole = Literal[
    "physician_neonatology",
    "physician_other",
    "nurse",
    "physical_therapy",
    "occupational_therapy",
    "speech_therapy",
    "music_therapy",
    "developmental_care",
    "lactation",
    "dietitian",
    "respiratory_therapy",
    "social_work",
    "case_management",
    "pharmacy",
    "radiology",
    "other",
    "unknown",
]
FeedRoute = Literal["breast", "bottle", "tube", "mixed", "not_stated"]
MilkType = Literal["mother", "donor", "formula", "fortified", "not_stated"]
Stimulation = Literal["none", "tactile", "other", "not_stated"]
MeasurementKind = Literal["weight_g", "length_cm", "head_cm"]
RespMode = Literal[
    "room_air", "nasal_cannula", "high_flow", "cpap", "ventilator", "other", "not_stated"
]
EventCategory = Literal[
    "respiratory_change",
    "infection_workup",
    "antibiotics",
    "medication_change",
    "transfusion",
    "new_diagnosis",
    "procedure",
    "imaging_result",
    "test_planned",
    "family_meeting",
    "discharge_planning",
    "phototherapy",
    "other",
]


class _Fact(BaseModel):
    # No docstrings or descriptions on schema models (see module docstring).
    model_config = ConfigDict(extra="forbid")

    def __repr_args__(self):
        # Free text (quotes, IDFS and time text) never appears in repr/str; lists show counts.
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, str) and name in _FREE_TEXT:
                continue
            if isinstance(value, list):
                yield name, len(value)
            else:
                yield name, value


_FREE_TEXT = {"quote", "idfs_text", "time_text", "period_text"}


class Feed(_Fact):
    volume_ml: float | None
    duration_min: float | None
    route: FeedRoute
    milk: MilkType
    idfs_text: str | None
    quote: str


class BradyEvent(_Fact):
    count: int
    time_text: str | None
    period_text: str | None
    stimulation: Stimulation
    quote: str


class NoteMeasurement(_Fact):
    kind: MeasurementKind
    value: float
    quote: str


class RespSupport(_Fact):
    mode: RespMode
    quote: str


class NoteEvent(_Fact):
    category: EventCategory
    needs_followup: bool
    quote: str


class NoteFacts(_Fact):
    author_role: AuthorRole
    feeds: list[Feed]
    brady_events: list[BradyEvent]
    measurements: list[NoteMeasurement]
    respiratory_support: RespSupport | None
    events: list[NoteEvent]


OUTPUT_SCHEMA = anthropic.transform_schema(NoteFacts)


class InvalidFacts(ValueError):
    """The model output did not match NoteFacts. Carries no input text."""

    def __init__(self):
        super().__init__("model output did not match the facts schema")


def parse_facts(body: str) -> NoteFacts:
    """Validate a JSON response body. Errors are replaced by InvalidFacts with no context."""
    try:
        return NoteFacts.model_validate_json(body)
    except (ValidationError, ValueError, TypeError):
        pass
    raise InvalidFacts()  # raised outside the except block: no chained validation text
