"""Quote guard: every extracted item must quote the note verbatim, or it is dropped.

Normalization (both sides): strip invisible format characters, poison fraction and
superscript characters (so NFKC can never turn "1½" into "11"), NFKC, unify quotes and
dashes, casefold, collapse whitespace. HTML entities are decoded once, on the model's
side only (quotes and text fields), because the prompt escapes <, > and & and the note
text itself is already plain text.

Matching is word-bounded and never starts or ends inside a number token (digits joined
by , . : or /), so "850 g" never matches inside "1,850 g". The numbers an item states
must appear in its own quote as whole tokens followed by the right unit and inside
plausible ranges; bradycardia counts must agree with the quote. Free-text fields shown
on the dashboard must appear as whole tokens inside the item's own quote.

facts-v2 rules (task 14a):
- Weights are judged on their metric number only: a parenthetical lb/oz conversion next
  to a g or kg number is fine; lb/oz without a metric number is not. A weight whose
  number follows "change", "gained", "loss", "lost" (3 words before it) is a change.
- A feed or order route other than not_stated needs a route word in its quote (gavage,
  NG, OG, tube, breast, bottle, ...); otherwise it becomes not_stated ("pump" is none).
- IDFS scores: the quote names IDFS, readiness or quality; readiness 1-5, quality 1-5,
  each number in the quote (after its word when the word is there).
- Feeding order: every number stated with its unit (cal, mL, min, mL/kg/day, q<N>h or
  every N hours); a unit-less per-feed volume only in the exact order-line pattern
  "; <N>; Infuse Over (min): <M>", with an optional "Every <H> Hrs;" between them.
- Intake: the quote says "total"; numbers in the quote; for "A(B)" cell pairs the total
  and mL/kg must be one pair.
- Brady: brady_status none_reported needs brady_none_quote verbatim in the note with a
  negation phrase, else it becomes not_mentioned. count_stated False means count None.
  event_date_text and time_text are grounded in the quote. A period_text recognized as
  longer than 24 hours drops the row; one that is not a time span is nulled.

Drop reasons (guard_details): every dropped item gets exactly one reason from REASONS,
counted per field family (FAMILIES). Every nulled field counts in its family (as
"ungrounded_text", or "period_not_time_span" for a period that is not a time span) and
in ungrounded_by_field. A none_reported status that fails is counted as
"status_unverified" (family brady, drop key brady_status). Reasons are diagnostics only:
they are computed on the same checks, in the same order, as acceptance.

Privacy: nothing here logs, prints or raises note or quote text; counts are keyed by
fixed names only.
"""

import html
import json
import math
import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, field

from nicu.derive.brady import period_is_short
from nicu.extract.schema import NoteFacts

MIN_QUOTE_ALNUM = 8
MIN_QUOTE_WORDS = 2
MIN_NONE_QUOTE_ALNUM = 5  # brady_none_quote only ("No A/B/D's")
LIST_FIELDS = ("feeds", "brady_events", "measurements", "events", "idfs", "intakes")
SINGLE_FIELDS = ("respiratory_support", "feeding_order", "oral_total", "crib", "caffeine")
STATUS = "brady_status"  # drop key: a none_reported status that could not be verified
# Displayed free-text fields that must appear inside their item's own quote.
GROUNDED_TEXT = {"brady_events": ("time_text", "event_date_text", "period_text"),
                 "events": ("due_text",), "caffeine": ("date_text",)}
UNGROUNDED = "ungrounded_fields"
MAX_ORAL_ML = 1000  # a whole day by mouth
VOLUME_NULLED = "volume_ml_per_feed:"  # internal marker: a feeding-order volume nulled
DUPLICATES = "duplicates"
# Drop reasons: fixed vocabulary, per field family. period_out_of_scope: the guard drops
# rows whose period is recognized as longer than 24 hours; the derived report adds the
# kept brady rows that the tracker still excludes for their period.
FAMILIES = ("measurements", "feeds", "brady", "events", "resp", "idfs", "feeding_order",
            "intakes", "oral_total", "crib", "caffeine")  # fmt: skip
FAMILY_OF = {"measurements": "measurements", "feeds": "feeds", "brady_events": "brady",
             "events": "events", "respiratory_support": "resp", "idfs": "idfs",
             "feeding_order": "feeding_order", "intakes": "intakes", "oral_total": "oral_total", "crib": "crib",
             "caffeine": "caffeine", STATUS: "brady"}
REASONS = (
    "quote_not_in_note", "quote_too_short", "number_not_in_quote", "unit_missing",
    "unit_mismatch", "out_of_range", "lb_oz_unsupported", "negated", "count_mismatch",
    "period_out_of_scope", "ungrounded_text", "weight_change", "label_missing",
    "pair_mismatch", "status_unverified", "period_not_time_span", "ungrounded_qualifier",
    "date_not_captured", "row_span",
)  # fmt: skip
# Reasons that null a field on a kept item (not item drops).
NULLING_REASONS = ("ungrounded_text", "period_not_time_span")
UNGROUNDED_FIELDS = ("time_text", "event_date_text", "period_text", "route", "count", "due_text",
                     "date_text")
MAX_BRADY_COUNT = 50
RANGES = {
    "weight_g": (300.0, 8000.0),
    "length_cm": (20.0, 80.0),
    "head_cm": (18.0, 45.0),
    "volume_ml": (0.5, 300.0),
    "duration_min": (1.0, 120.0),
    "readiness": (1.0, 5.0),
    "quality": (1.0, 5.0),
    "cal_per_oz": (19.0, 30.0),
    "volume_ml_per_feed": (1.0, 300.0),
    "order_duration_min": (1.0, 240.0),
    "ml_per_kg_day": (20.0, 250.0),
    "interval_hours": (1.0, 12.0),
    "total_ml_24h": (5.0, 1500.0),
    "ml_per_kg_24h": (5.0, 300.0),
}

