"""Per-note fact extraction runner (spec section 10.3).

Design follows the notes explorer (nicu.tools.notes) without importing it: a sliding
window of at most `workers` API calls and every database write on the calling thread.

Early stop: when `workers` results in a row are transient API errors (connection,
timeout, 429 or 5xx) nothing more is sent and the rest count as `not_sent`. Note-specific
errors (other 4xx) never count, so one bad note cannot starve older notes. A 401 or 403
(key or account refused, never transient) stops the run at once: stats.auth_failed.

Retries across runs: truncated, invalid and api_error rows are re-sent on later runs
until note_facts.attempts reaches MAX_ATTEMPTS (see pending_notes); then they are final.

Ctrl-C (or any exception): nothing new is sent, every call that was made is waited for
and recorded, and the exception is re-raised with `stats.interrupted` set (pass `stats=`
to keep the spend). Each call is registered in a slot before it is submitted and the
worker stores its own result, so an interrupt between submit and bookkeeping, or between
taking a result and storing it, cannot lose a paid result. The remaining window (after
the row commits, before the slot is cleared) can only re-store the same row (upsert).

Budget: before each call the runner reserves its worst-case cost (input estimated from
the escaped text actually sent, output at MAX_TOKENS) and sends it only if actual spend
of finished calls plus the reservations of calls in flight stays within `max_usd`
(exactly equal is allowed). So actual spend never passes `max_usd`, up to the
chars/4 input-token estimate. Notes not sent count as `budget_stop`; they get no
note_facts row, so they stay pending for the next run.

Privacy: nothing here prints, logs, stores or raises note text, quotes, model output or
error text. note_facts.facts_json holds only guard-approved facts, raw_json the parsed
facts before the guard (local only, for `nicu reguard`) and guard_json the guard's drop
counts under GUARD_KEYS plus the reason counts (rows with facts only); failures store a
status, tokens and cost. API errors are reduced to a class name and HTTP status, kept
in the returned stats only.
"""

import json
import math
import sqlite3
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime

import anthropic

from nicu.ai.client import error_kind
from nicu.extract.prompt import MAX_TOKENS, SYSTEM_PROMPT, build_request
from nicu.extract.quotes import (
    DUPLICATES,
    LIST_FIELDS,
    SINGLE_FIELDS,
    STATUS,
    UNGROUNDED,
    GuardResult,
    guard_details,
)
from nicu.extract.schema import (
    OUTPUT_SCHEMA,
    PROMPT_VERSION,
    InvalidFacts,
    NoteFacts,
    parse_facts,
)

MAX_NOTE_CHARS = 60_000
MAX_WORKERS = 8  # config allows ai.max_workers up to 8
STATUSES = ("ok", "refused", "truncated", "invalid", "api_error", "too_long", "budget_stop")
# Rows with these statuses are final for (doc_version, prompt, model). RETRY_STATUSES are
# re-sent on later runs until the row has MAX_ATTEMPTS calls (note_facts.attempts, NULL on
# rows written before the column existed counts as 1), then they are final too. A new
# doc_version or PROMPT_VERSION (or model) is a new row, so its attempts start again.
FINAL_STATUSES = ("ok", "refused", "too_long")
RETRY_STATUSES = ("truncated", "invalid", "api_error")
MAX_ATTEMPTS = 3
# HTTP statuses that end the run at once: the key or account is refused, never transient.
AUTH_STATUSES = (401, 403)
# Guard drop counts, fixed keys only. Unexpected keys from the guard go to "other".
GUARD_KEYS = (*LIST_FIELDS, *SINGLE_FIELDS, STATUS, UNGROUNDED, DUPLICATES, "other")

# USD per million tokens (input, output).
PRICES = {
    "claude-sonnet-5-6": (2.0, 10.0),
    "claude-opus-5-6": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-opus-5-5": (4.0, 20.0),
}
UNKNOWN_MODEL_PRICE = (4.0, 20.0)  # priced as the dearest model, so the cap stays safe
ASSUMED_OUTPUT_TOKENS = 1000  # for the up-front estimate shown to the user
_FIXED_CHARS = len(SYSTEM_PROMPT) + len(json.dumps(OUTPUT_SCHEMA))


