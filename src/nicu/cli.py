"""Command line entry point. Output never contains tokens, ids or error text."""

import argparse
import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from nicu.ai.client import error_kind
from nicu.config import DEFAULT_DATA_DIR, Config, ConfigError, load_config
from nicu.extract.reguard import reguard
from nicu.extract.runner import STATUSES, ExtractionStats
from nicu.fhir.client_auth import SigningKeyStore, generate_signing_key, jwks_document
from nicu.fhir.oauth import LoginError, run_local_login
from nicu.locking import AlreadyRunning, file_lock
from nicu.pipeline import LOCK_NAME, PipelineResult, run_pipeline
from nicu.secrets import TokenStore
from nicu.store.db import connect, connect_readonly
from nicu.sync import run_sync
from nicu.synthetic.generator import TIMEZONE
from nicu.tools import brady_trace, derived_report, notes
from nicu.tools.changes import build_changes, format_changes
from nicu.tools.notes_report import build_notes_report, format_notes_report
from nicu.tools.probe import build_probe, format_probe
from nicu.tools.shape import shape_dump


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
    explore = sub.add_parser(
        "explore-notes", help="extract note facts with the Claude API; prints counts only"
    )
    explore.add_argument("--limit", type=int, default=None)
    explore.add_argument("--model", default=notes.MODEL)
    explore.add_argument("--yes", action="store_true", help="send the notes (default: estimate)")
    explore.add_argument("--patient", default=None)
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
        "--deployed", action="store_true", help="trust the Cloudflare Access header (no dev user)"
    )
    summarize = sub.add_parser(
        "summarize", help="write the daily AI summary per patient; prints counts only"
    )
    summarize.add_argument("--patient", default=None)
    summarize.add_argument("--force", action="store_true",
                           help="regenerate even when today's summary exists or no note is new")
    summarize.add_argument("--yes", action="store_true", help="call the API (default: estimate)")
    synthetic = sub.add_parser("synthetic", help="invented data for UI development (no real data)")
    syn_sub = synthetic.add_subparsers(dest="synthetic_command", required=True)
    syn_load = syn_sub.add_parser("load", help="build a synthetic database under --data-dir")
    syn_load.add_argument("--data-dir", type=Path, required=True)
    syn_load.add_argument("--seed", type=int, default=1)
    syn_load.add_argument("--days", type=int, default=19)
    for p in (auth, sync, wipe, probe, changes, shape, keygen, explore, report, pipeline, derived,
              regd, trace, serve, summarize):
        p.add_argument("--config", type=Path, default=None)
    return parser


def _cmd_auth(cfg: Config, args) -> int:
    patient = next((p for p in cfg.patients if p.key == args.patient_key), None)
    if patient is None:
        print("Unknown patient key.")
        return 2
    store = TokenStore(cfg.keychain_service)
    previous = store.load(patient.key)
    try:
        tokens = run_local_login(
            cfg.fhir, store, patient.key, signing_keys=SigningKeyStore(cfg.keychain_service)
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
    return 0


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
        print("extraction skipped (--skip-extract).")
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


def _cmd_pipeline(cfg: Config, args) -> int:
    if args.max_notes is not None and args.max_notes < 1:
        print("--max-notes must be at least 1.")
        return 2
    send = args.yes and not args.skip_extract
    key = None
    if send:
        if notes.sdk_debug_logging_requested():
            print("Refusing to send notes while ANTHROPIC_LOG is set to debug. Unset it first.")
            return 2
        try:
            key = notes.resolve_api_key()
        except Exception as exc:  # noqa: BLE001 - class name only
            print(f"Could not read the API key ({_class_name(exc)}).")
            return 1
        if key is None:
            print(
                "No API key: set ANTHROPIC_API_KEY or store it in the Keychain "
                f"(service {notes.KEYRING_SERVICE}, account {notes.KEYRING_USERNAME})."
            )
            return 2

    def client_factory():
        return notes.make_anthropic_client(key)  # called only when notes are sent

    stats = ExtractionStats()
    try:
        conn = connect(cfg.data_dir)
        with httpx.Client(timeout=60) as http:
            result = run_pipeline(
                cfg, conn,
                store=TokenStore(cfg.keychain_service),
                http=http,
                client_factory=client_factory,
                now=lambda: datetime.now(UTC),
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
    _print_pipeline(cfg, result, sync_rows, send, args.skip_extract)
    ext = result.extraction
    failed = (
        any(s != "updated" for s in result.patients.values())
        or result.extraction_error is not None
        or (ext is not None and (ext.stopped_early or ext.auth_failed is not None or _none_ok(ext)))
    )
    return 1 if failed else 0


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
    now = datetime.now(UTC)
    conn = connect(cfg.data_dir)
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


def _cmd_serve(cfg: Config, args) -> int:
    import uvicorn

    from nicu.web.app import create_app

    app = create_app(
        cfg,
        conn_factory=lambda: connect(cfg.data_dir),
        deployed=args.deployed,
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port)  # never 0.0.0.0
    return 0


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


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "synthetic":
        return _cmd_synthetic(args)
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
    }
    return commands[args.command](cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
