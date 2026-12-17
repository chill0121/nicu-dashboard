"""Quote normalization for copy-forward dedupe (brady rows, follow-up items).

Lowercase, whitespace collapsed, leading and trailing punctuation removed; digits and
inner punctuation are kept ("1/27" stays). Never printed: used for keys and comparison.
"""

import string

_EDGE = string.punctuation + string.whitespace


def normalize_quote(text: str | None) -> str:
    return " ".join((text or "").lower().split()).strip(_EDGE)