def price_per_mtok(model: str) -> tuple[float, float]:
    for name, price in PRICES.items():
        if model == name or model.startswith(name + "-"):
            return price
    return UNKNOWN_MODEL_PRICE


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    p_in, p_out = price_per_mtok(model)
    return input_tokens * p_in / 1e6 + output_tokens * p_out / 1e6


@dataclass(frozen=True)
class PendingNote:
    patient_key: str
    doc_id: str
    doc_version: str
    text: str = field(repr=False)

    def __repr__(self) -> str:
        return f"PendingNote(chars={len(self.text)})"


def _input_tokens(note: PendingNote, model: str) -> int:
    sent = build_request(model, note.text)["messages"][0]["content"]  # escaped, in <note> tags
    return (_FIXED_CHARS + len(sent)) // 4 + 1


def reserve_usd(note: PendingNote, model: str) -> float:
    """Worst-case cost of one call: estimated input plus MAX_TOKENS output."""
    return cost_usd(model, _input_tokens(note, model), MAX_TOKENS)


def estimate_usd(notes: Sequence[PendingNote], model: str) -> float:
    """Typical cost of sending `notes` (too-long notes are never sent), for display."""
    return sum(
        cost_usd(model, _input_tokens(n, model), ASSUMED_OUTPUT_TOKENS)
        for n in notes
        if len(n.text) <= MAX_NOTE_CHARS
    )


def pending_notes(conn: sqlite3.Connection, patient_key: str, model: str) -> list[PendingNote]:
    """Notes with content and no final note_facts row for this version, prompt and model.

    Newest first, so a capped run extracts the most recent notes. Rows with status
    truncated, invalid or api_error are retried until they have MAX_ATTEMPTS attempts.
    """
    marks = ",".join("?" * len(FINAL_STATUSES))
    retry = ",".join("?" * len(RETRY_STATUSES))
    cur = conn.execute(
        "SELECT n.doc_id, n.doc_version, n.text FROM notes n WHERE n.patient_key=?"
        " AND n.status='ok' AND n.text IS NOT NULL AND n.text != '' AND n.doc_version IS NOT NULL"
        " AND NOT EXISTS (SELECT 1 FROM note_facts f WHERE f.patient_key=n.patient_key"
        " AND f.doc_id=n.doc_id AND f.doc_version=n.doc_version AND f.prompt_version=?"
        f" AND f.model=? AND (f.status IN ({marks})"
        f" OR (f.status IN ({retry}) AND coalesce(f.attempts, 1) >= ?)))"
        " ORDER BY n.written_at IS NULL, n.written_at DESC, n.doc_id",
        (patient_key, PROMPT_VERSION, model, *FINAL_STATUSES, *RETRY_STATUSES, MAX_ATTEMPTS),
    )
    return [PendingNote(patient_key, r[0], r[1], r[2]) for r in cur.fetchall()]


# --- one API call ----------------------------------------------------------------
@dataclass
class Outcome:
    status: str
    facts: NoteFacts | None = field(default=None, repr=False)
    input_tokens: int = 0
    output_tokens: int = 0
    error_kind: tuple[str, int | None] | None = None  # sanitized (class name, HTTP status)


def _usage(resp) -> tuple[int, int]:
    usage = getattr(resp, "usage", None)
    values = []
    for name in ("input_tokens", "output_tokens"):
        v = getattr(usage, name, 0)
        values.append(v if type(v) is int and v >= 0 else 0)
    return values[0], values[1]


def extract_one(client, model: str, text: str) -> Outcome:
    """SDK errors become api_error with a sanitized kind; anything else propagates."""
    try:
        resp = client.messages.create(**build_request(model, text))
    except anthropic.APIError as exc:
        return Outcome("api_error", error_kind=error_kind(exc))
    tokens = _usage(resp)
    stop = getattr(resp, "stop_reason", None)
    if stop == "refusal":
        return Outcome("refused", None, *tokens)
    if stop == "max_tokens":
        return Outcome("truncated", None, *tokens)
    if stop == "schema_enforcement_failed":  # models after 5.5: the output broke the schema
        return Outcome("invalid", None, *tokens)
    body = next(
        (
            b.text
            for b in getattr(resp, "content", None) or []
            if getattr(b, "type", None) == "text" and isinstance(getattr(b, "text", None), str)
        ),
        None,
    )
    if body is None:
        return Outcome("invalid", None, *tokens)
    try:
        facts = parse_facts(body)
    except InvalidFacts:
        return Outcome("invalid", None, *tokens)
    return Outcome("ok", facts, *tokens)


