"""Command line entry point. Output never contains tokens, ids or error text."""

import argparse
import dataclasses
import json
import re
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from nicu.ai.client import error_kind
from nicu.config import (
    DEFAULT_DATA_DIR,
    AiConfig,
    Config,
    ConfigError,
    SummaryConfig,
    load_config,
)
from nicu.extract.reguard import reguard
from nicu.extract.runner import STATUSES, ExtractionStats
from nicu.fhir.client_auth import SigningKeyStore, generate_signing_key, jwks_document
from nicu.fhir.oauth import LoginError, run_local_login
from nicu.locking import AlreadyRunning, file_lock
from nicu.pipeline import LOCK_NAME, PipelineResult, run_pipeline
from nicu.schedule import (
    NOTICE_NO_KEY,
    needs_login,
    notes_waiting,
    pipeline_is_fresh,
    rotate_own_log,
    set_notice,
    summary_due,
    summary_should_wait,
)
from nicu.secrets import TokenStore
from nicu.store.db import connect, connect_readonly
from nicu.sync import run_sync
from nicu.synthetic.generator import TIMEZONE
from nicu.tools import brady_trace, derived_report, notes
from nicu.tools.changes import build_changes, format_changes
from nicu.tools.notes_report import build_notes_report, format_notes_report
from nicu.tools.probe import build_probe, format_probe
from nicu.tools.shape import shape_dump


def _now() -> datetime:
    return datetime.now(UTC)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nicu")
    sub = parser.add_subparsers(dest="command", required=True)
    auth = sub.add_parser("auth", help="log in to MyChart for one patient")
    auth.add_argument("patient_key")
    sync = sub.add_parser("sync", help="pull everything for every patient")
    sync.add_argument(
        "--full-binaries", action="store_true", help="re-download every note's content"
    )
    wipe = sub.add_parser("wipe", help="delete the local database and tokens")
    wipe.add_argument("--yes", action="store_true")
    probe = sub.add_parser("probe", help="counts-only status report")
    changes = sub.add_parser("changes", help="paths-only report of what changed between versions")
    shape = sub.add_parser("shape-dump", help="redacted JSON structure of stored data")
    keygen = sub.add_parser("keygen", help="create the confidential-client signing key")
    keygen.add_argument("--force", action="store_true", help="replace an existing key")
    keygen.add_argument(
        "--export", action="store_true", help="rewrite the JWKS from the stored key"
    )
    keygen.add_argument("--out", type=Path, default=Path("docs/jwks.json"))
    ckey = sub.add_parser("context-key", help="store the Google Routes key in the Keychain")
    ckey_sub = ckey.add_subparsers(dest="context_key_command", required=True)
    ckey_sub.add_parser("set", help="read the key from stdin without echo")
    explore = sub.add_parser(
        "explore-notes", help="extract note facts with the Claude API; prints counts only"
    )
    explore.add_argument("--limit", type=int, default=None)
    explore.add_argument("--model", default=notes.MODEL)
    explore.add_argument("--yes", action="store_true", help="send the notes (default: estimate)")
    explore.add_argument("--patient", default=None)
    ev = sub.add_parser(
        "eval-extract", help="score note extraction on invented notes (never the real data)"
    )
    ev.add_argument("--yes", action="store_true", help="make the paid calls (default: estimate)")
    ev.add_argument("--model", default=AiConfig().model)
    ev.add_argument("--runs", type=int, default=1, choices=range(1, 6), metavar="1-5")
    ev.add_argument("--max-usd", type=float, default=1.0)
    ev.add_argument("--rescore", type=Path, default=None, help="score a saved answers file, free")
    ev.add_argument("--show-holdout", action="store_true")
    es = sub.add_parser("eval-summary", help="score the daily summary on invented stays")
    es.add_argument("--yes", action="store_true", help="make the paid calls (default: estimate)")
    es.add_argument("--model", default=SummaryConfig().model)
    es.add_argument("--effort", default="low", choices=("low", "medium", "high"))
    es.add_argument("--runs", type=int, default=1, choices=range(1, 6), metavar="1-5")
    es.add_argument("--max-usd", type=float, default=0.5)
    es.add_argument("--rescore", type=Path, default=None, help="score a saved answers file, free")
    report = sub.add_parser("notes-report", help="counts-only report of stored note extractions")
    report.add_argument("--model", default=notes.MODEL)
    report.add_argument("--patient", default=None)
    pipeline = sub.add_parser(
        "pipeline", help="sync, normalize, extract pending notes, rebuild; prints counts only"
    )
    pipeline.add_argument("--skip-sync", action="store_true", help="use the stored raw data")
    pipeline.add_argument("--skip-extract", action="store_true", help="send no note to the API")
    pipeline.add_argument("--max-notes", type=int, default=None,
                          help="send at most N notes (never more than ai.max_notes_per_run)")
    pipeline.add_argument("--yes", action="store_true", help="send the notes (default: estimate)")
    pipeline.add_argument(
        "--if-stale", type=int, default=None, metavar="MINUTES",
        help="scheduled mode: do nothing when a sync finished within MINUTES; "
             "a busy lock exits 0",
    )
    derived = sub.add_parser("derived-report", help="counts-only report of the derived tables")
    regd = sub.add_parser(
        "reguard",
        help="re-run the current quote guard on stored pre-guard facts (offline); counts only",
    )
    regd.add_argument("--patient", default=None)
    trace = sub.add_parser(
        "brady-trace",
        help="how the tracker read each brady row of one day. " + brady_trace.PRIVACY_LINE,
        description=brady_trace.PRIVACY_LINE,
    )
    trace.add_argument("--patient", required=True)
    trace.add_argument("--date", required=True, help="local day, YYYY-MM-DD")
    trace.add_argument("--show-dropped", action="store_true",
                       help="also print the pre-guard rows the guard dropped, with the reason")
    serve = sub.add_parser("serve", help="run the web app on 127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument(
        "--deployed", action="store_true", help="require a verified Cloudflare Access token (no dev user)"
    )
    summarize = sub.add_parser(
        "summarize", help="write the daily AI summary per patient; prints counts only"
    )
    summarize.add_argument("--patient", default=None)
    summarize.add_argument("--force", action="store_true",
                           help="regenerate even when today's summary exists or no note is new")
    summarize.add_argument("--yes", action="store_true", help="call the API (default: estimate)")
    summarize.add_argument(
        "--if-due", action="store_true",
        help="scheduled mode: only patients whose daily summary is due; a busy lock exits 0",
    )
    service = sub.add_parser("service", help="manage the launchd agents (labels and counts only)")
    svc_sub = service.add_subparsers(dest="service_command", required=True)
    svc_install = svc_sub.add_parser("install", help="write and load the agents (idempotent)")
    svc_install.add_argument("--with-tunnel", action="store_true")
    svc_install.add_argument(
        "--no-start", action="store_true",
        help="do not run the pipeline and summary right now (they run at their next slot)",
    )
    svc_sub.add_parser("uninstall", help="unload and remove this prefix's agents")
    svc_sub.add_parser("status", help="loaded state, last exit, last success, bind check")
    svc_logs = svc_sub.add_parser("logs", help="tail the agent logs")
    svc_logs.add_argument("--lines", type=int, default=50)
    for p in svc_sub.choices.values():  # also accepted after the action name
        p.add_argument("--config", type=Path, default=argparse.SUPPRESS)
    check_dep = sub.add_parser(
        "check-deploy", help="confirm the public host is fully gated by Access (pass/fail only)"
    )
    check_dep.add_argument("--config", type=Path, default=None)
    synthetic = sub.add_parser("synthetic", help="invented data for UI development (no real data)")
    syn_sub = synthetic.add_subparsers(dest="synthetic_command", required=True)
    syn_load = syn_sub.add_parser("load", help="build a synthetic database under --data-dir")
    syn_load.add_argument("--data-dir", type=Path, required=True)
    syn_load.add_argument("--seed", type=int, default=1)
    syn_load.add_argument("--days", type=int, default=19)
    for p in (auth, sync, wipe, probe, changes, shape, keygen, explore, report, pipeline, derived,
              regd, trace, serve, summarize, service):
        p.add_argument("--config", type=Path, default=None)
    return parser