_POISON = "�"
_UNIFY = str.maketrans(
    {
        "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'", "´": "'",
        "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
        "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
    }
)
_EDGE_PUNCT = ".,;:"
# A number token: digits (or poisoned characters) joined by , . : or / with no spaces.
_TOKEN = re.compile(r"[0-9�]+(?:[.,:/][0-9�]+)*")
_PLAIN_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_RATE = r"(?!\s*(?:/|per\b)\s*(?:kg|day|d|24\s*h|hr|hrs|hour|h)\b)"
_UNITS = {
    "g": re.compile(r"\s*(?:g|gm|gms|gram|grams)(?![a-z])" + _RATE),
    "kg": re.compile(r"\s*(?:kg|kgs|kilogram|kilograms)(?![a-z])" + _RATE),
    "ml": re.compile(r"\s*(?:ml|mls|cc)(?![a-z])" + _RATE),
    "min": re.compile(r"\s*(?:min|mins|minute|minutes)(?![a-z])"),
    "cm": re.compile(r"\s*(?:cm|cms)(?![a-z])"),
}
# Any unit-like word right after a number (diagnosis only: "stated with another unit").
_ANY_UNIT = re.compile(
    r"\s*(?:g|gm|gms|gram|grams|kg|kgs|kilogram|kilograms|ml|mls|cc|l|dl|min|mins|minute|"
    r"minutes|cm|cms|mm|m|h|hr|hrs|hour|hours|s|sec|secs|%|lb|lbs|oz|cal|cals|kcal|kcals)"
    r"(?![a-z])"
)
_IMPERIAL = re.compile(r"(?<![a-z])(?:lb|lbs|oz|ounce|ounces|pound|pounds)(?![a-z])")
_SLASHED = r"a/b/d'?s?|a/b'?s?|b/d'?s?|abd'?s?"  # A/B/D, A/B, B/D, ABD (+ 's)
_EVENT_NOUN = (r"(?:brady\w*|apnea\w*|apnoea\w*|apneic|events?|episodes?|spells?|"
               + _SLASHED + r"|desat\w*)")
_NEGATION = re.compile(
    r"\bno\s+(?:\w+\s+)?" + _EVENT_NOUN + r"(?![a-z])"
    r"|\bnone\b|\bden(?:y|ies|ied)\b"
)
# brady_status none_reported: the none quote must hold one of these phrases.
_NONE_PHRASE = re.compile(r"\bno\s+(?:\w+\s+)?" + _EVENT_NOUN + r"(?![a-z])|\bnone\b")
_EVENT_FAMILY = re.compile(r"(?<![a-z])" + _EVENT_NOUN + r"(?![a-z])")
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10}
_NUM = r"(\d+|" + "|".join(_WORDS) + r")"
_COUNT_PATTERNS = (
    re.compile(r"(?<![\w.,:/])" + _NUM + r"\s+((?:[a-z][a-z-]*\s+){0,3}?)" + _EVENT_NOUN + r"\b"),
    re.compile(_EVENT_NOUN + r"\s*(?:[x×]|:|=)\s*(\d+)(?![\w]|[.,:/]\d)"),
    re.compile(r"(?<![\w.,:/])[x×]\s*(\d+)(?![\w]|[.,:/]\d)"),
    re.compile(r"(?<![\w.,:/])(\d+)\s*[x×](?![a-z0-9])"),
)
# Words that may not sit between a count and its event term: negations, number words and
# time units ("2 days of brady", "3 and no more B/D").
_COUNT_BLOCKERS = frozenset({
    "no", "not", "none", "nor", "never", "without", "denies", "denied", "deny", "and", "or",
    "hour", "hours", "hr", "hrs", "day", "days", "week", "weeks", "min", "mins", "minutes",
    "minute", "shift", "shifts", "night", "nights", "of", "since", "per", "every", *_WORDS,
})
_ALPHA_WORD = re.compile(r"[a-z]+")
# A weight whose clause says one of these before the number is not today's weight.
_CHANGE_WORDS = frozenset({
    "change", "changed", "changes", "gain", "gained", "gains", "loss", "lost", "losses",
    "birth", "bw", "dosing", "up", "down", "increase", "increased", "decrease", "decreased",
    "previous", "previously", "prior",
})  # fmt: skip
_PREVIOUS_WORDS = frozenset({"previously", "previous", "prior", "was", "from"})
# Clause boundaries inside a normalized quote: ; and , or . that are not inside a number.
_CLAUSE = re.compile(r";|(?<!\d),|,(?!\d)|(?<!\d)\.|\.(?!\d)| - ")
# Negation scope: clauses split at , ; : . and " - " (not inside numbers or clock times).
_NEG_CLAUSE = re.compile(r";|(?<!\d):|:(?!\d)|(?<!\d),|,(?!\d)|(?<!\d)\.|\.(?!\d)| - ")
# Clauses for brady negations also split on ":" (a label and its value).
_STATUS_CLAUSE = re.compile(r"[;:]|(?<!\d)\.|\.(?!\d)| - ")
_SENTENCE = re.compile(r";|(?<!\d)\.|\.(?!\d)")
_BRADY_FAMILY = (r"(?<![a-z])(?:brady\w*|a/b/d'?s?|a/b'?s?|b/d'?s?|abd'?s?|apnea\w*|apnoea\w*|"
                 r"apneic|desat\w*|spells?)(?![a-z])")
_FAMILY_RX = re.compile(_BRADY_FAMILY)
_FAMILY_NEGATION = re.compile(r"\bno\s+(?:\w+\s+)?" + _BRADY_FAMILY)
_FAMILY_NONE = re.compile(_BRADY_FAMILY + r"[^.;:]*:\s*none\b")
_BARE_NONE = re.compile(r"\bno\s+(?:\w+\s+)?(?:events?|episodes?)\b")
_STATUS_WORDS = re.compile(r"room air|\bra\b|\bvss\b|\bstable\b|\bresp\w*|\bo2\b|" + _BRADY_FAMILY)
_NOT_BRADY = re.compile(r"\b(?:emesis|concerns?|family|parents?|mom|mob|crying|pain|falls?|"
                        r"medications?|meds|prematurity|caffeine)\b")
