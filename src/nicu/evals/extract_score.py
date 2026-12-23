"""Score one extraction against an answer key.

A case lists the facts its note states. A field it leaves out must come back empty (except
author_role, scored only when given). Items list only the keys that matter; other keys are
free. Outcomes per item: correct, wrong (closest answer differs), missed, extra.

Events are open-ended, so only the listed ones are checked, by a key phrase in the quote. An
unlisted event is fine unless it is flagged for follow-up: that would be a false alarm.
"""

from dataclasses import dataclass, field

from nicu.derive.quotenorm import normalize_quote
from nicu.extract.schema import NoteFacts

LISTS = ("measurements", "feeds", "intakes", "idfs", "brady_events")
FIELDS = ("author_role", "measurements", "feeds", "feeding_order", "intakes", "idfs",
          "brady_status", "brady_events", "brady_kind", "respiratory_support", "events",
          "followup_details", "oral_total", "crib", "caffeine")
SINGLES = ("feeding_order", "respiratory_support", "oral_total", "crib", "caffeine")
_EMPTY = {"respiratory_support": "mode", "crib": "type", "caffeine": "status"}  # not_stated = none
OUTCOMES = ("correct", "wrong", "missed", "extra")

_BLANK = {
    "measurements": {},
    "feeds": {"volume_ml": None, "duration_min": None, "route": "not_stated", "milk": "not_stated"},
    "intakes": {"total_ml_24h": None, "ml_per_kg_24h": None},
    "idfs": {"readiness": None, "quality": None},
    "brady_events": {"count": None, "count_stated": False, "time_text": None,
                     "event_date_text": None, "period_text": None, "stimulation": "not_stated"},
    "feeding_order": {"cal_per_oz": None, "milk": "not_stated", "fortifier": "not_stated",
                      "route": "not_stated", "volume_ml_per_feed": None, "duration_min": None,
                      "ml_per_kg_day": None, "interval_hours": None},
    "oral_total": {"volume_ml": None, "percent": None, "period": "not_stated"},
    "crib": {},
    "caffeine": {"date_text": None},
}


@dataclass(frozen=True)
class Ev:
    quote: str
    key: str  # phrase that identifies the event in any quote of it
    categories: tuple[str, ...]  # any of these is right
    followup: bool
    due: str | None = None  # date or timing the answer must hold; "" means none; None: not scored
    topic: str | None = None


@dataclass(frozen=True)
class Case:
    id: str
    about: str  # what the case tests
    text: str
    expect: dict
    split: str = "tune"  # "holdout": scored, but its failures are not shown while tuning
    planned: tuple[str, ...] = ()  # facts to check once the schema has a field for them

    def quotes(self) -> list[str]:
        out = [i["quote"] for f in LISTS for i in self.expect.get(f, [])]
        out += [self.expect[f]["quote"] for f in SINGLES
                if self.expect.get(f)]
        return out + [e.quote for e in self.expect.get("events", [])]


@dataclass(frozen=True)
class Check:
    field: str
    outcome: str
    detail: str = field(default="", compare=False)


def answer_key(case: Case) -> NoteFacts:
    """The case's expected facts as a full, valid extraction."""
    e = case.expect
    order = e.get("feeding_order")
    lists = {f: [{**_BLANK[f], **i} for i in e.get(f, [])] for f in LISTS}
    for b in lists["brady_events"]:
        b["count_stated"] = b["count"] is not None
    return NoteFacts(
        author_role=e.get("author_role", "unknown"),
        **lists,
        feeding_order={**_BLANK["feeding_order"], **order} if order else None,
        brady_status=e.get("brady_status", "not_mentioned"),
        brady_none_quote=e.get("brady_none_quote"),
        respiratory_support=e.get("respiratory_support"),
        events=[{"category": x.categories[0], "needs_followup": x.followup, "quote": x.quote,
                 "due_text": x.due or None, "topic": x.topic or "other"}
                for x in e.get("events", [])],
        **{f: {**_BLANK[f], **e[f]} if e.get(f) else None for f in ("oral_total", "crib", "caffeine")},
    )


def _keys(item: dict) -> dict:
    return {k: v for k, v in item.items() if k not in ("quote", "kind")}


def _diff(want: dict, got: dict) -> dict:
    return {k: (v, got.get(k)) for k, v in _keys(want).items() if got.get(k) != v}


def _say(item: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in _keys(item).items() if v not in (None, "not_stated"))


