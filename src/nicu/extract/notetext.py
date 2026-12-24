"""Two things code reads from a note's own words when the notes AI leaves them open or mixes them up.

note_role: a nursing "End of Shift Note" is by a nurse even when it names no author.
bed_from_history: a doctor's daily note repeats its physical exam lines for days, so when the
interval history at the top names one other bed, the history wins over the exam line.
"""

import re

_SHIFT_NOTE = re.compile(r"\bend of shift note\b", re.IGNORECASE)
_HISTORY = re.compile(r"INTERVAL HISTORY:(.*?)PHYSICAL EXAM:(.*?)(?:\n[^\n|]*(?:LAB RESULTS|PLAN|ASSESSMENT)[^\n]*:|\Z)",
                      re.IGNORECASE | re.DOTALL)
_BEDS = {"open_crib": re.compile(r"\bopen crib\b", re.IGNORECASE),
         "isolette": re.compile(r"\bisolette\b", re.IGNORECASE)}


def note_role(role: str, text: str) -> str:
    return "nurse" if role == "unknown" and _SHIFT_NOTE.search(text) else role


def bed_from_history(bed: str, quote: str, text: str) -> tuple[str, str] | None:
    """(bed, its line) when `quote` is an exam line and the history names one other bed."""
    m = _HISTORY.search(text)
    if m is None or bed not in _BEDS:
        return None
    flat = " ".join(quote.lower().split())
    if not flat or flat not in " ".join(m[2].lower().split()):
        return None
    named = [b for b, rx in _BEDS.items() if rx.search(m[1])]
    if len(named) != 1 or named[0] == bed:
        return None
    line = next(x for x in m[1].splitlines() if _BEDS[named[0]].search(x))
    return named[0], line.strip()