# A calendar date in a brady quote ("12/13", "12-13", "12/13/26", "Dec 13"); hyphen ranges
# before an event noun ("1-2 B/D's") are counts, not dates.
_DATE = re.compile(
    r"(?<![\w/:.])\d{1,2}/\d{1,2}(?:/\d{2,4})?(?![\w/:])"
    r"|(?<![\w/:.-])\d{1,2}-\d{1,2}(?:-\d{2,4})?(?![\w/:-])(?!\s*(?:x\b|times\b|"
    + _EVENT_NOUN[3:-1] + r"))"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b"
)
_SINCE = re.compile(r"\bsince\b(?!\s+(?:midnight|last\s+(?:night|evening)|this\s+morning))")
_IDFS_WORDS = re.compile(r"\bidfs\b")
_IDFS_SCORE = re.compile(
    r"\bidfs\s*(readiness|quality)\s*(?:score\s*)?[:=-]?\s*(\d)(?![\d/]|[.,]\d)(?!\s*-\s*\d)"
)
_INTAKE_LABEL = r"24\s*-?\s*(?:hours?|hrs?|h)\s*total"
_INTAKE_PAIR = re.compile(
    _INTAKE_LABEL + r"\s*(?:\|\s*|:\s*)?(\d+(?:\.\d+)?)\s*\(\s*(\d+(?:\.\d+)?)\s*\)"
)
_INTAKE_LABEL_RX = re.compile(_INTAKE_LABEL)
_INTAKE_ROW_LABEL = re.compile(r"(?<![a-z])(?:ng|gt|po|intake)(?![a-z])|ml/kg")
_CELL_PAIR = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*\(\s*(\d+(?:\.\d+)?)\s*\)\s*$")
SHIFT_SUM_TOLERANCE_ML = 1.0
TOTAL_HEADING_LINES = 8  # how far above a table row its "Shift | ..." heading may be
_ROUTE_WORDS = {
    "tube": re.compile(r"(?<![a-z])(?:gavage|ng|og|ngt|ogt|nj|tube|tubes|nasogastric|"
                       r"orogastric|g-tube|gt|gastrostomy)(?![a-z])"),
    "breast": re.compile(r"(?<![a-z])breast\w*"),
    "bottle": re.compile(r"(?<![a-z])bottle\w*"),
}
_CAL = re.compile(r"\s*-?\s*(?:k?cals?|calories?)(?![a-z])(?!\s*(?:/|per\b)\s*kg)")
_ML_PER_KG = re.compile(r"\s*(?:ml|mls|cc)\s*(?:/|per\b)\s*kg(?![a-z])")
# A bare per-feed volume written just before the label "Infuse Over (min)".
_BARE_VOLUME = re.compile(
    r"(?<![\d.,:/])(\d+(?:\.\d+)?)(?![\d.,:/])\s*;?\s*infuse\s+over\b"
)
_ORDER_LINE = re.compile(
    r";\s*(\d+(?:\.\d+)?)\s*;(?:\s*every\s+\d+(?:\.\d+)?\s*(?:hours|hour|hrs|hr|h)\s*;)?"
    r"\s*infuse over \(min\):\s*(\d+(?:\.\d+)?)(?![\d.,:/])"
)
_INTERVAL = re.compile(
    r"(?<![a-z])q\s*(\d+(?:\.\d+)?)(?:\s*(?:hours|hour|hrs|hr|h))?(?![a-z0-9.,:/])"
    r"|\bevery\s+(\d+(?:\.\d+)?)\s*(?:hours|hour|hrs|hr|h)(?![a-z])"
)
_PAIR = re.compile(r"(?<![\d.,:/])(\d+(?:\.\d+)?)\s*\(\s*(\d+(?:\.\d+)?)\s*\)")
_TOTAL = re.compile(r"\btotal\b")
# period_text: recognized as longer than 24 hours, or as a time span at all.
_LONG_PERIOD = re.compile(
    r"\b(?:weeks?|wks?|months?|admission|birth|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday)\b|\bdays\b|\bsince\s+\d"
)
_PERIOD_NUMBER = re.compile(r"(\d+)\s*(hours?|hrs?|h|days?)\b")
_TIME_SPAN = re.compile(
    r"\b(?:hours?|hrs?|h|nights?|overnight|shifts?|today|tonight|yesterday|morning|"
    r"afternoon|evening|midnight|noon|days?|am|pm)\b|\d+\s*h\b"
)


def normalize(text: str) -> str:
    """Normalize note or quote text for comparison. Never decodes HTML entities."""
    out = []
    for c in text:
        cat = unicodedata.category(c)
        if cat == "Cf":  # soft hyphen, zero-width characters
            continue
        out.append(_POISON if cat == "No" or c == "⁄" else c)
    text = unicodedata.normalize("NFKC", "".join(out)).translate(_UNIFY).casefold()
    return " ".join(text.split())


def _model_text(text: str) -> str:
    """Model output (quotes, text fields): decode entities once, then normalize."""
    return normalize(html.unescape(text))


class _Text:
    """A normalized text with the spans of its number tokens."""

    __slots__ = ("ends", "lines", "norm", "starts")

    def __init__(self, norm: str):
        self.norm = norm
        self.lines = None  # the note's lines (as _Text), set for the note side only
        spans = [m.span() for m in _TOKEN.finditer(norm)]
        self.starts = [s for s, _ in spans]
        self.ends = [e for _, e in spans]

    def inside_token(self, pos: int) -> bool:
        i = bisect_right(self.starts, pos - 1) - 1  # last token starting before pos
        return i >= 0 and self.ends[i] > pos

    def __repr__(self) -> str:
        return f"_Text(chars={len(self.norm)})"


def _find(needle: str, hay: _Text) -> int:
    """Start of the first word- and number-bounded occurrence of needle, or -1."""
    text = hay.norm
    start = text.find(needle)
    while start != -1:
        end = start + len(needle)
        left_ok = start == 0 or not (needle[0].isalnum() and text[start - 1].isalnum())
        right_ok = end == len(text) or not (needle[-1].isalnum() and text[end].isalnum())
        if left_ok and right_ok and not hay.inside_token(start) and not hay.inside_token(end):
            return start
        start = text.find(needle, start + 1)
    return -1


def _contains(needle: str, hay: _Text) -> bool:
    return _find(needle, hay) >= 0


def _locate(quote_n: str, note: _Text) -> tuple[str, str, int] | None:
    """(the note line holding the quote, the previous non-empty line, quote start in the
    line), or None when no single line holds it."""
    previous = ""
    for line in note.lines or ():
        pos = _find(quote_n, line)
        if pos >= 0:
            return line.norm, previous, pos
        if line.norm:
            previous = line.norm
    return None


def _quote_or_reason(quote: object, min_alnum: int = MIN_QUOTE_ALNUM) -> tuple[str | None, str | None]:
    """(normalized quote, None), or (None, reason) when it is unusable."""
    if not isinstance(quote, str):
        return None, "quote_too_short"
    q = _model_text(quote).rstrip(_EDGE_PUNCT).rstrip()
    if _POISON in q:  # fractions/superscripts never verify against the note
        return None, "quote_not_in_note"
    if sum(c.isalnum() for c in q) < min_alnum:
        return None, "quote_too_short"
    if sum(any(c.isalnum() for c in w) for w in q.split()) < MIN_QUOTE_WORDS:
        return None, "quote_too_short"
    return q, None


def _clean_quote(quote: object) -> str | None:
    """The normalized quote, or None when it is unusable (too short, poisoned, not text)."""
    return _quote_or_reason(quote)[0]