def _items(name: str, wants: list[dict], gots: list[dict]) -> list[Check]:
    out, left = [], list(gots)
    todo = []
    for want in wants:  # exact answers first, so a near miss never takes one
        hit = next((g for g in left if not _diff(want, g)), None)
        if hit is None:
            todo.append(want)
        else:
            left.remove(hit)
            out.append(Check(name, "correct"))
    for want in todo:
        if not left:
            out.append(Check(name, "missed", f"expected {_say(want)}"))
            continue
        near = min(left, key=lambda g: len(_diff(want, g)))
        left.remove(near)
        diff = "; ".join(f"{k}: expected {a}, got {b}" for k, (a, b) in _diff(want, near).items())
        out.append(Check(name, "wrong", diff))
    return out + [Check(name, "extra", f"got {_say(g)} from “{g.get('quote', '')}”") for g in left]


def _same_event(want: dict, got: dict) -> bool:
    if want.get("time_text"):
        return want["time_text"] == got.get("time_text")
    a, b = normalize_quote(want["quote"]), normalize_quote(got["quote"])
    return a in b or b in a


def _kinds(wants: list[dict], gots: list[dict]) -> list[Check]:
    out = []
    for w in (w for w in wants if "kind" in w):
        got = next((g for g in gots if _same_event(w, g)), gots[0] if len(gots) == 1 else None)
        if got is None:
            out.append(Check("brady_kind", "missed", f"no event for “{w['quote']}”"))
        elif got.get("kind") == w["kind"]:
            out.append(Check("brady_kind", "correct"))
        else:
            out.append(Check("brady_kind", "wrong",
                             f"expected {w['kind']}, got {got.get('kind')}: “{w['quote']}”"))
    return out


def _details(w: Ev, found: list[dict]) -> list[Check]:
    if w.due is None and w.topic is None:
        return []
    def ok(g):
        due = (g.get("due_text") or "").lower()
        return (w.due is None or (w.due.lower() in due if w.due else not due)) and (
            w.topic is None or g.get("topic") == w.topic)
    if any(ok(g) for g in found):
        return [Check("followup_details", "correct")]
    got = "; ".join(f"{g.get('due_text')}/{g.get('topic')}" for g in found)
    return [Check("followup_details", "wrong" if found else "missed",
                  f"expected {w.due}/{w.topic}, got {got or 'nothing'}")]


def _events(wants: list[Ev], gots: list[dict]) -> list[Check]:
    out, seen = [], set()
    for w in wants:
        hits = [i for i, g in enumerate(gots) if normalize_quote(w.key) in normalize_quote(g["quote"])]
        seen.update(hits)
        found = [gots[i] for i in hits]
        flags = {g["needs_followup"] for g in found}
        out += _details(w, found)
        if not found:
            out.append(Check("events", "missed", f"expected “{w.quote}”"))
        elif w.followup not in flags or (not w.followup and True in flags):
            out.append(Check("events", "wrong", f"follow-up should be {w.followup}: “{w.quote}”"))
        elif not any(g["category"] in w.categories for g in found):
            got = ", ".join(sorted({g["category"] for g in found}))
            out.append(Check("events", "wrong", f"category {got} for “{w.quote}”"))
        else:
            out.append(Check("events", "correct"))
    return out + [Check("events", "extra", f"flagged for follow-up: “{g['quote']}”")
                  for i, g in enumerate(gots) if g["needs_followup"] and i not in seen]


def score_case(case: Case, facts: NoteFacts | None) -> list[Check]:
    """Checks for one answer; None (a failed call) misses everything."""
    e, got = case.expect, facts.model_dump() if facts is not None else {}
    out = []
    for name in ("author_role", "brady_status"):
        want = e.get(name, "not_mentioned" if name == "brady_status" else None)
        if want is None:
            continue
        ok = got.get(name) == want
        out.append(Check(name, "correct" if ok else "wrong" if got else "missed",
                         "" if ok else f"expected {want}, got {got.get(name)}"))
    for name in LISTS:
        out += _items(name, e.get(name, []), got.get(name) or [])
    out += _kinds(e.get("brady_events", []), got.get("brady_events") or [])
    for name in SINGLES:
        one = got.get(name)
        if one and one.get(_EMPTY.get(name)) == "not_stated":
            one = None
        out += _items(name, [e[name]] if e.get(name) else [], [one] if one else [])
    return out + _events(e.get("events", []), got.get("events") or [])
