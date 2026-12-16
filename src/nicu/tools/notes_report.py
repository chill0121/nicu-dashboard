"""Aggregate report over stored note extractions. Counts, sanitized labels and rates only.

Every printed key is one of: a fixed vocabulary value validated by NoteExtraction, a
probe-sanitized note type / NUCC role label, or a topic that passes sanitize_topic and
occurs in at least TOPIC_MIN_NOTES notes. No ids, dates, note text or model free text.
"""

import re
import sqlite3
import statistics
from collections import Counter
from collections.abc import Iterable

from pydantic import ValidationError

from nicu.store.raw import latest_resources
from nicu.tools.notes import (
    BOOLEAN_FIELDS,
    MODEL,
    NUMBER_FIELDS,
    PROMPT_VERSION,
    STATUSES,
    NoteExtraction,
)
from nicu.tools.probe import _note_roles

TOPIC_MIN_NOTES = 2
TOPIC_TOP = 25
BY_PROFESSION_FIELDS = ("has_feeding", "has_weight", "has_status_change_or_event")
_TOPIC = re.compile(r"[a-z ]{1,30}")
_TYPE_LABEL = re.compile(r"[A-Za-z &/\-]{1,60}")


def sanitize_type_label(value) -> str:
    """Note type labels: ASCII letters, spaces and & / - only, max 60 chars.

    Stricter than probe.sanitize_label: digits (dates) and commas/periods (names such
    as "Note, Smith J.") become "(redacted)".
    """
    if not isinstance(value, str) or not value:
        return "(none)"
    return value if _TYPE_LABEL.fullmatch(value) else "(redacted)"


def sanitize_topic(value) -> str | None:
    """Lowercase ASCII letters and spaces, 1-30 chars, at most 3 words; else None."""
    if not isinstance(value, str):
        return None
    topic = " ".join(w for w in value.split(" ") if w)  # collapse runs of spaces only
    if not topic or not _TOPIC.fullmatch(topic) or len(topic.split()) > 3:
        return None
    return topic


def _sorted(counter: Counter) -> dict:
    return dict(sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])))


def _type_label(note: dict | None) -> str:
    t = note.get("type") if isinstance(note, dict) else None
    codings = t.get("coding") if isinstance(t, dict) else None
    first = codings[0] if isinstance(codings, list) and codings else None
    return sanitize_type_label(first.get("display") if isinstance(first, dict) else None)


def _latest_rows(conn, key: str, model: str, prompt_version: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT doc_id, status, extraction_json FROM (SELECT *, ROW_NUMBER() OVER ("
        "PARTITION BY doc_id ORDER BY created_at DESC, rowid DESC) AS rn FROM note_extractions "
        "WHERE patient_key=? AND model=? AND prompt_version=?) WHERE rn=1 ORDER BY doc_id",
        (key, model, prompt_version),
    ).fetchall()


def _records(conn, key: str, model: str, prompt_version: str) -> list[dict]:
    notes = {n.get("id"): n for n in latest_resources(conn, key, "DocumentReference")}
    out = []
    for row in _latest_rows(conn, key, model, prompt_version):
        status = row["status"] if row["status"] in STATUSES else "invalid"
        extraction = None
        if status == "ok":
            try:
                extraction = NoteExtraction.model_validate_json(row["extraction_json"] or "")
            except (ValidationError, ValueError):
                status = "invalid"
        note = notes.get(row["doc_id"])
        out.append({
            "status": status,
            "extraction": extraction,
            "type_label": _type_label(note),
            "roles": sorted(_note_roles(note)) if isinstance(note, dict) else [],
        })
    return out


def _aggregate(records: list[dict]) -> dict:
    status = dict.fromkeys(STATUSES, 0)
    by_kind: Counter = Counter()
    matrix: Counter = Counter()
    bools: Counter = Counter()
    by_prof = {f: Counter() for f in BY_PROFESSION_FIELDS}
    present: Counter = Counter()
    weights: list[float] = []
    topics: Counter = Counter()
    ok = 0
    for r in records:
        status[r["status"]] += 1
        e: NoteExtraction | None = r["extraction"]
        if e is None:
            continue
        ok += 1
        prof = e.author_profession
        by_kind[f"{prof} x {e.note_kind}"] += 1
        for role in r["roles"] or ["(no role)"]:
            matrix[f"{r['type_label']} | {role} -> {prof}"] += 1
        for f in BOOLEAN_FIELDS:
            if getattr(e, f):
                bools[f] += 1
                if f in by_prof:
                    by_prof[f][prof] += 1
        for f in NUMBER_FIELDS:
            if getattr(e, f) is not None:
                present[f] += 1
        if e.weight_grams is not None:
            weights.append(float(e.weight_grams))
        topics.update({t for t in (sanitize_topic(x) for x in e.other_topics) if t})
    kept = Counter({t: n for t, n in topics.items() if n >= TOPIC_MIN_NOTES})
    return {
        "status": status,
        "profession_by_kind": _sorted(by_kind),
        "role_matrix": _sorted(matrix),
        "booleans": {
            f: {"n": bools[f], "pct": round(100 * bools[f] / ok, 1) if ok else 0.0}
            for f in BOOLEAN_FIELDS
        },
        "booleans_by_profession": {f: _sorted(c) for f, c in by_prof.items()},
        "values_present": {f: present[f] for f in NUMBER_FIELDS},
        "weight_grams": (
            {"min": min(weights), "median": statistics.median(weights), "max": max(weights)}
            if weights
            else None
        ),
        "topics": dict(list(_sorted(kept).items())[:TOPIC_TOP]),
    }


def build_notes_report(
    conn: sqlite3.Connection,
    patient_keys: Iterable[str],
    model: str = MODEL,
    prompt_version: str = PROMPT_VERSION,
) -> dict:
    report: dict[str, dict] = {}
    everything: list[dict] = []
    for key in patient_keys:
        records = _records(conn, key, model, prompt_version)
        everything.extend(records)
        report[key] = _aggregate(records)
    report["__total__"] = _aggregate(everything)  # config forbids keys starting with "__"
    return report


def _kv(d: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in d.items()) or "none"


def _num(v: float) -> str:
    return f"{v:.0f}" if float(v).is_integer() else f"{v:.1f}"


def format_notes_report(report: dict, usage: dict | None = None) -> str:
    lines = []
    if usage is not None:
        lines.append(
            f"tokens: input={int(usage['input_tokens'])} output={int(usage['output_tokens'])}"
        )
    for key, r in report.items():
        ok = r["status"]["ok"]
        lines.append(f"{key}:")
        lines.append("  status: " + _kv(r["status"]))
        lines.append("  profession x kind: " + _kv(r["profession_by_kind"]))
        lines.append("  note type | api role -> profession:")
        for row, n in r["role_matrix"].items():
            lines.append(f"    {row}: {n}")
        if not r["role_matrix"]:
            lines.append("    none")
        lines.append(
            f"  fields (of {ok} ok): "
            + ", ".join(f"{f}={v['n']} ({v['pct']}%)" for f, v in r["booleans"].items())
        )
        for f, c in r["booleans_by_profession"].items():
            lines.append(f"  {f} by profession: {_kv(c)}")
        lines.append("  values present: " + _kv(r["values_present"]))
        w = r["weight_grams"]
        lines.append(
            "  weight_grams: "
            + (f"min={_num(w['min'])} median={_num(w['median'])} max={_num(w['max'])}" if w else "none")
        )
        lines.append(f"  topics (in >={TOPIC_MIN_NOTES} notes): " + _kv(r["topics"]))
    return "\n".join(lines)