def _show_login_link(url: str) -> None:
    print("Opening MyChart in your browser. If it does not open, paste this link into a browser"
          f" on this Mac within 5 minutes:\n\n{url}\n", flush=True)


def _cmd_auth(cfg: Config, args) -> int:
    patient = next((p for p in cfg.patients if p.key == args.patient_key), None)
    if patient is None:
        print("Unknown patient key.")
        return 2
    store = TokenStore(cfg.keychain_service)
    previous = store.load(patient.key)
    try:
        tokens = run_local_login(
            cfg.fhir, store, patient.key, signing_keys=SigningKeyStore(cfg.keychain_service),
            show_link=_show_login_link,
        )
    except LoginError as exc:  # project-authored message, safe to print
        print(f"Authorization failed: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"Authorization failed ({type(exc).__name__}).")
        return 1
    for other in cfg.patients:
        if other.key == patient.key:
            continue
        theirs = store.load(other.key)
        if theirs is not None and theirs.patient_fhir_id == tokens.patient_fhir_id:
            if previous is not None:
                store.save(patient.key, previous)
            else:
                store.delete(patient.key)
            print(
                f"This is the same patient as {other.key}. "
                "Run auth again and pick the other twin."
            )
            return 1
    print(f"Authorized {patient.label}.")
    return _sync_after_auth(cfg, patient)


AUTH_SYNC_WAIT_SECONDS = 120
AUTH_SYNC_POLL_SECONDS = 2
PIPELINE_LOCK_WAIT_SECONDS = 600  # a scheduled pipeline waits this long for the shared lock
PIPELINE_LOCK_POLL_SECONDS = 5
KEY_PROBLEM_LINE = (
    "No usable API key: notes were not sent this run; sync and rebuild went ahead. "
    "Exiting 1 so the service status shows it."
)
SYNC_NOT_RUN_LINE = "Signed in, but the update did not run. Run nicu pipeline --yes now."


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _monotonic() -> float:
    return time.monotonic()


def _sync_after_auth(cfg: Config, patient) -> int:
    """One pipeline run for this patient right after login, with extraction skipped.

    It syncs, normalizes and derives under the shared lock (no API spend; notes go out at the
    next scheduled slot), so the dashboard's cards match the "updated" time. Waits for the lock
    (polling) and never stays silent: when the run cannot happen or is interrupted it prints a
    fixed line and returns non-zero.
    """
    # The pipeline row makes the whole dashboard "fresh", so refresh every patient who can be
    # synced (has a stored sign-in and does not need one), not only the one who just signed in.
    store = TokenStore(cfg.keychain_service)
    check = connect(cfg.data_dir)
    try:
        others = tuple(
            p for p in cfg.patients
            if p.key != patient.key and store.load(p.key) is not None
            and not needs_login(check, p.key)
        )
    finally:
        check.close()
    one = dataclasses.replace(cfg, patients=(patient, *others))
    deadline = _monotonic() + AUTH_SYNC_WAIT_SECONDS
    try:
        while True:
            try:
                conn = connect(cfg.data_dir)
                try:
                    with httpx.Client(timeout=60) as http:
                        result = run_pipeline(
                            one, conn,
                            store=TokenStore(cfg.keychain_service),
                            http=http,
                            client_factory=lambda: None,  # extraction is skipped
                            now=_now,
                            skip_extract=True,
                        )  # fmt: skip
                finally:
                    conn.close()
                break
            except AlreadyRunning:
                if _monotonic() >= deadline:
                    print(SYNC_NOT_RUN_LINE)
                    return 1
                _sleep(AUTH_SYNC_POLL_SECONDS)
    except KeyboardInterrupt:
        print(SYNC_NOT_RUN_LINE)
        return 1
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"The update after sign-in stopped by an error ({_class_name(exc)}).")
        return 1
    conn = connect(cfg.data_dir)
    try:
        still = needs_login(conn, patient.key)
    finally:
        conn.close()
    if still:
        print(f"{patient.label} still needs a sign-in. Run nicu auth {patient.key} again.")
        return 1
    print(f"Updated {patient.label}.")
    return 1 if any(v != "updated" for v in result.patients.values()) else 0


