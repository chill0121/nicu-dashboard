"""Load a synthetic stay into a database with no AI call."""

import os
import sqlite3
from datetime import datetime
from pathlib import Path

from nicu.extract.facts import rebuild_fact_tables
from nicu.extract.schema import PROMPT_VERSION
from nicu.normalize import rebuild_normalized
from nicu.store.raw import upsert_raw
from nicu.store.runs import PatientResult, finish_run, record_patient_result, start_run
from nicu.synthetic.generator import SyntheticStay

MODEL = "synthetic"
SYNTHETIC_KEYCHAIN_SERVICE = "nicu-dashboard-synthetic"
DEV_USER = "parent1@example.com"


def load_synthetic(conn: sqlite3.Connection, stay: SyntheticStay, now: datetime) -> dict[str, int]:
    """Upsert raw, normalize, store ground-truth facts, rebuild fact tables. Counts only."""
    totals: dict[str, int] = {}

    def add(counts: dict[str, int]) -> None:
        for k, v in counts.items():
            totals[k] = totals.get(k, 0) + v

    for key, resources in stay.resources.items():
        for resource in resources:
            upsert_raw(conn, key, resource, now)
        add(rebuild_normalized(conn, key))
        rows = conn.execute(
            "SELECT doc_id, doc_version, text_hash FROM notes WHERE patient_key=? AND status='ok'",
            (key,),
        ).fetchall()
        with conn:
            for r in rows:
                facts = stay.facts.get(r["text_hash"])
                if facts is None:
                    continue
                conn.execute(
                    "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model,"
                    " status, facts_json, input_tokens, output_tokens, usd, created_at)"
                    " VALUES (?,?,?,?,?,'ok',?,0,0,0,?)"
                    " ON CONFLICT (patient_key, doc_id, doc_version, prompt_version, model)"
                    " DO UPDATE SET status='ok', facts_json=excluded.facts_json,"
                    " created_at=excluded.created_at",
                    (key, r["doc_id"], r["doc_version"], PROMPT_VERSION, MODEL,
                     facts.model_dump_json(), now.isoformat()),
                )
        add(rebuild_fact_tables(conn, key))
    # One successful sync run, so the invented UI shows a real "Updated" time.
    run_id = start_run(conn, "synthetic", now)
    for key in stay.resources:
        record_patient_result(conn, run_id, key, PatientResult("ok"))
    finish_run(conn, run_id, now)
    return totals


def write_synthetic_config(data_dir: Path, stay: SyntheticStay) -> Path:
    """Write `data_dir/config.toml` for the synthetic stay (invented values, no secrets, 0600)."""
    patients = "\n".join(
        f'[[patients]]\nkey = "{p.key}"\nlabel = "{p.label}"\n'
        f"birth_date = {p.birth_date.isoformat()}\nga_weeks = {p.ga_weeks}\nga_days = {p.ga_days}\n"
        for p in stay.patients
    )
    text = f"""# Synthetic development config: invented data only.
data_dir = "{data_dir}"
keychain_service = "{SYNTHETIC_KEYCHAIN_SERVICE}"
timezone = "America/Los_Angeles"

[fhir]
base_url = "https://fhir.example.test/"
client_id = "synthetic-client"
redirect_uri = "http://127.0.0.1:8765/callback"
scopes = "openid"

{patients}
[web]
dev_user = "{DEV_USER}"

[web.users."{DEV_USER}"]
name = "Parent One"
role = "parent"

[web.users."family1@example.com"]
name = "Family One"
role = "family"
"""
    path = Path(data_dir) / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(path, 0o600)
    return path
