"""One pipeline run: sync, normalize, extract pending notes, rebuild fact tables.

Order (under the same lock as `nicu sync`): sync every patient; then, for each patient
whose sync result is ok (every patient with skip_sync), rebuild_normalized; extraction
of the pending notes of those patients; rebuild_fact_tables for each of them. The caps
(cfg.ai.max_notes_per_run, optionally lowered by max_notes, and cfg.ai.max_usd_per_run)
are per run, so extraction is one call over every processed patient's pending notes,
interleaved newest first per patient so a capped run covers both twins.

Failure semantics: a patient whose sync result is not ok, or whose normalize step
raises, is left alone: its normalized and fact tables keep their previous rows. The
rebuilds are single transactions, so a failure inside one changes nothing; if only the
fact rebuild fails, the normalized tables are new and the fact tables are the previous
ones ("facts failed"; the next run repairs it).

Extraction: the client is built (client_factory) only when there is something to send
and skip_extract is false, so a run with nothing pending, or skip_extract, makes no API
call and needs no key. A factory or extraction error is reduced to its class name; the
results stored before it are still rebuilt into the fact tables. KeyboardInterrupt
propagates (pass `stats` to keep the counts and spend).

Privacy: nothing here prints; the result holds counts, fixed statuses and class names.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from itertools import chain, zip_longest

import httpx

from nicu.ai.client import error_kind
from nicu.config import Config
from nicu.extract.facts import rebuild_fact_tables
from nicu.extract.runner import (
    ExtractionStats,
    PendingNote,
    estimate_usd,
    pending_notes,
    run_extraction,
)
from nicu.locking import file_lock
from nicu.normalize import rebuild_normalized
from nicu.secrets import TokenStore
from nicu.sync import run_sync

LOCK_NAME = "sync.lock"  # shared with `nicu sync`
UPDATED = "updated"


@dataclass
class PipelineResult:
    sync_run_id: int | None
    normalized: dict[str, dict[str, int]]
    extraction: ExtractionStats | None
    derived_counts: dict[str, int]
    # patient key -> "updated", "sync <status>", "failed <ClassName>" (normalize failed:
    # everything kept) or "facts failed <ClassName>" (normalized tables updated, fact
    # tables kept)
    patients: dict[str, str] = field(default_factory=dict)
    pending: int = 0  # pending notes of processed patients, before the cap
    to_send: int = 0  # after the note cap
    estimate_usd: float = 0.0  # typical cost of to_send (display only)
    extraction_error: str | None = None  # class name only


def _class_name(exc: BaseException) -> str:
    return error_kind(exc)[0]


def _interleave(groups: list[list[PendingNote]]) -> list[PendingNote]:
    return [n for n in chain.from_iterable(zip_longest(*groups)) if n is not None]


def note_limit(cfg: Config, max_notes: int | None) -> int:
    cap = cfg.ai.max_notes_per_run
    return cap if max_notes is None else max(0, min(max_notes, cap))


def run_pipeline(
    cfg: Config,
    conn: sqlite3.Connection,
    *,
    store: TokenStore,
    http: httpx.Client,
    client_factory: Callable[[], object],
    now: Callable[[], datetime],
    skip_sync: bool = False,
    skip_extract: bool = False,
    max_notes: int | None = None,
    stats: ExtractionStats | None = None,
    progress: Callable[[str], None] | None = None,
) -> PipelineResult:
    """Raises nicu.locking.AlreadyRunning when a sync or pipeline holds the lock."""
    with file_lock(cfg.data_dir / LOCK_NAME):
        return _run(cfg, conn, store, http, client_factory, now, skip_sync, skip_extract,
                    max_notes, stats, progress)


def _run(cfg, conn, store, http, client_factory, now, skip_sync, skip_extract, max_notes,
         stats, progress) -> PipelineResult:
    result = PipelineResult(None, {}, None, {})
    keys = [p.key for p in cfg.patients]
    if skip_sync:
        active = list(keys)
    else:
        result.sync_run_id = run_sync(cfg, conn, store, http, "pipeline", now)
        statuses = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT patient_key, status FROM sync_patient_results WHERE run_id=?",
                (result.sync_run_id,),
            )
        }
        active = []
        for key in keys:
            status = statuses.get(key, "missing")
            if status == "ok":
                active.append(key)
            else:
                result.patients[key] = f"sync {status}"

    for key in list(active):
        try:
            result.normalized[key] = rebuild_normalized(conn, key)
        except Exception as exc:  # noqa: BLE001 - class name only; tables unchanged
            result.patients[key] = f"failed {_class_name(exc)}"
            active.remove(key)

    model = cfg.ai.model
    pending = _interleave([pending_notes(conn, key, model) for key in active])
    batch = pending[: note_limit(cfg, max_notes)]
    result.pending, result.to_send = len(pending), len(batch)
    result.estimate_usd = estimate_usd(batch, model)
    if batch and not skip_extract:
        result.extraction = stats if stats is not None else ExtractionStats()
        try:
            client = client_factory()
            run_extraction(
                conn, client, model, batch,
                workers=cfg.ai.max_workers,
                max_usd=cfg.ai.max_usd_per_run,
                now=now,
                progress=progress,
                stats=result.extraction,
            )  # fmt: skip
        except Exception as exc:  # noqa: BLE001 - class name only; stored results are kept
            result.extraction_error = _class_name(exc)

    totals: dict[str, int] = {}
    for key in active:
        try:
            counts = rebuild_fact_tables(conn, key)
        except Exception as exc:  # noqa: BLE001 - class name only; fact tables unchanged
            result.patients[key] = f"facts failed {_class_name(exc)}"
            continue
        for name, n in counts.items():
            totals[name] = totals.get(name, 0) + n
        result.patients[key] = UPDATED
    result.derived_counts = totals
    result.patients = {k: result.patients[k] for k in keys if k in result.patients}
    return result