def _cmd_sync(cfg: Config, args) -> int:
    try:
        with file_lock(cfg.data_dir / "sync.lock"):
            return _do_sync(cfg, args.full_binaries)
    except AlreadyRunning:
        print("Another sync is already running.")
        return 3


def _do_sync(cfg: Config, full_binaries: bool = False) -> int:
    conn = connect(cfg.data_dir)
    with httpx.Client(timeout=60) as http:
        run_id = run_sync(
            cfg,
            conn,
            TokenStore(cfg.keychain_service),
            http,
            "manual",
            lambda: datetime.now(UTC),
            full_binaries=full_binaries,
        )
    status = conn.execute("SELECT status FROM sync_runs WHERE id=?", (run_id,)).fetchone()[0]
    print(f"Sync run {run_id}: {status}")
    rows = conn.execute(
        "SELECT * FROM sync_patient_results WHERE run_id=? ORDER BY rowid", (run_id,)
    ).fetchall()
    for r in rows:
        line = (
            f"  {r['patient_key']}: {r['status']} new={r['new_count']} "
            f"changed={r['changed_count']} unchanged={r['unchanged_count']}"
        )
        unavailable = json.loads(r["unavailable_json"])
        if unavailable:
            line += f" unavailable={','.join(unavailable)}"
        if r["error"]:
            line += f" error={r['error']}"
        print(line)
    return 0 if status == "ok" else 1


def _cmd_wipe(cfg: Config, args) -> int:
    db_files = sorted(cfg.data_dir.glob("nicu.db*"))
    if not args.yes:
        print("Would delete:")
        for f in db_files:
            print(f"  {f}")
        for p in cfg.patients:
            print(f"  Keychain entry for {p.key}")
        print("Re-run with --yes to delete.")
        return 1
    for f in db_files:
        f.unlink()
    store = TokenStore(cfg.keychain_service)
    for p in cfg.patients:
        store.delete(p.key)
    print(f"Deleted {len(db_files)} database file(s) and {len(cfg.patients)} token entries.")
    print("The client signing key was kept (it is not patient data).")
    return 0


def _write_jwks(pem: str, out: Path) -> str:
    doc = jwks_document(pem)  # public members only
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2) + "\n")
    return doc["keys"][0]["kid"]


def _cmd_keygen(cfg: Config, args) -> int:
    keys = SigningKeyStore(cfg.keychain_service)
    existing = keys.load()
    if args.export:
        if existing is None:
            print("No signing key stored; run nicu keygen first.")
            return 1
        kid = _write_jwks(existing, args.out)
        print(f"Wrote {args.out} (kid {kid}).")
        return 0
    if existing is not None and not args.force:
        print("A signing key already exists. Re-run with --force to replace it.")
        return 1
    pem, jwk = generate_signing_key()
    keys.save(pem)
    _write_jwks(pem, args.out)
    print(f"Signing key stored in the Keychain. kid: {jwk['kid']}")
    print(f"Public JWKS written to {args.out}.")
    print("Next: commit it, publish via GitHub Pages, paste the JWKS URL into the Epic")
    print("app's JWK Set URL fields, then set client_auth = \"private_key_jwt\".")
    return 0


