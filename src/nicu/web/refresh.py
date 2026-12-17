"""Background refresh: one sync-and-extract run at a time, started from the web page."""

import argparse
import contextlib
import io
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from nicu.config import Config
from nicu.web.auth import Identity

log = logging.getLogger(__name__)

EXIT_LOCKED = 3  # another run holds the sync lock (cli._cmd_pipeline)
StartResult = Literal["started", "running", "cooldown"]


@dataclass(frozen=True)
class RefreshStatus:
    state: str  # "idle" | "running" | "failed"
    started_at: datetime | None
    finished_at: datetime | None
    last_success_at: datetime | None
    exit_code: int | None
    started_by_name: str | None
    next_allowed_at: datetime | None = None


class RefreshRunner:
    """Runs `run` in one background thread. State lives in memory only."""

    def __init__(
        self,
        run: Callable[[], int],
        clock: Callable[[], datetime],
        cooldown_s: int,
    ) -> None:
        self._run = run
        self._clock = clock
        self._cooldown = timedelta(seconds=cooldown_s)
        self._lock = threading.Lock()
        self._running = False
        self._failed = False
        self._started_at: datetime | None = None
        self._finished_at: datetime | None = None
        self._last_success_at: datetime | None = None
        self._exit_code: int | None = None
        self._by: str | None = None
        self._thread: threading.Thread | None = None

    def start(self, identity: Identity) -> StartResult:
        with self._lock:
            if self._running:
                return "running"
            now = self._clock()
            if self._started_at is not None and now - self._started_at < self._cooldown:
                return "cooldown"
            self._running = True
            self._failed = False
            self._started_at = now
            self._finished_at = None
            self._exit_code = None
            self._by = identity.name
            self._thread = threading.Thread(target=self._work, daemon=True)
            self._thread.start()
        return "started"

    def _work(self) -> None:
        code: int | None = None
        try:
            code = self._run()
        except Exception as exc:  # noqa: BLE001 - class name only, never the text
            log.error("refresh run raised %s", type(exc).__name__)
            code = 1
        finally:
            with self._lock:
                now = self._clock()
                self._exit_code = code
                self._finished_at = now
                if code == 0:
                    self._last_success_at = now
                self._failed = code not in (0, EXIT_LOCKED)
                self._running = False

    def join(self, timeout: float | None = None) -> None:
        """Wait for the background thread (tests)."""
        t = self._thread
        if t is not None:
            t.join(timeout)

    def status(self) -> RefreshStatus:
        with self._lock:
            state = "running" if self._running else "failed" if self._failed else "idle"
            nxt = self._started_at + self._cooldown if self._started_at is not None else None
            return RefreshStatus(
                state,
                self._started_at,
                self._finished_at,
                self._last_success_at,
                self._exit_code,
                self._by,
                nxt,
            )


def default_run(cfg: Config) -> Callable[[], int]:
    """The same work as `nicu pipeline --yes`; its printed output is discarded."""

    def run() -> int:
        from nicu import cli  # late: avoids an import cycle and real work at import

        args = argparse.Namespace(yes=True, skip_sync=False, skip_extract=False, max_notes=None)
        with contextlib.redirect_stdout(io.StringIO()):
            return cli._cmd_pipeline(cfg, args)

    return run


def default_summary_run(
    cfg: Config,
    client_factory: Callable[[], object | None] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> Callable[[str], int]:
    """Regenerate one patient's summary (force), like `nicu summarize --yes --patient KEY`.

    Exit codes follow the CLI: 0 done or nothing to do, 1 failed, 2 refused (debug logging
    or no key), 3 another sync or pipeline holds the lock. `client_factory` builds the API
    client (None: no key); tests pass a fake, the default resolves the key as the CLI does.
    Nothing is printed; no summary or exception text leaves this function.
    """

    def real_client():
        from nicu.tools import notes

        key = notes.resolve_api_key()
        return None if key is None else notes.make_anthropic_client(key)

    factory = client_factory or real_client
    now_fn = clock or utcnow

    def run(patient_key: str) -> int:
        from nicu.locking import AlreadyRunning, file_lock
        from nicu.pipeline import LOCK_NAME
        from nicu.store.db import connect
        from nicu.summary.inputs import build_inputs
        from nicu.summary.runner import skip_reason, summarize_patient
        from nicu.tools import notes

        if notes.sdk_debug_logging_requested():
            return 2
        try:
            with file_lock(cfg.data_dir / LOCK_NAME):
                conn = connect(cfg.data_dir)
                try:
                    now = now_fn()
                    inputs = build_inputs(
                        conn, patient_key, cfg.timezone, now, cfg.summary.recent_days
                    )
                    client = None
                    if skip_reason(conn, cfg, patient_key, now, inputs, True) is None:
                        client = factory()
                        if client is None:
                            return 2
                    res = summarize_patient(
                        conn, client, cfg, patient_key, now, force=True
                    )
                finally:
                    conn.close()
        except AlreadyRunning:
            return EXIT_LOCKED
        return 0 if res.status == "ok" or res.status.startswith("skipped") else 1

    return run


def utcnow() -> datetime:
    return datetime.now(UTC)