def _quote_check(quote: object, note: "_Text", min_alnum: int = MIN_QUOTE_ALNUM
                 ) -> tuple[str | None, str | None]:
    """(normalized quote, None) when it is usable and in the note, else (None, reason)."""
    q, reason = _quote_or_reason(quote, min_alnum)
    if q is None:
        return None, reason
    if not _contains(q, note):
        return None, "quote_not_in_note"
    return q, None


def _verify_text(quote: object, note: _Text) -> bool:
    q = _clean_quote(quote)
    return q is not None and _contains(q, note)


def verify(quote: str, note_text: str) -> bool:
    """True when the normalized quote (8+ letters/digits, 2+ words) is in the normalized note."""
    if not isinstance(note_text, str):
        return False
    return _verify_text(quote, _Text(normalize(note_text)))


# --- numbers in quotes -------------------------------------------------------------
def _parse_token(token: str) -> float | None:
    if _THOUSANDS.fullmatch(token):
        return float(token.replace(",", ""))
    if _PLAIN_NUMBER.fullmatch(token):
        return float(token)
    return None


def _numbers_with_unit_at(quote_n: str, unit: str) -> list[tuple[float, int]]:
    """(value, start offset) of every number token followed directly by `unit`."""
    found = []
    for m in _TOKEN.finditer(quote_n):
        value = _parse_token(m.group())
        if value is not None and _UNITS[unit].match(quote_n, m.end()):
            found.append((value, m.start()))
    return found


def _numbers_with_unit(quote_n: str, unit: str) -> list[float]:
    return [value for value, _ in _numbers_with_unit_at(quote_n, unit)]


def _in_range(name: str, value: float) -> bool:
    low, high = RANGES[name]
    return math.isfinite(value) and low <= value <= high