# --- recording ---------------------------------------------------------------------
def _fixed_drops(drops: dict[str, int]) -> dict[str, int]:
    """Guard drop counts under GUARD_KEYS only; unexpected keys go to "other"."""
    fixed = _guard_counts()
    for key, n in drops.items():
        fixed[key if key in fixed else "other"] += n
    return fixed


def guard_json(result: GuardResult) -> str:
    """note_facts.guard_json: drop counts under GUARD_KEYS plus the reason counts."""
    return json.dumps({**_fixed_drops(result.drops), **result.reason_payload()})


def _record(
    conn, note: PendingNote, model: str, out: Outcome, usd: float, at: datetime,
    guard: GuardResult | None = None, raw: str | None = None,
) -> None:
    payload = out.facts.model_dump_json() if out.facts is not None else None
    counts = None
    if out.facts is not None:
        counts = guard_json(guard) if guard is not None else json.dumps(_fixed_drops({}))
    raw = raw if out.facts is not None else None
    with conn:
        conn.execute(
            "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model,"
            " status, facts_json, input_tokens, output_tokens, usd, created_at, guard_json,"
            " raw_json, attempts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1)"
            " ON CONFLICT (patient_key, doc_id, doc_version, prompt_version, model) DO UPDATE SET"
            " status=excluded.status, facts_json=excluded.facts_json,"
            " input_tokens=excluded.input_tokens, output_tokens=excluded.output_tokens,"
            " usd=excluded.usd, created_at=excluded.created_at, guard_json=excluded.guard_json,"
            " raw_json=excluded.raw_json, attempts=coalesce(note_facts.attempts, 1) + 1",
            (note.patient_key, note.doc_id, note.doc_version, PROMPT_VERSION, model, out.status,
             payload, out.input_tokens, out.output_tokens, usd, at.isoformat(), counts, raw),
        )


def _guard_counts() -> dict[str, int]:
    return dict.fromkeys(GUARD_KEYS, 0)


@dataclass
class ExtractionStats:
    """Counts only: statuses, tokens, cost, sanitized error kinds and guard drops."""

    status: Counter = field(default_factory=Counter)
    input_tokens: int = 0
    output_tokens: int = 0
    usd: float = 0.0
    api_errors: Counter = field(default_factory=Counter)  # "ClassName/status" -> n
    guard_drops: dict[str, int] = field(default_factory=_guard_counts)
    stopped_early: bool = False  # `workers` transient API errors in a row
    not_sent: int = 0  # notes left unsent by the early stop
    budget_stopped: bool = False  # the next reservation would have passed max_usd
    interrupted: bool = False  # the run ended with an exception (Ctrl-C or a bug)
    auth_failed: int | None = None  # 401 or 403: the run stopped at once


def check_workers(n: int) -> int:
    if type(n) is not int or not 1 <= n <= MAX_WORKERS:
        raise ValueError(f"workers must be between 1 and {MAX_WORKERS}")
    return n


def check_max_usd(value: float) -> float:
    is_number = isinstance(value, int | float) and not isinstance(value, bool)
    if not (is_number and math.isfinite(value) and value > 0):
        raise ValueError("max_usd must be a finite positive number")
    return float(value)


def _transient(kind: tuple[str, int | None] | None) -> bool:
    if kind is None:
        return False
    code = kind[1]
    return code is None or code == 429 or code >= 500


