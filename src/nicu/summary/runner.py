"""Generate, guard and store one patient's daily summary (spec section 11.2).

One synchronous call per patient. Before the call the estimated cost (input at the model's
rate plus ASSUMED_OUTPUT_TOKENS of output) is reserved against `max_usd_per_run` together
with `spent_usd` (what earlier patients of the same run already cost); a call that would
pass the cap is not made and nothing is stored (status budget_stop).

Skips: today's row is ok (unless `force`), or failed with MAX_ATTEMPTS attempts (the cap
holds even with `force`); no note is newer than the newest ok row's through_note_at
(unless `force`). Only guarded facts are stored; a failed call stores its status, tokens,
cost and attempts, so the previous ok row stays `latest`. A failed forced call never
replaces today's ok row. When the guard drops every item the result is `invalid`, so an
empty summary never replaces a good one. Ctrl-C propagates before anything is stored.

Privacy: no summary text, note text, model output or exception text is stored, logged or
returned; an API error is reduced to a status. Nothing is printed here.
"""

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from math import ceil
from zoneinfo import ZoneInfo

import anthropic

from nicu.extract.runner import _usage, cost_usd
from nicu.summary import guard, store
from nicu.summary.inputs import SummaryInputs, build_inputs
from nicu.summary.prompt import PROMPT_VERSION, SYSTEM_PROMPT, build_request
from nicu.summary.schema import OUTPUT_SCHEMA, InvalidSummary, parse_summary
from nicu.summary.store import SummaryRow

__all__ = ["ASSUMED_OUTPUT_TOKENS", "MAX_ATTEMPTS", "SummaryResult", "estimate", "skip_reason",
           "summarize_patient"]

MAX_ATTEMPTS = 3
ASSUMED_OUTPUT_TOKENS = 2000
_FIXED_CHARS = len(SYSTEM_PROMPT) + len(json.dumps(OUTPUT_SCHEMA))


@dataclass(frozen=True)
class SummaryResult:
    status: str
    usd: float = 0.0
    drops: dict[str, int] = field(default_factory=lambda: dict.fromkeys(guard.REASONS, 0))
    tokens: tuple[int, int] = (0, 0)  # (input, output)


def _utc(now: datetime) -> datetime:
    return now.astimezone(UTC) if now.tzinfo else now.replace(tzinfo=UTC)


def _instant(ts: str | None) -> datetime | None:
    try:
        dt = datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _local_date(cfg, now: datetime) -> str:
    return _utc(now).astimezone(ZoneInfo(cfg.timezone)).date().isoformat()


def estimate(model: str, inputs: SummaryInputs) -> tuple[int, float]:
    """(input tokens, dollars) reserved for one call."""
    tokens = inputs.est_tokens + ceil(_FIXED_CHARS / 4)
    return tokens, cost_usd(model, tokens, ASSUMED_OUTPUT_TOKENS)


def skip_reason(conn, cfg, key: str, now: datetime, inputs: SummaryInputs,
                force: bool = False) -> str | None:
    today = store.today_row(conn, key, _local_date(cfg, now))
    if today is not None:
        attempts = today.attempts or 1
        if attempts >= MAX_ATTEMPTS or (today.status == "ok" and not force):
            return "skipped_exists"
    if not force:
        last = store.latest(conn, key)
        newest = _instant(inputs.through_note_at)
        if newest is None:
            return "skipped_no_new_notes"
        seen = _instant(last.through_note_at) if last else None
        if seen is not None and newest <= seen:
            return "skipped_no_new_notes"
    elif inputs.through_note_at is None:
        return "skipped_no_new_notes"
    return None


def _call(client, model: str, inputs: SummaryInputs, effort: str = "low"):
    """(status, facts, input_tokens, output_tokens); an exception becomes api_error."""
    try:
        resp = client.messages.create(**build_request(model, inputs, effort=effort))
    except (KeyboardInterrupt, SystemExit):
        raise
    except anthropic.APIError:
        return "api_error", None, 0, 0
    except Exception:  # noqa: BLE001 - class and text are dropped on purpose
        return "api_error", None, 0, 0
    tin, tout = _usage(resp)
    stop = getattr(resp, "stop_reason", None)
    if stop == "refusal":
        return "refused", None, tin, tout
    if stop == "max_tokens":
        return "truncated", None, tin, tout
    if stop == "schema_enforcement_failed":  # models after 5.5: the output broke the schema
        return "invalid", None, tin, tout
    body = next(
        (b.text for b in getattr(resp, "content", None) or []
         if getattr(b, "type", None) == "text" and isinstance(getattr(b, "text", None), str)),
        None,
    )
    if body is None:
        return "invalid", None, tin, tout
    try:
        return "ok", parse_summary(body), tin, tout
    except InvalidSummary:
        return "invalid", None, tin, tout


def summarize_patient(
    conn: sqlite3.Connection, client, cfg, key: str, now: datetime, *,
    force: bool = False, spent_usd: float = 0.0,
) -> SummaryResult:
    now = _utc(now)
    model = cfg.summary.model
    last = store.previous(conn, key, _local_date(cfg, now))
    since = _instant(last[1]) if last else None
    inputs = build_inputs(conn, key, cfg.timezone, now, cfg.summary.recent_days, since)
    reason = skip_reason(conn, cfg, key, now, inputs, force)
    if reason is not None:
        return SummaryResult(reason)
    _, est = estimate(model, inputs)
    if spent_usd + est > cfg.summary.max_usd_per_run:
        return SummaryResult("budget_stop")

    status, facts, tin, tout = _call(client, model, inputs)
    usd = cost_usd(model, tin, tout)
    drops = dict.fromkeys(guard.REASONS, 0)
    payload = None
    if facts is not None:
        facts, drops = guard.apply(facts, inputs)
        if any(getattr(facts, name) for name in type(facts).model_fields):
            payload = facts.model_dump_json()
        else:
            status = "invalid"  # nothing survived: keep the previous summary
    day = _local_date(cfg, now)
    today = store.today_row(conn, key, day)
    if status != "ok" and today is not None and today.status == "ok":
        return SummaryResult(status, usd, drops, (tin, tout))  # keep today's good row
    attempts = (today.attempts or 1) + 1 if today is not None else 1
    store.save(conn, SummaryRow(
        patient_key=key, local_date=day, model=model, prompt_version=PROMPT_VERSION,
        status=status, summary_json=payload,
        through_note_at=inputs.through_note_at if status == "ok" else None,
        input_tokens=tin, output_tokens=tout, usd=usd, created_at=now.isoformat(),
        attempts=attempts, since_at=inputs.since,
        drops_json=json.dumps({k: v for k, v in drops.items() if v}) if facts is not None else None,
    ))
    return SummaryResult(status, usd, drops, (tin, tout))
