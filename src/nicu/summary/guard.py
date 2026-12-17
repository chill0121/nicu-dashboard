"""Drop summary items the sources do not support.

An item is kept only when it has text, has refs, every ref is in the inputs, and every number
in its text appears as a number in at least one cited source (a timeline line, with its day,
or a note's text). Numbers are digit runs with optional thousands commas and decimals; units
are not read or converted, so "1.2 kg" needs a 1.2 in a source. Dates written as numbers
(12/14) count as numbers. Both sides go through nicu.extract.quotes.normalize; the item text
also has HTML entities decoded once (model output). An item that cites only existing refs
sharing none of its numbers is kept only when it has no numbers.
"""

import html
import re
from decimal import Decimal

from nicu.extract.quotes import normalize
from nicu.summary.inputs import SummaryInputs
from nicu.summary.schema import SummaryFacts, SummaryItem

__all__ = ["REASONS", "apply"]

REASONS = ("no_refs", "unknown_ref", "number_not_in_source", "empty_text")
_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")


def _numbers(text: str) -> set[Decimal]:
    out = set()
    for m in _NUMBER.finditer(normalize(text)):
        out.add(Decimal(m.group().replace(",", "")).normalize())
    return out


def _sources(inputs: SummaryInputs) -> dict[str, set[Decimal]]:
    sources = {i.ref: _numbers(f"{i.day.isoformat()} {i.text}") for i in inputs.timeline}
    for n in inputs.notes():
        sources[n.ref] = _numbers(n.text)
    return sources


def _reason(item: SummaryItem, sources: dict[str, set[Decimal]]) -> str | None:
    text = html.unescape(item.text)
    if not text.strip():
        return "empty_text"
    if not item.refs:
        return "no_refs"
    if any(r not in sources for r in item.refs):
        return "unknown_ref"
    allowed = set().union(*(sources[r] for r in item.refs))
    if not _numbers(text) <= allowed:
        return "number_not_in_source"
    return None


def apply(facts: SummaryFacts, inputs: SummaryInputs) -> tuple[SummaryFacts, dict[str, int]]:
    sources = _sources(inputs)
    drops = dict.fromkeys(REASONS, 0)
    kept = {}
    for name in type(facts).model_fields:
        items = []
        for item in getattr(facts, name):
            reason = _reason(item, sources)
            if reason is None:
                items.append(item)
            else:
                drops[reason] += 1
        kept[name] = items
    return SummaryFacts(**kept), drops
