"""Re-run the current quote guard on stored pre-guard facts, offline (no API, no key).

For every ok note_facts row whose doc_version is the note's current version (any prompt
version or model; the note must be 'ok' with text), raw_json (the model's parsed facts
before the guard, stored by the runner) is parsed and guarded again against the stored
note text with the current guard code. facts_json and guard_json are rewritten; raw_json
is never changed. Then rebuild_fact_tables runs for each selected patient. Running it
twice changes nothing the second time.

Rows without raw_json (extracted before raw_json existed) are counted as no_raw and left
alone: they need re-extraction. Rows whose raw_json does not parse are counted as
invalid_raw and left alone.

Privacy: nothing here prints or logs; ReguardStats holds counts under fixed keys only.
"""

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field

from nicu.extract.facts import rebuild_fact_tables
from nicu.extract.quotes import guard_details
from nicu.extract.runner import GUARD_KEYS, guard_json
from nicu.extract.schema import InvalidFacts, parse_facts


def _zero() -> dict[str, int]:
    return dict.fromkeys(GUARD_KEYS, 0)


@dataclass
class ReguardStats:
    rows_reguarded: int = 0
    no_raw: int = 0
    invalid_raw: int = 0
    changed_rows: int = 0  # facts_json differs from what was stored
    drops_before: dict[str, int] = field(default_factory=_zero)  # stored guard_json, GUARD_KEYS
    drops_after: dict[str, int] = field(default_factory=_zero)
    derived: dict[str, int] = field(default_factory=dict)  # summed rebuild_fact_tables counts

    def as_dict(self) -> dict:
        return {
            "rows_reguarded": self.rows_reguarded,
            "no_raw": self.no_raw,
            "invalid_raw": self.invalid_raw,
            "changed_rows": self.changed_rows,
            "drops_before": dict(self.drops_before),
            "drops_after": dict(self.drops_after),
            "derived": dict(self.derived),
        }


def _add_counts(target: dict[str, int], stored: str | None) -> None:
    """Add the GUARD_KEYS ints of a stored guard_json; anything else is ignored."""
    try:
        data = json.loads(stored) if stored is not None else None
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    for key in GUARD_KEYS:
        n = data.get(key)
        if type(n) is int and n > 0:
            target[key] += n


def reguard(conn: sqlite3.Connection, patient_keys: Sequence[str]) -> ReguardStats:
    stats = ReguardStats()
    for key in patient_keys:
        rows = conn.execute(
            "SELECT f.rowid, f.raw_json, f.facts_json, f.guard_json, n.text"
            " FROM note_facts f JOIN notes n ON n.patient_key=f.patient_key"
            " AND n.doc_id=f.doc_id AND n.doc_version=f.doc_version"
            " WHERE f.patient_key=? AND f.status='ok' AND n.status='ok' AND n.text IS NOT NULL"
            " ORDER BY f.rowid",
            (key,),
        ).fetchall()
        updates = []
        for rowid, raw, old_facts, old_guard, text in rows:
            if raw is None:
                stats.no_raw += 1
                continue
            try:
                facts = parse_facts(raw)
            except InvalidFacts:
                stats.invalid_raw += 1
                continue
            result = guard_details(facts, text)
            new_facts = result.facts.model_dump_json()
            new_guard = guard_json(result)
            stats.rows_reguarded += 1
            _add_counts(stats.drops_before, old_guard)
            _add_counts(stats.drops_after, new_guard)
            if new_facts != old_facts:
                stats.changed_rows += 1
            if new_facts != old_facts or new_guard != old_guard:
                updates.append((new_facts, new_guard, rowid))
        with conn:
            conn.executemany(
                "UPDATE note_facts SET facts_json=?, guard_json=? WHERE rowid=?", updates
            )
        for name, n in rebuild_fact_tables(conn, key).items():
            stats.derived[name] = stats.derived.get(name, 0) + n
    return stats