def _cmd_probe(cfg: Config, args) -> int:
    conn = connect(cfg.data_dir)
    report = build_probe(conn, TokenStore(cfg.keychain_service), cfg, datetime.now(UTC))
    print(format_probe(report))
    return 0


def _cmd_changes(cfg: Config, args) -> int:
    conn = connect(cfg.data_dir)
    print(format_changes(build_changes(conn, cfg)))
    return 0


def _cmd_shape_dump(cfg: Config, args) -> int:
    conn = connect(cfg.data_dir)
    print(json.dumps(shape_dump(conn, cfg), indent=2, sort_keys=True))
    return 0


def _patient_keys(cfg: Config, args) -> list[str] | None:
    keys = [p.key for p in cfg.patients]
    if args.patient is None:
        return keys
    return [args.patient] if args.patient in keys else None


def _cmd_explore_notes(cfg: Config, args) -> int:
    keys = _patient_keys(cfg, args)
    if keys is None:
        print("Unknown patient key.")
        return 2
    conn = connect(cfg.data_dir)
    plan = notes.plan_extraction(conn, keys, args.model, args.limit)
    est = notes.estimate(plan)
    print(f"notes to send: {est['notes']}")
    print(f"already extracted: {plan.already_done}")
    print(f"too long (skipped): {len(plan.too_long)}")
    print(f"estimated input tokens: {est['input_tokens']}")
    print(f"estimated cost: ${est['cost_usd']:.2f}")
    print(
        f"note: assumes {notes.ASSUMED_OUTPUT_TOKENS} output tokens per note; "
        "always-on thinking can add more; real cost may be 2-3x"
    )
    if not args.yes:
        print("Re-run with --yes to send them.")
        return 0
    if notes.sdk_debug_logging_requested():
        print("Refusing to send notes while ANTHROPIC_LOG is set to debug. Unset it first.")
        return 2
    try:
        key = notes.resolve_api_key()
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"Could not read the API key ({type(exc).__name__}).")
        return 1
    if key is None:
        print(
            "No API key: set ANTHROPIC_API_KEY or store it in the Keychain "
            f"(service {notes.KEYRING_SERVICE}, account {notes.KEYRING_USERNAME})."
        )
        return 2
    try:
        client = notes.make_anthropic_client(key)
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"Could not create the API client ({type(exc).__name__}).")
        return 1
    try:
        stats = notes.run_extractions(
            conn, client, plan, args.model, lambda: datetime.now(UTC), progress=print
        )
    except KeyboardInterrupt:
        print("Interrupted. Results received so far are stored; re-run to resume.")
        return 130
    except Exception as exc:  # noqa: BLE001 - class name only; results so far are stored
        print(f"Run stopped by an unexpected error ({type(exc).__name__}). Results so far are stored.")
        return 1
    print("api errors: " + (", ".join(f"{k}={v}" for k, v in sorted(stats.api_errors.items())) or "none"))
    if stats.stopped_early:
        print("Stopped early: the first results were all API errors. Nothing more was sent.")
    rep = build_notes_report(conn, keys, args.model)
    usage = {"input_tokens": stats.input_tokens, "output_tokens": stats.output_tokens}
    print(format_notes_report(rep, usage=usage))
    return 1 if stats.stopped_early else 0


def _cmd_notes_report(cfg: Config, args) -> int:
    keys = _patient_keys(cfg, args)
    if keys is None:
        print("Unknown patient key.")
        return 2
    conn = connect(cfg.data_dir)
    print(format_notes_report(build_notes_report(conn, keys, args.model)))
    return 0


_ERROR_NAME = re.compile(r"[A-Za-z]{1,40}")


def _class_name(exc: BaseException) -> str:
    return error_kind(exc)[0]


def _print_extraction(stats: ExtractionStats) -> None:
    print("extraction: " + ", ".join(f"{k}={stats.status[k]}" for k in STATUSES))
    print(
        f"tokens: input={stats.input_tokens} output={stats.output_tokens} usd=${stats.usd:.2f}"
    )
    print("api errors: " + (", ".join(f"{k}={v}" for k, v in sorted(stats.api_errors.items())) or "none"))
    print("guard drops: " + ", ".join(f"{k}={v}" for k, v in stats.guard_drops.items()))
    if stats.auth_failed is not None:
        print(f"Stopped: authentication failed (HTTP {stats.auth_failed}), "
              f"{stats.not_sent} notes not sent.")
    if stats.budget_stopped:
        print(f"Stopped: cost cap reached, {stats.status['budget_stop']} notes not sent "
              "(they stay pending for the next run).")
    if stats.stopped_early:
        print(f"Stopped early after API errors, {stats.not_sent} notes not sent.")


