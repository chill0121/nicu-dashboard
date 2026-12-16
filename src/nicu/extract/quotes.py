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

Privacy: nothing here logs, prints or raises note or quote text; counts are keyed by
fixed names only.
"""

import html
import json
import math
import re
import unicodedata
from bisect import bisect_right

from nicu.extract.schema import NoteFacts

MIN_QUOTE_ALNUM = 8
MIN_QUOTE_WORDS = 2
LIST_FIELDS = ("feeds", "brady_events", "measurements", "events")
# Displayed free-text fields that must appear inside their item's own quote.
GROUNDED_TEXT = {"feeds": ("idfs_text",), "brady_events": ("time_text", "period_text")}
UNGROUNDED = "ungrounded_fields"
DUPLICATES = "duplicates"
MAX_BRADY_COUNT = 50
RANGES = {
    "weight_g": (300.0, 8000.0),
    "length_cm": (20.0, 80.0),
    "head_cm": (18.0, 45.0),
    "volume_ml": (0.5, 300.0),
    "duration_min": (1.0, 120.0),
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
_IMPERIAL = re.compile(r"(?<![a-z])(?:lb|lbs|oz|ounce|ounces|pound|pounds)(?![a-z])")
_EVENT_NOUN = r"(?:brady\w*|apnea\w*|apnoea\w*|events?|episodes?|spells?|abds?|desat\w*)"
_NEGATION = re.compile(
    r"\bno\s+(?:\w+\s+)?(?:brady\w*|apnea\w*|apnoea\w*|events?|episodes?|spells?|abds?)\b"
    r"|\bnone\b|\bden(?:y|ies|ied)\b"
)
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10}
_NUM = r"(\d+|" + "|".join(_WORDS) + r")"
_COUNT_PATTERNS = (
    re.compile(r"(?<![\w.,:/])" + _NUM + r"\s+(?:\w+\s+)?" + _EVENT_NOUN + r"\b"),
    re.compile(_EVENT_NOUN + r"\s*(?:[x×]|:|=)\s*(\d+)(?![\w.,:/])"),
    re.compile(r"(?<![\w.,:/])[x×]\s*(\d+)(?![\w.,:/])"),
    re.compile(r"(?<![\w.,:/])(\d+)\s*[x×](?![a-z0-9])"),
)
_IDFS_WORDS = re.compile(r"\b(?:idfs|readiness|quality)\b")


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

    __slots__ = ("ends", "norm", "starts")

    def __init__(self, norm: str):
        self.norm = norm
        spans = [m.span() for m in _TOKEN.finditer(norm)]
        self.starts = [s for s, _ in spans]
        self.ends = [e for _, e in spans]

    def inside_token(self, pos: int) -> bool:
        i = bisect_right(self.starts, pos - 1) - 1  # last token starting before pos
        return i >= 0 and self.ends[i] > pos

    def __repr__(self) -> str:
        return f"_Text(chars={len(self.norm)})"


def _contains(needle: str, hay: _Text) -> bool:
    text = hay.norm
    start = text.find(needle)
    while start != -1:
        end = start + len(needle)
        left_ok = start == 0 or not (needle[0].isalnum() and text[start - 1].isalnum())
        right_ok = end == len(text) or not (needle[-1].isalnum() and text[end].isalnum())
        if left_ok and right_ok and not hay.inside_token(start) and not hay.inside_token(end):
            return True
        start = text.find(needle, start + 1)
    return False


def _clean_quote(quote: object) -> str | None:
    """The normalized quote, or None when it is unusable (too short, poisoned, not text)."""
    if not isinstance(quote, str):
        return None
    q = _model_text(quote).rstrip(_EDGE_PUNCT).rstrip()
    if _POISON in q:
        return None
    if sum(c.isalnum() for c in q) < MIN_QUOTE_ALNUM:
        return None
    if sum(any(c.isalnum() for c in w) for w in q.split()) < MIN_QUOTE_WORDS:
        return None
    return q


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


def _numbers_with_unit(quote_n: str, unit: str) -> list[float]:
    found = []
    for m in _TOKEN.finditer(quote_n):
        value = _parse_token(m.group())
        if value is not None and _UNITS[unit].match(quote_n, m.end()):
            found.append(value)
    return found


def _in_range(name: str, value: float) -> bool:
    low, high = RANGES[name]
    return math.isfinite(value) and low <= value <= high


def _same(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def _stated(value: float | None, quote_n: str, name: str, unit: str) -> bool:
    if value is None:
        return True
    return _in_range(name, value) and any(_same(n, value) for n in _numbers_with_unit(quote_n, unit))


def _weight_ok(value: float, quote_n: str) -> bool:
    if not _in_range("weight_g", value):
        return False
    grams = _numbers_with_unit(quote_n, "g")
    kilos = _numbers_with_unit(quote_n, "kg")
    return any(_same(n, value) for n in grams) or any(_same(n * 1000, value) for n in kilos)


def _brady_ok(count: int, quote_n: str) -> bool:
    if not 0 < count <= MAX_BRADY_COUNT or _NEGATION.search(quote_n):
        return False
    stated = set()
    for pattern in _COUNT_PATTERNS:
        for m in pattern.finditer(quote_n):
            word = m.group(1)
            stated.add(_WORDS[word] if word in _WORDS else int(word))
    return not stated or count in stated


def _values_ok(field: str, item, quote_n: str) -> bool:
    if field == "feeds":
        return (
            not _IMPERIAL.search(quote_n)
            and _stated(item.volume_ml, quote_n, "volume_ml", "ml")
            and _stated(item.duration_min, quote_n, "duration_min", "min")
        )
    if field == "measurements":
        if _IMPERIAL.search(quote_n):
            return False
        if item.kind == "weight_g":
            return _weight_ok(item.value, quote_n)
        return _stated(item.value, quote_n, item.kind, "cm")
    if field == "brady_events":
        return _brady_ok(item.count, quote_n)
    return True


# --- grounding and duplicates ---------------------------------------------------------
def _ground_text_fields(field: str, item, quote_n: str) -> tuple[object, int]:
    """Null displayed free-text fields that are not whole tokens inside the item's quote."""
    quote = _Text(quote_n)
    nulled = {}
    for name in GROUNDED_TEXT.get(field, ()):
        value = getattr(item, name)
        if value is None:
            continue
        value_n = _model_text(value) if isinstance(value, str) else ""
        ok = bool(value_n) and _POISON not in value_n and _contains(value_n, quote)
        if ok and name == "idfs_text":
            ok = bool(_IDFS_WORDS.search(value_n))
        if not ok:
            nulled[name] = None
    return (item.model_copy(update=nulled) if nulled else item), len(nulled)