def _same(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def _number_reason(quote_n: str, value: float, kilo: bool = False) -> str:
    """Why a stated value was not found with its unit (diagnosis only, never acceptance):
    number_not_in_quote, unit_mismatch (another unit or a rate follows) or unit_missing.
    With kilo, a token equal to value / 1000 followed by a unit-like word also counts."""
    found = mismatch = False
    for m in _TOKEN.finditer(quote_n):
        n = _parse_token(m.group())
        if n is None:
            continue
        unit_follows = _ANY_UNIT.match(quote_n, m.end()) is not None
        if _same(n, value):
            found = True
            mismatch = mismatch or unit_follows
        elif kilo and unit_follows and _same(n * 1000, value):
            found = mismatch = True
    if not found:
        return "number_not_in_quote"
    return "unit_mismatch" if mismatch else "unit_missing"


def _stated_reason(value: float | None, quote_n: str, name: str, unit: str) -> str | None:
    if value is None:
        return None
    if not _in_range(name, value):
        return "out_of_range"
    if any(_same(n, value) for n in _numbers_with_unit(quote_n, unit)):
        return None
    return _number_reason(quote_n, value)


def _clause_prefix(quote_n: str, start: int) -> str:
    """The text of the clause before `start` (clauses end at ; and , or . outside numbers)."""
    cut = max((m.end() for m in _CLAUSE.finditer(quote_n, 0, start)), default=0)
    return quote_n[cut:start]


def _preceded_by(quote_n: str, start: int, words: frozenset) -> bool:
    return bool(set(_ALPHA_WORD.findall(_clause_prefix(quote_n, start))) & words)


def _is_change(quote_n: str, start: int) -> bool:
    """True when the number's clause says, before it, that it is a change, a birth or
    dosing weight or an earlier value: not today's weight."""
    return _preceded_by(quote_n, start, _CHANGE_WORDS)


def _weight_reason(value: float, quote_n: str) -> str | None:
    """A weight is judged on its metric number only: a parenthetical lb/oz conversion next
    to a g or kg number is fine, a quote with lb/oz and no metric number is not."""
    grams = _numbers_with_unit_at(quote_n, "g")
    kilos = [(n * 1000, start) for n, start in _numbers_with_unit_at(quote_n, "kg")]
    if _IMPERIAL.search(quote_n) and not (grams or kilos):
        return "lb_oz_unsupported"
    if not _in_range("weight_g", value):
        return "out_of_range"
    hits = [start for n, start in grams + kilos if _same(n, value)]
    if not hits:
        return _number_reason(quote_n, value, kilo=True)
    if all(_is_change(quote_n, start) for start in hits):
        return "weight_change"
    return None


def _event_negated(quote_n: str) -> bool:
    """A counted row is negated when its event term sits in a negated clause. A clause
    that names an event term with a stated count and holds no negation keeps the row, even
    when another clause negates a different term ("B/D x 2, no apnea, self resolved")."""
    if not _NEGATION.search(quote_n):
        return False
    return not any(
        _EVENT_FAMILY.search(c) and not _NEGATION.search(c) and _stated_counts(c)
        for c in _NEG_CLAUSE.split(quote_n)
    )


def _brady_reason(item, quote_n: str) -> str | None:
    count = item.count
    if not item.count_stated:
        # a count given as "not stated" is blanked by _check_brady; the event itself is kept
        return "negated" if _NEGATION.search(quote_n) else None
    if count is None:
        return "count_mismatch"
    if not 0 < count <= MAX_BRADY_COUNT:
        return "out_of_range"
    if _event_negated(quote_n):
        return "negated"
    stated = _stated_counts(quote_n)
    return None if not stated or count in stated else "count_mismatch"


def _clause_has_family(quote_n: str, pos: int) -> bool:
    starts = [0, *(m.end() for m in _CLAUSE.finditer(quote_n))]
    cut = max(c for c in starts if c <= pos)
    end = next((m.start() for m in _CLAUSE.finditer(quote_n, pos)), len(quote_n))
    return bool(_EVENT_FAMILY.search(quote_n[cut:end]))


def _stated_counts(quote_n: str) -> set[int]:
    """Counts the quote states for events: a number (digits or one..ten) before an event
    noun, "noun x N" / "noun: N", or a bare "x N" / "N x" in a clause with an event noun."""
    stated = set()
    for i, pattern in enumerate(_COUNT_PATTERNS):
        for m in pattern.finditer(quote_n):
            if i >= 2 and not _clause_has_family(quote_n, m.start()):
                continue  # a dose or feed multiplier, not an event count
            word = m.group(1)
            if i == 0 and any(w in _COUNT_BLOCKERS for w in m.group(2).split()):
                continue
            stated.add(_WORDS[word] if word in _WORDS else int(word))
    return stated


def _tokens(quote_n: str) -> list[tuple[float, int, int]]:
    """(value, start, end) of every parseable number token."""
    out = []
    for m in _TOKEN.finditer(quote_n):
        value = _parse_token(m.group())
        if value is not None:
            out.append((value, m.start(), m.end()))
    return out


def _token_reason(value: float | None, quote_n: str, name: str) -> str | None:
    """Range, then the value must be a whole number token of the quote."""
    if value is None:
        return None
    if not _in_range(name, value):
        return "out_of_range"
    return None if any(_same(n, value) for n, _, _ in _tokens(quote_n)) else "number_not_in_quote"


def _score_reason(value: float | None, name: str, scores: dict[str, set[int]]) -> str | None:
    """An IDFS score: in range, and the digit right after its own "IDFS <name>" label."""
    if value is None:
        return None
    if not _in_range(name, value):
        return "out_of_range"
    return None if any(_same(n, value) for n in scores[name]) else "number_not_in_quote"


def _idfs_reason(item, quote_n: str) -> str | None:
    if not _IDFS_WORDS.search(quote_n):
        return "label_missing"
    if item.readiness is None and item.quality is None:
        return "number_not_in_quote"
    scores: dict[str, set[int]] = {"readiness": set(), "quality": set()}
    for m in _IDFS_SCORE.finditer(quote_n):
        scores[m.group(1)].add(int(m.group(2)))
    return _score_reason(item.readiness, "readiness", scores) or _score_reason(
        item.quality, "quality", scores
    )


def _pattern_reason(value: float | None, quote_n: str, name: str, found: list[float]) -> str | None:
    """Range, then the value must be one of `found` (numbers with their unit or pattern)."""
    if value is None:
        return None
    if not _in_range(name, value):
        return "out_of_range"
    if any(_same(n, value) for n in found):
        return None
    return _number_reason(quote_n, value)


def _followed_by(quote_n: str, unit: re.Pattern) -> list[float]:
    return [n for n, _, end in _tokens(quote_n) if unit.match(quote_n, end)]


def _calories(quote_n: str) -> list[float]:
    """Calorie numbers, except earlier ones ("previously/prior/was/from 24 cal")."""
    return [n for n, start, end in _tokens(quote_n)
            if _CAL.match(quote_n, end) and not _preceded_by(quote_n, start, _PREVIOUS_WORDS)]


def _order_volume_reason(item, quote_n: str) -> str | None:
    """Why volume_ml_per_feed is not stated in the quote (None when it is or is absent):
    with a unit, or as the bare number right before "Infuse Over"."""
    if item.volume_ml_per_feed is None:
        return None
    line = [float(m.group(1)) for m in _ORDER_LINE.finditer(quote_n)]
    bare = [float(m.group(1)) for m in _BARE_VOLUME.finditer(quote_n)]
    volumes = _numbers_with_unit(quote_n, "ml") + line + bare
    return _pattern_reason(item.volume_ml_per_feed, quote_n, "volume_ml_per_feed", volumes)


def _order_reason(item, quote_n: str) -> str | None:
    line = [(float(m.group(1)), float(m.group(2))) for m in _ORDER_LINE.finditer(quote_n)]
    minutes = _numbers_with_unit(quote_n, "min") + [m for _, m in line]
    intervals = [float(m.group(1) or m.group(2)) for m in _INTERVAL.finditer(quote_n)]
    return (
        _pattern_reason(item.cal_per_oz, quote_n, "cal_per_oz", _calories(quote_n))
        or _pattern_reason(item.duration_min, quote_n, "order_duration_min", minutes)
        or _pattern_reason(item.ml_per_kg_day, quote_n, "ml_per_kg_day",
                           _followed_by(quote_n, _ML_PER_KG))
        or _pattern_reason(item.interval_hours, quote_n, "interval_hours", intervals)
    )  # fmt: skip


def _shift_row_reason(total, per_kg, quote_n: str) -> str | None:
    """Second layout: a data row "NG/GT(mL/kg) | a(b) | c(d) | e(f) | g(h)" whose row label
    names an intake and whose fourth pair is the sum of three shift pairs (g = a + c + e,
    within 1 mL): the total is g(h). None when accepted, else the reason."""
    cells = quote_n.split("|")
    if not _INTAKE_ROW_LABEL.search(cells[0]):
        return "label_missing"
    pairs = [m and (float(m.group(1)), float(m.group(2)))
             for m in (_CELL_PAIR.match(c) for c in cells[1:])]
    for i in range(len(pairs) - 3):
        window = pairs[i:i + 4]
        if None in window:
            continue
        g, h = window[3]
        if (abs(sum(a for a, _ in window[:3]) - g) <= SHIFT_SUM_TOLERANCE_ML
                and (total is None or _same(g, total)) and (per_kg is None or _same(h, per_kg))):
            return None
    return "pair_mismatch"


def _day_total_cell(quote_n: str, lines: list | None) -> tuple[float, float] | None:
    """Third layout: the (mL, mL/kg) under the first "24 Hour Total" heading for the quoted row.

    The heading is the note's own "Shift | 0700-1459 | ... | 24 Hour Total | ..." line just above
    the row. Tables list the finished day first and today second, so only the first total
    counts; when it is the only one, the last shift before it must be filled in (else the day
    is unfinished). The quote must start the row and reach that cell."""
    for i, line in enumerate(lines or []):
        if not line.norm.startswith(quote_n):
            continue
        row = [c.strip() for c in line.norm.split("|")]
        for head in reversed(lines[max(0, i - TOTAL_HEADING_LINES):i]):
            cols = [c.strip() for c in head.norm.split("|")]
            if cols[0] != "shift" or "24 hour total" not in cols:
                continue
            at = cols.index("24 hour total")
            if len(row) != len(cols) or quote_n.count("|") < at:
                break
            if cols.count("24 hour total") == 1 and not row[at - 1]:
                break
            m = _CELL_PAIR.match(row[at])
            return (float(m.group(1)), float(m.group(2))) if m else None
    return None


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.split("|")]