def _print_pipeline(
    cfg: Config, result: PipelineResult, sync_rows: list, send: bool, skip_extract: bool
) -> None:
    if result.sync_run_id is not None:
        print("sync:")
        for r in sync_rows:
            line = (
                f"  {r['patient_key']}: {r['status']} new={r['new_count']} "
                f"changed={r['changed_count']} unchanged={r['unchanged_count']}"
            )
            if r["error"]:
                line += f" error={r['error'] if _ERROR_NAME.fullmatch(r['error']) else '(redacted)'}"
            print(line)
    else:
        print("sync: skipped")
    print("patients:")
    for key, status in result.patients.items():
        if status == "updated":
            text = "updated"
        elif status.startswith("facts failed "):
            text = f"derived tables partly updated (fact rebuild failed: {status.removeprefix('facts failed ')})"
        else:
            text = f"kept previous data ({status})"
        print(f"  {key}: {text}")
    print(f"pending notes: {result.pending} (this run: {result.to_send}, "
          f"cap ai.max_notes_per_run={cfg.ai.max_notes_per_run})")
    print(f"estimated cost: ${result.estimate_usd:.2f} (cap ai.max_usd_per_run=${cfg.ai.max_usd_per_run:.2f})")
    if skip_extract:
        print("extraction skipped.")
    elif not send:
        if result.to_send:
            print("Re-run with --yes to send them.")
    elif result.extraction is not None:
        _print_extraction(result.extraction)
        if _none_ok(result.extraction):
            print("No note came back ok: check the API errors above.")
    if result.extraction_error is not None:
        print(f"Extraction stopped by an error ({result.extraction_error}). Results so far are stored.")
    print("derived rows (updated patients): " + (", ".join(f"{k}={v}" for k, v in result.derived_counts.items()) or "none"))


def _scheduled_guard(
    cfg: Config, stale_minutes: int, quiet_login: bool = False, reads_notes: bool = False
) -> Config | None:
    """Scheduled-mode gate: None when nothing is to be done (fresh, or everyone needs login),
    else the config narrowed to the patients that do not need a sign-in. With `reads_notes`,
    unread notes make a run worthwhile even when the data is fresh."""
    guard_conn = connect(cfg.data_dir)
    try:
        if pipeline_is_fresh(guard_conn, _now(), stale_minutes) and not (
            reads_notes and notes_waiting(guard_conn, cfg)
        ):
            print("fresh: no run needed.")
            return None
        waiting = [p for p in cfg.patients if needs_login(guard_conn, p.key)]
    finally:
        guard_conn.close()
    if waiting:
        if not quiet_login:
            print("needs login: run nicu auth for the patients that need it.")
        cfg = dataclasses.replace(cfg, patients=tuple(p for p in cfg.patients if p not in waiting))
        if not cfg.patients:
            return None
    return cfg


def _cmd_pipeline(cfg: Config, args) -> int:
    if args.max_notes is not None and args.max_notes < 1:
        print("--max-notes must be at least 1.")
        return 2
    scheduled = args.if_stale is not None
    if scheduled and args.if_stale < 1:
        print("--if-stale must be at least 1.")
        return 2
    if scheduled:
        rotate_own_log(cfg.data_dir, "pipeline")
        run_cfg = _scheduled_guard(cfg, args.if_stale, reads_notes=args.yes and not args.skip_extract)
        if run_cfg is None:
            return 0
        cfg = run_cfg
    send = args.yes and not args.skip_extract
    key = None
    key_problem = False
    if send:
        if notes.sdk_debug_logging_requested():
            print("Refusing to send notes while ANTHROPIC_LOG is set to debug. Unset it first.")
            return 2
        try:
            key = notes.resolve_api_key()
        except Exception as exc:  # noqa: BLE001 - class name only
            print(f"Could not read the API key ({_class_name(exc)}).")
            if not scheduled:
                return 1
            key_problem = True
        if key is None and not key_problem:
            print(
                "No API key: set ANTHROPIC_API_KEY or store it in the Keychain "
                f"(service {notes.KEYRING_SERVICE}, account {notes.KEYRING_USERNAME})."
            )
            if not scheduled:
                return 2
            key_problem = True
        if key_problem:  # scheduled: the sync and rebuild still happen, only extraction is skipped
            print(KEY_PROBLEM_LINE)
            send = False

    def client_factory():
        return notes.make_anthropic_client(key)  # called only when notes are sent

    stats = ExtractionStats()
    deadline = _monotonic() + PIPELINE_LOCK_WAIT_SECONDS
    waited = False
    try:
        while True:
            if waited:  # the holder may have been another pipeline that just finished
                run_cfg = _scheduled_guard(cfg, args.if_stale, quiet_login=True)
                if run_cfg is None:
                    return 0
                cfg = run_cfg
            try:
                conn = connect(cfg.data_dir)
                with httpx.Client(timeout=60) as http:
                    result = run_pipeline(
                        cfg, conn,
                        store=TokenStore(cfg.keychain_service),
                        http=http,
                        client_factory=client_factory,
                        now=_now,
                        skip_sync=args.skip_sync,
                        skip_extract=not send,
                        max_notes=args.max_notes,
                        stats=stats,
                        progress=print,
                    )  # fmt: skip
                sync_rows = (
                    conn.execute(
                        "SELECT * FROM sync_patient_results WHERE run_id=? ORDER BY rowid",
                        (result.sync_run_id,),
                    ).fetchall()
                    if result.sync_run_id is not None
                    else []
                )
                break
            except AlreadyRunning:
                if not scheduled:
                    raise
                # Whoever holds the lock may be a summarize, not a pipeline: wait for it.
                if _monotonic() >= deadline:
                    print("busy")
                    return 0
                _sleep(PIPELINE_LOCK_POLL_SECONDS)
                waited = True
    except AlreadyRunning:
        print("Another sync or pipeline is already running.")
        return 3
    except KeyboardInterrupt:
        print("Interrupted. Results received so far are stored; re-run to resume.")
        _print_extraction(stats)
        return 130
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"Pipeline stopped by an unexpected error ({_class_name(exc)}).")
        return 1
    _print_pipeline(cfg, result, sync_rows, send, args.skip_extract or key_problem)
    if key_problem or send:  # the web status note follows the last run that tried to read notes
        set_notice(conn, NOTICE_NO_KEY, key_problem, _now())
    ext = result.extraction
    failed = (
        any(
            s != "updated" and not (scheduled and s == "sync auth_expired")  # needs login: exit 0
            for s in result.patients.values()
        )
        or result.extraction_error is not None
        or (ext is not None and (ext.stopped_early or ext.auth_failed is not None or _none_ok(ext)))
    )
    return 1 if failed or key_problem else 0  # a key problem shows up in `service status`