def _dedupe_key(field: str, item, quote_n: str) -> str:
    if field == "brady_events":
        return quote_n  # the same reported events count once
    data = item.model_dump()
    data["quote"] = quote_n
    return json.dumps(data, sort_keys=True)


def apply_guard(facts: NoteFacts, note_text: str) -> tuple[NoteFacts, dict[str, int]]:
    """Return a guarded copy of `facts` and counts keyed by fixed names.

    - Items whose quote is not in the note, or whose values the quote does not state,
      are dropped and counted per field (respiratory_support becomes None).
    - Ungrounded idfs_text / time_text / period_text become None: "ungrounded_fields".
    - Repeated items (same field, quote and values; for brady_events the same quote)
      are kept once: "duplicates".
    Only nonzero counts are returned.
    """
    note = _Text(normalize(note_text) if isinstance(note_text, str) else "")
    update: dict = {}
    drops: dict[str, int] = {}
    ungrounded = duplicates = 0
    for field in LIST_FIELDS:
        items = getattr(facts, field)
        kept, seen, failed = [], set(), 0
        for item in items:
            quote_n = _clean_quote(item.quote)
            if quote_n is None or not _contains(quote_n, note) or not _values_ok(field, item, quote_n):
                failed += 1
                continue
            item, n = _ground_text_fields(field, item, quote_n)
            key = _dedupe_key(field, item, quote_n)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            ungrounded += n
            kept.append(item)
        if failed:
            drops[field] = failed
        update[field] = kept
    resp = facts.respiratory_support
    if resp is not None and not _verify_text(resp.quote, note):
        drops["respiratory_support"] = 1
        update["respiratory_support"] = None
    if ungrounded:
        drops[UNGROUNDED] = ungrounded
    if duplicates:
        drops[DUPLICATES] = duplicates
    return facts.model_copy(update=update), drops