def day_total_intake(text: str) -> tuple[float, float | None, str] | None:
    """(mL, mL/kg or None, table row) for the finished day of a note's intake table, read by code.

    For notes whose table the notes AI skipped. The row is the intake "Shift Total", above
    OUTPUT, and the total is the one under the first "24 Hour Total" heading, with the same rules
    as _day_total_cell. A total no baby could take (a charting slip) is refused by its mL/kg; a
    table without mL/kg needs its own weight row for that check."""
    lines = (text or "").split("\n")
    norms = [normalize(line) for line in lines]
    for i, line in enumerate(norms):
        cols = _cells(line)
        if cols[0] != "shift" or "24 hour total" not in cols:
            continue
        at = cols.index("24 hour total")
        table = []
        for j in range(i + 1, min(i + 1 + 2 * TOTAL_HEADING_LINES, len(lines))):
            table.append((j, _cells(norms[j])))
        out = next((n for n, (_, c) in enumerate(table) if c[0] == "output"), len(table))
        row = next(((j, c) for j, c in table[:out] if c[0].startswith("shift total")), None)
        if row is None or len(row[1]) != len(cols):
            continue
        if cols.count("24 hour total") == 1 and not row[1][at - 1]:
            continue  # the only day is unfinished
        cell = row[1][at]
        if m := _CELL_PAIR.match(cell):
            total, per_kg = float(m.group(1)), float(m.group(2))
            check = per_kg
        elif re.fullmatch(r"\d+(?:\.\d+)?", cell):
            total, per_kg = float(cell), None
            weight = next((c[at] for _, c in table if c[0].startswith("weight (kg)") and len(c) == len(cols)), "")
            if not re.fullmatch(r"\d+(?:\.\d+)?", weight) or float(weight) <= 0:
                continue
            check = total / float(weight)
        else:
            continue
        low, high = RANGES["total_ml_24h"]
        low_kg, high_kg = RANGES["ml_per_kg_24h"]
        if low <= total <= high and low_kg <= check <= high_kg:
            return total, per_kg, lines[row[0]].strip()
    return None


def _intake_reason(item, quote_n: str, lines: list | None) -> str | None:
    """The quote lies on one line of the note (a row), so it can never stitch two rows
    together, and the values are either the "A(B)" pair right after a "24 Hour Total"
    label, or the summed last pair of a shift data row (see _shift_row_reason)."""
    labelled = bool(_INTAKE_LABEL_RX.search(quote_n))
    if not labelled and not _INTAKE_ROW_LABEL.search(quote_n.split("|")[0]):
        return "label_missing"
    total, per_kg = item.total_ml_24h, item.ml_per_kg_24h
    if total is None and per_kg is None:
        return "number_not_in_quote"
    reason = _token_reason(total, quote_n, "total_ml_24h") or _token_reason(
        per_kg, quote_n, "ml_per_kg_24h"
    )
    if reason is not None:
        return reason
    if lines is not None and not any(_contains(quote_n, line) for line in lines):
        return "row_span"
    if not labelled:
        cell = _day_total_cell(quote_n, lines)
        if cell and (total is None or _same(cell[0], total)) and (per_kg is None or _same(cell[1], per_kg)):
            return None
        return _shift_row_reason(total, per_kg, quote_n)
    for m in _INTAKE_PAIR.finditer(quote_n):
        a, b = float(m.group(1)), float(m.group(2))
        if (total is None or _same(a, total)) and (per_kg is None or _same(b, per_kg)):
            return None
    return "pair_mismatch"


_ORAL = re.compile(r"(?<![a-z])(?:po|p\.o\.|oral|orally|nippled?|nippling|bottled?|by mouth)(?![a-z])")
_PERCENT = re.compile(r"(?<![\d.,])(\d+(?:\.\d+)?)\s*(?:%|percent\b)")
_CRIB = {
    "open_crib": re.compile(r"\bcrib|bassinet"),
    "isolette": re.compile(r"isolette|incubator|giraffe"),
    "radiant_warmer": re.compile(r"warmer"),
}
_CAFFEINE = re.compile(r"caffeine|cafcit")


def _oral_reason(item, quote_n: str, lines: list | None = None) -> str | None:
    if item.volume_ml is None and item.percent is None:
        return "number_not_in_quote"
    if not _ORAL.search(quote_n):
        return "label_missing"
    if item.percent is not None:
        if not 0 <= item.percent <= 100:
            return "out_of_range"
        if not any(_same(item.percent, float(m)) for m in _PERCENT.findall(quote_n)):
            return "number_not_in_quote"
    if item.volume_ml is not None:
        if not 0 <= item.volume_ml <= MAX_ORAL_ML:
            return "out_of_range"
        cell = _day_total_cell(quote_n, lines) if item.period != "shift" else None
        if cell and _same(cell[0], item.volume_ml):
            return None
        if not any(_same(item.volume_ml, v) for v in _numbers_with_unit(quote_n, "ml")):
            return _number_reason(quote_n, item.volume_ml)
    return None


def _value_reason(field: str, item, quote_n: str, lines: list | None = None) -> str | None:
    """None when the item's values are stated in its quote, else the first failing reason."""
    if field == "feeds":
        if _IMPERIAL.search(quote_n):
            return "lb_oz_unsupported"
        return _stated_reason(item.volume_ml, quote_n, "volume_ml", "ml") or _stated_reason(
            item.duration_min, quote_n, "duration_min", "min"
        )
    if field == "measurements":
        if item.kind == "weight_g":
            return _weight_reason(item.value, quote_n)
        if _IMPERIAL.search(quote_n):
            return "lb_oz_unsupported"
        return _stated_reason(item.value, quote_n, item.kind, "cm")
    if field == "brady_events":
        return _brady_reason(item, quote_n)
    if field == "idfs":
        return _idfs_reason(item, quote_n)
    if field == "intakes":
        return _intake_reason(item, quote_n, lines)
    if field == "feeding_order":
        return _order_reason(item, quote_n)
    if field == "oral_total":
        return _oral_reason(item, quote_n, lines)
    if field == "crib":
        rx = _CRIB.get(item.type)
        return None if rx is not None and rx.search(quote_n) else "label_missing"
    if field == "caffeine":
        named = item.status != "not_stated" and _CAFFEINE.search(quote_n)
        return None if named else "label_missing"
    return None


def _values_ok(field: str, item, quote_n: str) -> bool:
    return _value_reason(field, item, quote_n) is None


# --- grounding and duplicates ---------------------------------------------------------
def _route_stated(route: str, quote_n: str) -> bool:
    if route == "not_stated":
        return True
    found = {name for name, rx in _ROUTE_WORDS.items() if rx.search(quote_n)}
    return len(found) >= 2 if route == "mixed" else route in found


def _ground_text_fields(field: str, item, quote_n: str) -> tuple[object, list[str]]:
    """Null displayed free-text fields that are not whole tokens inside the item's quote,
    and set a route the quote does not name to not_stated."""
    quote = _Text(quote_n)
    nulled = {}
    for name in GROUNDED_TEXT.get(field, ()):
        value = getattr(item, name)
        if value is None:
            continue
        value_n = _model_text(value) if isinstance(value, str) else ""
        if not (value_n and _POISON not in value_n and _contains(value_n, quote)):
            nulled[name] = None
    names = list(nulled)
    if field in ("feeds", "feeding_order") and not _route_stated(item.route, quote_n):
        nulled["route"] = "not_stated"
        names.append("route")
    return (item.model_copy(update=nulled) if nulled else item), names