def _none_ok(stats: ExtractionStats) -> bool:
    """At least one call was made and none came back ok."""
    calls = sum(stats.status.values()) - stats.status["too_long"] - stats.status["budget_stop"]
    return calls > 0 and stats.status["ok"] == 0


def _cmd_derived_report(cfg: Config, args) -> int:
    try:
        conn = connect(cfg.data_dir)
        text = derived_report.format_report(derived_report.build(conn, cfg, datetime.now(UTC)))
    except Exception as exc:  # noqa: BLE001 - class name only (messages can hold dates)
        print(f"Report failed ({_class_name(exc)}).")
        return 1
    print(text)
    return 0


def _cmd_brady_trace(cfg: Config, args) -> int:
    """Prints note quotes. For your own reading only; do not paste into an AI tool unless
    you chose to. Opens the database read-only."""
    if args.patient not in [p.key for p in cfg.patients]:
        print("Unknown patient key.")
        return 2
    try:
        day = date.fromisoformat(args.date)
    except ValueError:
        print("Date must be YYYY-MM-DD.")
        return 2
    conn = connect_readonly(cfg.data_dir)
    if conn is None:
        print("No database.")
        return 1
    try:
        text = brady_trace.build_trace(conn, args.patient, cfg.timezone, day,
                                       show_dropped=args.show_dropped)
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"Trace failed ({_class_name(exc)}).")
        return 1
    finally:
        conn.close()
    print(text)
    return 0


def _cmd_reguard(cfg: Config, args) -> int:
    """Offline: no API client, no key. Same lock as sync and pipeline."""
    keys = _patient_keys(cfg, args)
    if keys is None:
        print("Unknown patient key.")
        return 2
    try:
        with file_lock(cfg.data_dir / LOCK_NAME):
            conn = connect(cfg.data_dir)
            stats = reguard(conn, keys)
    except AlreadyRunning:
        print("Another sync or pipeline is already running.")
        return 3
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"Reguard failed ({_class_name(exc)}).")
        return 1
    print(f"rows_reguarded={stats.rows_reguarded}, no_raw={stats.no_raw}, "
          f"invalid_raw={stats.invalid_raw}, changed_rows={stats.changed_rows}")
    print("guard drops before: " + ", ".join(f"{k}={v}" for k, v in stats.drops_before.items()))
    print("guard drops after: " + ", ".join(f"{k}={v}" for k, v in stats.drops_after.items()))
    print("derived rows: " + (", ".join(f"{k}={v}" for k, v in stats.derived.items()) or "none"))
    if stats.no_raw:
        print(f"{stats.no_raw} rows have no pre-guard facts stored; they need re-extraction.")
    return 0