def run_extraction(
    conn: sqlite3.Connection,
    client,
    model: str,
    notes: Sequence[PendingNote],
    *,
    workers: int = 4,
    max_usd: float,
    now: Callable[[], datetime] | datetime,
    progress: Callable[[str], None] | None = None,
    stats: ExtractionStats | None = None,
) -> ExtractionStats:
    """Extract facts for `notes`, at most `workers` calls in flight, within `max_usd`.

    `now` is a clock function or a fixed datetime (used for created_at). `progress`
    receives count-only lines. `stats`, when given, is filled in place, so a caller
    still has the counts and spend when an exception is re-raised.
    """
    workers = check_workers(workers)
    max_usd = check_max_usd(max_usd)
    clock = now if callable(now) else (lambda: now)
    say = progress or (lambda line: None)
    stats = stats if stats is not None else ExtractionStats()
    sendable = [n for n in notes if len(n.text) <= MAX_NOTE_CHARS]
    total = len(sendable)
    queue = iter(sendable)
    slots: dict[int, tuple[PendingNote, float]] = {}  # submitted, not yet recorded
    results: dict[int, Outcome] = {}  # written by worker threads
    futures: dict = {}  # future -> slot
    state = {"next": 0, "streak": 0, "done": 0}
    pool = ThreadPoolExecutor(max_workers=workers)

    def task(slot: int, text: str) -> None:
        results[slot] = extract_one(client, model, text)

    def submit_next() -> None:
        if stats.stopped_early or stats.budget_stopped or stats.auth_failed is not None:
            return
        note = next(queue, None)
        if note is None:
            return
        est = reserve_usd(note, model)
        committed = stats.usd + sum(e for _, e in slots.values())
        if committed + est > max_usd:
            stats.budget_stopped = True
            stats.status["budget_stop"] += 1 + sum(1 for _ in queue)  # this note and the rest
            return
        slot = state["next"]
        state["next"] += 1
        slots[slot] = (note, est)  # registered before the call can start
        futures[pool.submit(task, slot, note.text)] = slot

    def record(slot: int) -> None:
        note, _est = slots[slot]
        out = results[slot]
        facts, drops, guard, raw = out.facts, {}, None, None
        if facts is not None:
            raw = facts.model_dump_json()  # pre-guard, for offline re-guarding
            guard = guard_details(facts, note.text)
            facts, drops = guard.facts, guard.drops
        stored = Outcome(out.status, facts, out.input_tokens, out.output_tokens, out.error_kind)
        usd = cost_usd(model, out.input_tokens, out.output_tokens)
        _record(conn, note, model, stored, usd, clock(), guard, raw)
        del slots[slot]
        for key, n in _fixed_drops(drops).items():
            stats.guard_drops[key] += n
        stats.status[out.status] += 1
        stats.input_tokens += out.input_tokens
        stats.output_tokens += out.output_tokens
        stats.usd += usd
        if out.error_kind is not None:
            name, code = out.error_kind
            stats.api_errors[f"{name}/{code if code is not None else '-'}"] += 1
        if out.error_kind is not None and out.error_kind[1] in AUTH_STATUSES:
            stats.auth_failed = stats.auth_failed or out.error_kind[1]
        state["streak"] = state["streak"] + 1 if _transient(out.error_kind) else 0
        if state["streak"] >= workers:
            stats.stopped_early = True
        state["done"] += 1
        done = state["done"]
        if done % 10 == 0 or done == total:
            ok = stats.status["ok"]
            say(f"progress: {done}/{total} sent, ok={ok} failed={done - ok}")

    try:
        for note in notes:
            if len(note.text) > MAX_NOTE_CHARS:
                _record(conn, note, model, Outcome("too_long"), 0.0, clock())
                stats.status["too_long"] += 1
        for _ in range(workers):
            submit_next()
        while futures:
            finished, _ = wait(futures, return_when=FIRST_COMPLETED)
            for fut in finished:
                slot = futures.pop(fut)
                fut.result()  # a programming error in the call propagates
                record(slot)
                submit_next()
        if stats.stopped_early or stats.auth_failed is not None:
            stats.not_sent += sum(1 for _ in queue)
    except BaseException:
        stats.interrupted = True
        pool.shutdown(wait=True, cancel_futures=True)  # queued calls are never made
        for slot in sorted(slots):
            if slot in results:  # the call was made: store it
                try:
                    record(slot)
                except Exception:  # noqa: BLE001, S112 - never log (could hold note text); first error wins
                    continue
        raise
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if stats.auth_failed is not None:
        say(f"progress: authentication failed (HTTP {stats.auth_failed}), "
            f"{stats.not_sent} notes not sent")
    elif stats.stopped_early:
        say(f"progress: stopped early after API errors, {stats.not_sent} notes not sent")
    if stats.budget_stopped:
        say(f"progress: cost cap reached, {stats.status['budget_stop']} notes not sent")
    return stats
