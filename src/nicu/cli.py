"""Command line entry point. Output never contains tokens, ids or error text."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx

from nicu.config import Config, ConfigError, load_config
from nicu.fhir.client_auth import SigningKeyStore, generate_signing_key, jwks_document
from nicu.fhir.oauth import LoginError, run_local_login
from nicu.secrets import TokenStore
from nicu.store.db import connect
from nicu.sync import run_sync
from nicu.tools.changes import build_changes, format_changes
from nicu.tools.probe import build_probe, format_probe
from nicu.tools.shape import shape_dump


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nicu")
    sub = parser.add_subparsers(dest="command", required=True)
    auth = sub.add_parser("auth", help="log in to MyChart for one patient")
    auth.add_argument("patient_key")
    sync = sub.add_parser("sync", help="pull everything for every patient")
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
    for p in (auth, sync, wipe, probe, changes, shape, keygen):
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
    conn = connect(cfg.data_dir)
    with httpx.Client(timeout=60) as http:
        run_id = run_sync(
            cfg,
            conn,
            TokenStore(cfg.keychain_service),
            http,
            "manual",
            lambda: datetime.now(UTC),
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


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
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
    }
    return commands[args.command](cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