def _cmd_summarize(cfg: Config, args) -> int:
    from nicu.summary.inputs import build_inputs
    from nicu.summary.runner import estimate, skip_reason, summarize_patient

    keys = _patient_keys(cfg, args)
    if keys is None:
        print("Unknown patient key.")
        return 2
    if args.if_due and args.force:
        print("--force cannot be combined with --if-due.")
        return 2
    now = _now()
    conn = connect(cfg.data_dir)
    if args.if_due:
        rotate_own_log(cfg.data_dir, "summarize")
        keys = [k for k in keys if summary_due(conn, cfg, k, now)[0]]
        if not keys:
            print("not due: no summary to write now.")
            return 0
        if summary_should_wait(conn, cfg, now):
            print("not due: waiting for update")
            return 0
    if not args.yes:
        print(f"model: {cfg.summary.model}; cap ai.summary_max_usd_per_run="
              f"${cfg.summary.max_usd_per_run:.2f}")
        for key in keys:
            inputs = build_inputs(conn, key, cfg.timezone, now, cfg.summary.recent_days)
            tokens, usd = estimate(cfg.summary.model, inputs)
            why = skip_reason(conn, cfg, key, now, inputs, args.force)
            tail = f"  skip: {why}" if why else ""
            print(f"  {key}: input tokens ~{tokens}, estimated cost ${usd:.3f}{tail}")
        print("Re-run with --yes to call the API.")
        return 0
    if notes.sdk_debug_logging_requested():
        print("Refusing to send notes while ANTHROPIC_LOG is set to debug. Unset it first.")
        return 2
    try:
        api_key = notes.resolve_api_key()
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"Could not read the API key ({_class_name(exc)}).")
        return 1
    if api_key is None:
        print(
            "No API key: set ANTHROPIC_API_KEY or store it in the Keychain "
            f"(service {notes.KEYRING_SERVICE}, account {notes.KEYRING_USERNAME})."
        )
        return 2
    results = {}
    spent = 0.0
    client = None
    try:
        with file_lock(cfg.data_dir / LOCK_NAME):
            for key in keys:
                inputs = build_inputs(conn, key, cfg.timezone, now, cfg.summary.recent_days)
                if skip_reason(conn, cfg, key, now, inputs, args.force) is None and client is None:
                    client = notes.make_anthropic_client(api_key)  # only when a call can happen
                res = summarize_patient(conn, client, cfg, key, now, force=args.force,
                                        spent_usd=spent)
                results[key] = res
                spent += res.usd
    except AlreadyRunning:
        if args.if_due:
            print("busy")
            return 0
        print("Another sync or pipeline is already running.")
        return 3
    except KeyboardInterrupt:
        print("Interrupted. Summaries stored so far are kept.")
        return 130
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"Summaries stopped by an unexpected error ({_class_name(exc)}).")
        return 1
    for key, res in results.items():
        drops = ",".join(f"{k}={v}" for k, v in res.drops.items())
        print(f"  {key}: {res.status} tokens in={res.tokens[0]} out={res.tokens[1]} "
              f"usd=${res.usd:.3f} drops({drops})")
    attempted = [r for r in results.values() if not r.status.startswith("skipped")
                 and r.status != "budget_stop"]
    return 1 if attempted and all(r.status != "ok" for r in attempted) else 0


SERVE_NEEDS_ACCESS = (
    "serve --deployed needs web.public_host and a [web.access] section"
    " (team_domain and audience); not starting."
)


def _cmd_serve(cfg: Config, args) -> int:
    import uvicorn

    from nicu.web.app import create_app, public_host_ok

    rotate_own_log(cfg.data_dir, "web")  # before the refusal: a restart loop must not grow it
    if args.deployed and (cfg.web.access is None or not public_host_ok(cfg.web.public_host)):
        print(SERVE_NEEDS_ACCESS)
        return 2
    app = create_app(
        cfg,
        conn_factory=lambda: connect(cfg.data_dir),
        deployed=args.deployed,
    )
    # never 0.0.0.0. Deployed: no access log, request paths hold document ids and follow-up keys.
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=not args.deployed)
    return 0


def _service_deps():
    from nicu.service.manage import Deps

    return Deps()


def _cmd_service(cfg: Config, args) -> int:
    from nicu.config import DEFAULT_CONFIG_PATH
    from nicu.service import manage

    deps = _service_deps()
    sc = args.service_command
    if sc == "install":
        import os
        import sys

        conf = args.config or (Path(os.environ["NICU_CONFIG"]) if os.environ.get("NICU_CONFIG")
                               else DEFAULT_CONFIG_PATH)
        return manage.install(cfg, deps, Path(sys.executable), Path(conf).expanduser().resolve(),
                              args.with_tunnel, print, start_now=not args.no_start)
    if sc == "uninstall":
        return manage.uninstall(cfg, deps, print)
    if sc == "status":
        return manage.status(cfg, deps, print)
    return manage.logs(cfg, deps, args.lines, print)


def _check_deploy_client():
    return httpx.Client(timeout=10.0, trust_env=False, follow_redirects=False)


def _cmd_check_deploy(cfg: Config, args) -> int:
    from nicu.tools import check_deploy

    web = cfg.web
    if not web.public_host or web.access is None:
        print("Config error: check-deploy needs [web] public_host and a [web.access] section.")
        return 2
    with _check_deploy_client() as http:
        findings = check_deploy.check(web.public_host, web.access.team_domain, http)
    for line in check_deploy.format_findings(findings):
        print(line)
    return 0 if all(f.ok for f in findings) else 1


def _is_real_data_dir(path: Path) -> bool:
    """True when `path` is, or is inside, the real default data dir (symlinks resolved)."""
    real = Path(DEFAULT_DATA_DIR).expanduser().resolve()
    target = Path(path).expanduser().resolve()
    return target == real or real in target.parents