def period_kind(text: str) -> str:
    """'short' (clearly at most 24 h), 'long' (recognized as longer than 24 h), 'span'
    (another time span, left for the tracker) or 'not_span' (context, not a period)."""
    s = normalize(text).rstrip(".")
    if period_is_short(s):
        return "short"
    if _LONG_PERIOD.search(s):
        return "long"
    for m in _PERIOD_NUMBER.finditer(s):
        n, unit = int(m.group(1)), m.group(2)
        if (unit.startswith("d") and n >= 2) or (not unit.startswith("d") and n > 24):
            return "long"
    return "span" if _TIME_SPAN.search(s) else "not_span"


def _dedupe_key(field: str, item, quote_n: str) -> str:
    if field == "brady_events":
        return quote_n  # the same reported events count once
    data = item.model_dump()
    data["quote"] = quote_n
    return json.dumps(data, sort_keys=True)


@dataclass(frozen=True)
class GuardResult:
    """Guarded facts plus counts keyed by fixed names only (see guard_details)."""

    facts: NoteFacts = field(repr=False)
    drops: dict[str, int]
    reasons: dict[str, dict[str, int]]
    ungrounded_by_field: dict[str, int]

    def reason_payload(self) -> dict:
        """The reason counts for note_facts.guard_json (fixed keys, ints only)."""
        return {
            "reasons": {fam: dict(counts) for fam, counts in self.reasons.items()},
            "ungrounded_by_field": dict(self.ungrounded_by_field),
        }


def apply_guard(facts: NoteFacts, note_text: str) -> tuple[NoteFacts, dict[str, int]]:
    """Return a guarded copy of `facts` and counts keyed by fixed names.

    - Items whose quote is not in the note, or whose values the quote does not state,
      are dropped and counted per field (respiratory_support and feeding_order become
      None); brady rows with a period longer than 24 hours are dropped too.
    - Ungrounded time_text / event_date_text / period_text become None, unnamed routes
      not_stated, and non-period period_text None: "ungrounded_fields".
    - An unverified none_reported brady_status becomes not_mentioned: "brady_status".
    - Repeated items (same field, quote and values; for brady_events the same quote)
      are kept once: "duplicates".
    Only nonzero counts are returned. guard_details also gives the drop reasons.
    """
    result = guard_details(facts, note_text)
    return result.facts, result.drops


def _long_in_quote(quote_n: str) -> bool:
    """The quote itself names a span longer than 24 hours (days, weeks, "since ...")."""
    return period_kind(quote_n) == "long" or bool(_SINCE.search(quote_n))


# A date-like token ("12/07", "12-07", "12/:07" with a stray colon, optional year). A colon
# with digits on both sides and no slash ("02:15") is a clock time and never matches.
_DATE_TOKEN = re.compile(
    r"(?<![\w/:.-])(?:\d{1,2}\s*/\s*:?\s*\d{1,2}(?:/\d{2,4})?"
    r"|\d{1,2}\s*-\s*\d{1,2}(?!\s*(?:x\b|times\b|" + _EVENT_NOUN[3:-1] + r")))(?![\w/:])"
)
_CLAUSE_BREAK = re.compile(r";|\.(?!\d)")  # a comma keeps a list together


def _date_tokens(text: str) -> list[re.Match]:
    return list(_DATE_TOKEN.finditer(text))


def _line_date(quote_n: str, note) -> tuple[str | None, bool]:
    """(the one date token before the quote in its clause, or None; whether the text
    before the quote holds a date-like token that cannot be recovered)."""
    found = _locate(quote_n, note)
    if found is None:
        return None, False
    line, _, pos = found
    before = line[:pos]
    breaks = list(_CLAUSE_BREAK.finditer(before))
    # Only the clause the quote sits in can date it: a date in an earlier sentence or
    # clause belongs to that one.
    tokens = _date_tokens(before[breaks[-1].end():] if breaks else before)
    if not tokens:
        return None, False
    if len(tokens) == 1:
        return tokens[0].group(), False
    return None, True


def _check_brady(item, quote_n: str, nulled: list[str], note=None
                 ) -> tuple[object, list, str | None]:
    """Brady rows: a date or period the quote does not hold, or a date or long span in the
    quote that the row does not carry, makes the row undatable: it is dropped (so it can
    never count on the note day). A count the quote does not state becomes not stated."""
    if "event_date_text" in nulled or "period_text" in nulled:
        return item, nulled, "ungrounded_qualifier"
    if item.period_text is not None:
        kind = period_kind(item.period_text)
        if kind == "long":
            return item, nulled, "period_out_of_scope"
        if kind == "not_span":
            item = item.model_copy(update={"period_text": None})
            nulled = [*nulled, "period_not_time_span"]
    if item.event_date_text is None:
        if _DATE.search(quote_n) or _date_tokens(quote_n):
            return item, nulled, "date_not_captured"
        if note is not None:
            token, unrecoverable = _line_date(quote_n, note)
            if unrecoverable:
                return item, nulled, "date_not_captured"
            if token is not None:
                item = item.model_copy(update={"event_date_text": token})
    if item.period_text is None and _long_in_quote(quote_n):
        return item, nulled, "period_out_of_scope"
    if (item.count_stated and not _stated_counts(quote_n)) or (
            not item.count_stated and item.count is not None):
        item = item.model_copy(update={"count": None, "count_stated": False})
        nulled = [*nulled, "count"]
    return item, nulled, None


def _check_item(name: str, item, note) -> tuple[object, str | None, list, str | None]:
    """(item after grounding, normalized quote, nulled field names, drop reason)."""
    quote_n, reason = _quote_check(item.quote, note)
    volume_reason = None
    if reason is None and name == "feeding_order":
        # a per-feed volume the quote does not state is nulled; the order is kept
        volume_reason = _order_volume_reason(item, quote_n)
        if volume_reason is not None:
            item = item.model_copy(update={"volume_ml_per_feed": None})
    if reason is None:
        reason = _value_reason(name, item, quote_n, note.lines)
    if reason is not None:
        return item, None, [], reason
    item, nulled = _ground_text_fields(name, item, quote_n)
    if volume_reason is not None:
        nulled = [*nulled, VOLUME_NULLED + volume_reason]
    if name == "brady_events":
        item, nulled, reason = _check_brady(item, quote_n, nulled, note)
        if reason is not None:
            return item, None, [], reason
    return item, quote_n, nulled, None


