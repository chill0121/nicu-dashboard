"""Structured-output schema for per-note fact extraction.

Privacy: the generated JSON schema holds field names and fixed vocabularies only (no
docstrings, descriptions or examples), because schemas are cached outside PHI
protections. Model reprs never show free text, and parse errors never carry input.

OUTPUT_SCHEMA requires every field (the model must always answer each one) and carries
no descriptions. The pydantic models give the fields added in facts-v2 defaults
(brady_status "not_mentioned", empty lists, None, count_stated True) so parsing stays
lenient; the defaults are stripped from the schema sent to the model.

The schema sent to the model has no nullable fields (the API rejects it as a too-large
grammar): "not stated" is -1 for a number and "" for text, and a nullable object is an
object with an empty quote. The models turn those sentinels back into None on parse.

parse_facts is the only public parse path. Other code must not call
NoteFacts.model_validate / model_validate_json or the SDK's messages.parse, because
pydantic validation errors echo the input (note text). A test enforces this for the
other modules in nicu.extract.
"""

from typing import Literal

import anthropic
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

__all__ = [
    "OUTPUT_SCHEMA",
    "PROMPT_VERSION",
    "BradyEvent",
    "Caffeine",
    "Crib",
    "Feed",
    "FeedingOrder",
    "IdfsScore",
    "Intake",
    "InvalidFacts",
    "NoteEvent",
    "NoteFacts",
    "NoteMeasurement",
    "OralTotal",
    "RespSupport",
    "parse_facts",
]

PROMPT_VERSION = "facts-v4"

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
OrderMilk = Literal["mother", "donor", "mixed", "formula", "not_stated"]
Fortifier = Literal["none", "hmf", "other", "not_stated"]
BradyStatus = Literal["events", "none_reported", "not_mentioned"]
BradyKind = Literal["current", "past", "standing"]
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
Topic = Literal[
    "eye_exam",
    "head_ultrasound",
    "hearing_screen",
    "newborn_screen",
    "car_seat",
    "heart_screen",
    "immunization",
    "blood_test",
    "imaging",
    "consult",
    "clinic_visit",
    "lactation",
    "meeting",
    "other",
]
OralPeriod = Literal["24h", "shift", "not_stated"]
CribType = Literal["open_crib", "isolette", "radiant_warmer", "not_stated"]
CaffeineStatus = Literal["on", "stopped", "not_stated"]


class _Fact(BaseModel):
    # No docstrings or descriptions on schema models (see module docstring).
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _sentinels_to_none(cls, data):
        if not isinstance(data, dict):
            return data
        out = dict(data)
        for name, field in cls.model_fields.items():
            if name not in out or type(None) not in getattr(field.annotation, "__args__", ()):
                continue
            value = out[name]
            if isinstance(value, bool):
                continue
            if value == "" or (isinstance(value, int | float) and value < 0) or isinstance(value, dict) and value.get("quote") == "":
                out[name] = None
        return out

    def __repr_args__(self):
        # Free text (quotes, time and date text) never appears in repr/str; lists show counts.
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, str) and name in _FREE_TEXT:
                continue
            if isinstance(value, list):
                yield name, len(value)
            else:
                yield name, value


_FREE_TEXT = {"quote", "time_text", "period_text", "event_date_text", "brady_none_quote",
              "due_text", "date_text"}


class Feed(_Fact):
    quote: str
    volume_ml: float | None
    duration_min: float | None
    route: FeedRoute
    milk: MilkType


class IdfsScore(_Fact):
    quote: str
    readiness: int | None
    quality: int | None


class FeedingOrder(_Fact):
    quote: str
    cal_per_oz: float | None
    milk: OrderMilk
    fortifier: Fortifier
    route: FeedRoute
    volume_ml_per_feed: float | None
    duration_min: float | None
    ml_per_kg_day: float | None
    interval_hours: float | None


class Intake(_Fact):
    quote: str
    total_ml_24h: float | None
    ml_per_kg_24h: float | None


class BradyEvent(_Fact):
    quote: str
    count: int | None
    count_stated: bool = True
    time_text: str | None
    event_date_text: str | None = None
    period_text: str | None
    stimulation: Stimulation
    kind: BradyKind = "current"


class NoteMeasurement(_Fact):
    quote: str
    kind: MeasurementKind
    value: float


class RespSupport(_Fact):
    quote: str
    mode: RespMode


class NoteEvent(_Fact):
    quote: str
    category: EventCategory
    due_text: str | None = None
    needs_followup: bool
    topic: Topic | None = None  # None: read before facts-v4; the model must name one


class OralTotal(_Fact):
    quote: str
    volume_ml: float | None
    percent: float | None
    period: OralPeriod


class Crib(_Fact):
    quote: str
    type: CribType


class Caffeine(_Fact):
    quote: str
    date_text: str | None
    status: CaffeineStatus


class NoteFacts(_Fact):
    author_role: AuthorRole
    feeds: list[Feed]
    idfs: list[IdfsScore] = []
    feeding_order: FeedingOrder | None = None
    intakes: list[Intake] = []
    brady_status: BradyStatus = "not_mentioned"
    brady_none_quote: str | None = None
    brady_events: list[BradyEvent]
    measurements: list[NoteMeasurement]
    respiratory_support: RespSupport | None
    events: list[NoteEvent]
    oral_total: OralTotal | None = None
    crib: Crib | None = None
    caffeine: Caffeine | None = None


def _all_required(node):
    """Every object requires all its properties; pydantic's default descriptions go."""
    if isinstance(node, dict):
        if isinstance(node.get("properties"), dict):
            node["required"] = list(node["properties"])
            for prop in node["properties"].values():
                prop.pop("description", None)
        for value in node.values():
            _all_required(value)
    elif isinstance(node, list):
        for value in node:
            _all_required(value)
    return node


def _denull(node):
    """Drop the null branch of every nullable field (see the module docstring)."""
    if isinstance(node, dict):
        branch = node.get("anyOf")
        if isinstance(branch, list) and len(branch) == 2:
            rest = [b for b in branch if b != {"type": "null"}]
            if len(rest) == 1:
                del node["anyOf"]
                node.update(rest[0])
        for value in node.values():
            _denull(value)
    elif isinstance(node, list):
        for value in node:
            _denull(value)
    return node


OUTPUT_SCHEMA = _all_required(_denull(anthropic.transform_schema(NoteFacts)))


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