def _cmd_synthetic(args) -> int:
    """Never reads the config file, Keychain or real database."""
    from nicu.synthetic.generator import generate_stay
    from nicu.synthetic.load import load_synthetic, write_synthetic_config

    if _is_real_data_dir(args.data_dir):
        print("Refusing: --data-dir is the real data directory. Pick another directory.")
        return 2
    if not 1 <= args.days <= 120:
        print("--days must be between 1 and 120.")
        return 2
    now = datetime.now(UTC)
    # End yesterday (local day) so every generated note is already in the past.
    end = now.astimezone(ZoneInfo(TIMEZONE)).date() - timedelta(days=1)
    stay = generate_stay(seed=args.seed, days=args.days, end_date=end)
    conn = connect(args.data_dir)
    counts = load_synthetic(conn, stay, now)
    write_synthetic_config(args.data_dir, stay)
    print("Synthetic database and config.toml written (invented data only).")
    for name in ("notes", "measurements", "labs", "feeds", "brady_events", "visits", "note_events"):
        print(f"  {name}: {counts.get(name, 0)}")
    return 0


def _cmd_context_key(args) -> int:
    import getpass

    from nicu.secrets import store_google_key

    value = getpass.getpass("Google Routes API key: ").strip()
    if not value:
        print("No key entered.")
        return 1
    store_google_key(value)
    print("stored")
    return 0


def _cmd_eval_summary(args) -> int:
    """Invented stays only, so answers may be saved. Loads no config and opens no real data."""
    from nicu.evals import summary_run
    from nicu.evals.summary_cases import CASES

    path = args.rescore
    if path is None:
        estimate = summary_run.estimate(CASES, args.model, args.runs)
        print(f"calls: {len(CASES) * args.runs} ({len(CASES)} invented stays)")
        print(f"model: {args.model}, effort {args.effort}")
        print(f"estimated cost: ${estimate:.2f}, never more than ${args.max_usd:.2f}")
        if not args.yes:
            print("Re-run with --yes to send them.")
            return 0
        if estimate > args.max_usd:
            print("The estimate is above the cap, so the score could be partial. Raise --max-usd.")
            return 2
        try:
            client = notes.make_anthropic_client(notes.resolve_api_key())
        except Exception as exc:  # noqa: BLE001 - class name only
            print(f"No usable API key ({_class_name(exc)}).")
            return 2
        path = summary_run.run(client, args.model, args.effort, CASES, runs=args.runs,
                               max_usd=args.max_usd, out_dir=Path("out/summary-eval"))
        print(f"answers: {path}")
    print(summary_run.format_report(json.loads(path.read_text()), CASES))
    return 0


def _cmd_eval_extract(args) -> int:
    """Invented notes only, so answers may be printed. Loads no config and opens no real data."""
    from nicu.evals import extract_run
    from nicu.evals.extract_cases import CASES

    if args.rescore is not None:
        saved = json.loads(args.rescore.read_text())
        print(extract_run.format_report(saved, CASES, show_holdout=args.show_holdout))
        return 0
    print(f"calls: {len(CASES) * args.runs} ({len(CASES)} invented notes)")
    estimate = extract_run.estimate(CASES, args.model, args.runs)
    print(f"model: {args.model}")
    print(f"estimated cost: ${estimate:.2f}, "
          f"never more than ${args.max_usd:.2f}")
    if not args.yes:
        print("Re-run with --yes to send them.")
        return 0
    if estimate > args.max_usd:
        print("The estimate is above the cap, so the score could be partial. Raise --max-usd.")
        return 2
    try:
        key = notes.resolve_api_key()
    except Exception as exc:  # noqa: BLE001 - class name only
        print(f"Could not read the API key ({type(exc).__name__}).")
        return 1
    if key is None:
        print("No API key: set ANTHROPIC_API_KEY or store it in the Keychain.")
        return 2
    path = extract_run.run(notes.make_anthropic_client(key), args.model, CASES, runs=args.runs,
                           max_usd=args.max_usd, out_dir=Path("out/extract-eval"), progress=print)
    print(f"answers saved: {path}")
    saved = json.loads(path.read_text())
    print(extract_run.format_report(saved, CASES, show_holdout=args.show_holdout))
    return 0 if set(saved["status"]) == {"ok"} else 1


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "context-key":
        return _cmd_context_key(args)
    if args.command == "synthetic":
        return _cmd_synthetic(args)
    if args.command == "eval-summary":
        return _cmd_eval_summary(args)
    if args.command == "eval-extract":
        return _cmd_eval_extract(args)
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"Config error: {exc}")
        return 2
    commands = {
        "auth": _cmd_auth,
        "sync": _cmd_sync,
        "wipe": _cmd_wipe,
        "keygen": _cmd_keygen,
        "probe": _cmd_probe,
        "changes": _cmd_changes,
        "shape-dump": _cmd_shape_dump,
        "explore-notes": _cmd_explore_notes,
        "notes-report": _cmd_notes_report,
        "pipeline": _cmd_pipeline,
        "derived-report": _cmd_derived_report,
        "reguard": _cmd_reguard,
        "brady-trace": _cmd_brady_trace,
        "serve": _cmd_serve,
        "summarize": _cmd_summarize,
        "service": _cmd_service,
        "check-deploy": _cmd_check_deploy,
    }
    return commands[args.command](cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