_NON_RESP_LABEL = re.compile(_NOT_BRADY.pattern[:-3] + r"|social|visitors?)\b")
_LABEL_END = re.compile(r":")


def _bare_none_in_context(quote_n: str, context) -> bool:
    """A bare "no events" quote with no status word of its own: the note line holding it
    (and, when that line has no label of its own, the line before: a heading such as
    "Respiratory:") must hold one. A non-respiratory label, or a family/emesis/caffeine
    word in the clause of the statement, rejects it."""
    if context is None:
        return False
    line, previous, pos = context
    before = line[:pos]
    label = before.split(":")[0] if ":" in before else ""
    if label and _NON_RESP_LABEL.search(label):
        return False
    for clause in _STATUS_CLAUSE.split(quote_n):
        if _BARE_NONE.search(clause):
            if _NOT_BRADY.search(clause):
                return False
            break
    else:
        return False
    after = line[pos + len(quote_n):]
    for clause in _STATUS_CLAUSE.split(before.rsplit(".", 1)[-1] + quote_n + after):
        if _BARE_NONE.search(clause) and _NOT_BRADY.search(clause):
            return False
    text = _BARE_NONE.sub(" ", line) if label or not previous else (
        _BARE_NONE.sub(" ", line) + " " + previous)
    return bool(_STATUS_WORDS.search(text))


def _none_statement(quote_n: str, context=None) -> bool:
    """A verified "no events" statement: a negation bound to a brady-family word in its
    clause ("no A/B/D's", "A/B/D's: none"), or a bare "no events/episodes" in a sentence
    that is about breathing or status (room air, VSS, stable, apnea, ...). Clauses naming
    other things (emesis, family, crying, medications, ...) never count."""
    for clause in _STATUS_CLAUSE.split(quote_n):
        if _FAMILY_NEGATION.search(clause) and not _NOT_BRADY.search(clause):
            return True
    for sentence in _SENTENCE.split(quote_n):
        if _NOT_BRADY.search(sentence):
            continue
        if _FAMILY_NONE.search(sentence):
            return True
        if _BARE_NONE.search(sentence) and _STATUS_WORDS.search(_BARE_NONE.sub(" ", sentence)):
            return True
    return _bare_none_in_context(quote_n, context)


def _status_ok(facts: NoteFacts, note) -> bool:
    quote_n, reason = _quote_check(facts.brady_none_quote, note, MIN_NONE_QUOTE_ALNUM)
    if reason is not None or any(n > 0 for n in _stated_counts(quote_n)):
        return False  # the same quote reports events
    return _none_statement(quote_n, _locate(quote_n, note))


def explain_brady(facts: NoteFacts, note_text: str):
    """For the local trace command only: (per raw brady row, its drop reason or None; the
    reason the none_reported status was dropped, or None). Same checks as guard_details."""
    text = note_text if isinstance(note_text, str) else ""
    note = _Text(normalize(text))
    note.lines = [_Text(normalize(line)) for line in text.split("\n")]
    rows = [(item, _check_item("brady_events", item, note)[3]) for item in facts.brady_events]
    status = None
    if facts.brady_status == "none_reported" and not _status_ok(facts, note):
        status = "status_unverified"
    elif (facts.brady_status == "events" and rows and all(r is not None for _, r in rows)
          and any(r == "date_not_captured" for _, r in rows)):
        status = "date_not_captured"
    return rows, status


def guard_details(facts: NoteFacts, note_text: str) -> GuardResult:
    """apply_guard plus reason counts: per family (FAMILIES) every reason in REASONS
    (zero-filled), and nulled fields per name (UNGROUNDED_FIELDS)."""
    text = note_text if isinstance(note_text, str) else ""
    note = _Text(normalize(text))
    note.lines = [_Text(normalize(line)) for line in text.split("\n")]
    update: dict = {}
    drops: dict[str, int] = {}
    reasons = {fam: dict.fromkeys(REASONS, 0) for fam in FAMILIES}
    by_field = dict.fromkeys(UNGROUNDED_FIELDS, 0)
    ungrounded = duplicates = 0

    def count_nulled(family: dict, nulled: list[str]) -> None:
        nonlocal ungrounded
        for name in nulled:
            if name.startswith(VOLUME_NULLED):  # counted under its own reason only
                family[name[len(VOLUME_NULLED):]] += 1
                continue
            ungrounded += 1
            if name == "period_not_time_span":
                by_field["period_text"] += 1
                family["period_not_time_span"] += 1
            else:
                by_field[name] += 1
                family["ungrounded_text"] += 1

    for name in LIST_FIELDS:
        family = reasons[FAMILY_OF[name]]
        kept, seen, failed = [], set(), 0
        if name == "brady_events":
            undated_before = family["date_not_captured"]
        for item in getattr(facts, name):
            item, quote_n, nulled, reason = _check_item(name, item, note)
            if reason is not None:
                failed += 1
                family[reason] += 1
                continue
            key = _dedupe_key(name, item, quote_n)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            count_nulled(family, nulled)
            kept.append(item)
        if failed:
            drops[name] = failed
        update[name] = kept
        if (name == "brady_events" and not kept and facts.brady_status == "events"
                and family["date_not_captured"] > undated_before):
            # the events the status announces were dated away from this note's day
            drops[STATUS] = 1
            family["status_unverified"] += 1
            update["brady_status"] = "not_mentioned"
    for name in SINGLE_FIELDS:
        item = getattr(facts, name)
        if item is None:
            continue
        family = reasons[FAMILY_OF[name]]
        if name == "respiratory_support":
            _, reason = _quote_check(item.quote, note)
            nulled = []
        else:
            item, _, nulled, reason = _check_item(name, item, note)
        if reason is not None:
            drops[name] = 1
            family[reason] += 1
            update[name] = None
            continue
        count_nulled(family, nulled)
        if nulled:
            update[name] = item
    if facts.brady_status == "none_reported" and not _status_ok(facts, note):
        drops[STATUS] = 1
        reasons["brady"]["status_unverified"] += 1
        update.update(brady_status="not_mentioned", brady_none_quote=None)
    elif facts.brady_status != "none_reported" and facts.brady_none_quote is not None:
        update["brady_none_quote"] = None  # only a verified none statement keeps a quote
    if ungrounded:
        drops[UNGROUNDED] = ungrounded
    if duplicates:
        drops[DUPLICATES] = duplicates
    return GuardResult(facts.model_copy(update=update), drops, reasons, by_field)
