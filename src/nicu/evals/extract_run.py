"""Send the extraction test set through the real runner and report the score.

The runner writes to a throwaway database, so the real one is never opened. Answers are saved
as given (before the guard) and scored after it, which is what the dashboard would show; a
saved file can be scored again at no cost after a change to the guard, scorer or answer keys.
"""

import json
import tempfile
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from nicu.evals.extract_score import FIELDS, OUTCOMES, Case, score_case
from nicu.extract.prompt import build_request
from nicu.extract.quotes import guard_details
from nicu.extract.runner import PendingNote, estimate_usd, run_extraction
from nicu.extract.schema import PROMPT_VERSION, parse_facts
from nicu.store.db import connect


def sent_text(text: str) -> str:
    return build_request("", text)["messages"][0]["content"]


def _notes(cases: Sequence[Case], runs: int) -> list[PendingNote]:
    return [PendingNote(f"run{n}", c.id, "v1", c.text) for n in range(1, runs + 1) for c in cases]


def estimate(cases: Sequence[Case], model: str, runs: int) -> float:
    return estimate_usd(_notes(cases, runs), model)


def run(client, model: str, cases: Sequence[Case], *, runs: int, max_usd: float, out_dir: Path,
        progress=None) -> Path:
    """Send every case `runs` times within `max_usd`; returns the saved answers file."""
    now = datetime.now(UTC)
    with tempfile.TemporaryDirectory() as tmp:
        conn = connect(Path(tmp))
        try:
            stats = run_extraction(conn, client, model, _notes(cases, runs), max_usd=max_usd,
                                   now=now, progress=progress)
            rows = conn.execute("SELECT patient_key, doc_id, raw_json FROM note_facts"
                                " ORDER BY patient_key, doc_id").fetchall()
        finally:
            conn.close()
    saved = {
        "at": now.isoformat(), "model": model, "prompt_version": PROMPT_VERSION, "runs": runs,
        "usd": stats.usd, "status": dict(stats.status), "not_sent": stats.not_sent,
        "answers": [{"case": r["doc_id"], "run": int(r["patient_key"][3:]),
                     "raw": json.loads(r["raw_json"]) if r["raw_json"] else None} for r in rows],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{now:%Y%m%d-%H%M%S}-{PROMPT_VERSION}-{model}.json"
    path.write_text(json.dumps(saved, indent=1))
    return path


def _line(label: str, n: Counter) -> str:
    asked = n["correct"] + n["wrong"] + n["missed"]
    pct = f"{100 * n['correct'] / asked:.0f}%" if asked else "-"
    return f"{label:<20} {pct:>5}  " + "  ".join(f"{o} {n[o]}" for o in OUTCOMES)


def format_report(saved: dict, cases: Sequence[Case], *, show_holdout: bool = False) -> str:
    by_id = {c.id: c for c in cases}
    splits = {"tune": Counter(), "holdout": Counter()}
    fields = {f: Counter() for f in FIELDS}
    problems: Counter = Counter()
    lost = 0
    for a in saved["answers"]:
        case = by_id.get(a["case"])
        if case is None:  # the case was removed since
            continue
        raw = parse_facts(json.dumps(a["raw"])) if a["raw"] is not None else None
        checks = score_case(case, guard_details(raw, case.text).facts if raw else None)
        for c in checks:
            splits[case.split][c.outcome] += 1
            fields[c.field][c.outcome] += 1
            if c.outcome != "correct" and (show_holdout or case.split == "tune"):
                problems[f"{case.id}: {c.field} {c.outcome}: {c.detail}"] += 1
        if raw:
            before = sum(c.outcome == "correct" for c in score_case(case, raw))
            lost += max(0, before - sum(c.outcome == "correct" for c in checks))
    runs = saved["runs"]
    out = [
        f"prompt {saved['prompt_version']}, model {saved['model']}, runs {runs}, cost ${saved['usd']:.2f}",
        "calls: " + ", ".join(f"{k}={v}" for k, v in sorted(saved["status"].items()) if v),
        "", _line("all", splits["tune"] + splits["holdout"]), _line("tuning cases", splits["tune"]),
        _line("held out", splits["holdout"]), "",
        *(_line(f, n) for f, n in fields.items()), "",
        f"right answers lost to the quote guard: {lost}",
    ]
    if len(saved["answers"]) < len(cases) * runs:
        out.insert(2, f"PARTIAL: {len(saved['answers'])} of {len(cases) * runs} answers")
    if problems:
        out += ["", "problems" + ("" if show_holdout else " (held-out cases not shown)") + ":"]
        out += [f"  {p}" + (f" [{n} of {runs} runs]" if runs > 1 else "")
                for p, n in sorted(problems.items())]
    return "\n".join(out)
