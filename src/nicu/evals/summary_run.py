"""Send the invented stays to a model and score the summaries as the page would show them.

Answers are saved before the guard, so a saved file can be scored again for free after a
change to the guard or the checks. Each call is reserved against the cap before it is made.
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from nicu.evals.summary_cases import Case
from nicu.extract.runner import cost_usd
from nicu.summary import guard
from nicu.summary.prompt import PROMPT_VERSION
from nicu.summary.runner import _call
from nicu.summary.runner import estimate as estimate_one
from nicu.summary.schema import SummaryFacts, parse_summary


def estimate(cases: tuple[Case, ...], model: str, runs: int = 1) -> float:
    return runs * sum(estimate_one(model, c.inputs)[1] for c in cases)


def run(client, model: str, effort: str, cases: tuple[Case, ...], *, runs: int, max_usd: float,
        out_dir: Path) -> Path:
    now, usd, answers = datetime.now(UTC), 0.0, []
    for n in range(1, runs + 1):
        for case in cases:
            if usd + estimate_one(model, case.inputs)[1] > max_usd:
                continue
            status, facts, tin, tout = _call(client, model, case.inputs, effort)
            usd += cost_usd(model, tin, tout)
            answers.append({"case": case.id, "run": n, "status": status,
                            "raw": facts.model_dump() if facts else None})
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{now:%Y%m%d-%H%M%S}-{PROMPT_VERSION}-{model}-{effort}.json"
    path.write_text(json.dumps({
        "at": now.isoformat(), "model": model, "effort": effort, "prompt_version": PROMPT_VERSION,
        "runs": runs, "usd": usd, "answers": answers}, indent=1))
    return path


def _text(facts: SummaryFacts, section: str) -> str:
    names = type(facts).model_fields if section == "any" else (section,)
    return "\n".join(i.text for name in names for i in getattr(facts, name))


def score_case(case: Case, raw: dict | None) -> tuple[list[str], dict[str, int], int]:
    """(failed checks, guard drops, checks made). No answer fails every check."""
    if raw is None:
        return [f"no answer: {c.why}" for c in case.checks], {}, len(case.checks)
    facts, drops = guard.apply(parse_summary(json.dumps(raw)), case.inputs)
    failed = [f"{c.section} {'lacks' if c.must else 'has'} /{c.pattern}/: {c.why}"
              for c in case.checks if bool(re.search(c.pattern, _text(facts, c.section))) != c.must]
    return failed, {k: v for k, v in drops.items() if v}, len(case.checks)


def format_report(saved: dict, cases: tuple[Case, ...]) -> str:
    by_id = {c.id: c for c in cases}
    lines, right, total = [], 0, 0
    for a in saved["answers"]:
        if a["case"] not in by_id:
            continue
        failed, drops, made = score_case(by_id[a["case"]], a["raw"])
        right, total = right + made - len(failed), total + made
        lines.append(f"{a['case']} (run {a['run']}): {made - len(failed)}/{made}"
                     + (f"  dropped: {drops}" if drops else ""))
        lines += [f"    {f}" for f in failed]
    want = len(cases) * saved["runs"]
    head = [(f"prompt {saved['prompt_version']}, model {saved['model']}, effort {saved['effort']}, "
            f"cost ${saved['usd']:.2f}"), f"checks: {right}/{total}"]
    if len(saved["answers"]) < want:
        head.append(f"PARTIAL: {len(saved['answers'])} of {want} answers")
    return "\n".join([*head, "", *lines])
