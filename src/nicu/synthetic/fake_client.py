"""An Anthropic-shaped fake for the extraction runner: returns the ground truth for a note.

No network. The note text is read back out of the request (inside <note> tags, with the
escapes undone) and looked up by its hash.
"""

import hashlib
import threading
from types import SimpleNamespace

from nicu.synthetic.generator import SyntheticStay

_OPEN, _CLOSE = "<note>", "</note>"


def _note_text(request: dict) -> str:
    content = request["messages"][0]["content"]
    inner = content[len(_OPEN) : -len(_CLOSE)] if content.startswith(_OPEN) else content
    return inner.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


class _Messages:
    def __init__(self, stay: SyntheticStay, refusal_fraction: float):
        self._facts = stay.facts
        self._refusal_fraction = refusal_fraction
        self._lock = threading.Lock()
        self.calls = 0

    def create(self, **kwargs):
        with self._lock:
            self.calls += 1
        digest = hashlib.sha256(_note_text(kwargs).encode()).hexdigest()
        usage = SimpleNamespace(input_tokens=0, output_tokens=0)
        if int(digest[:8], 16) / 2**32 < self._refusal_fraction:
            return SimpleNamespace(stop_reason="refusal", content=[], usage=usage)
        facts = self._facts[digest]  # KeyError (no text) for a note this stay did not make
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=facts.model_dump_json())],
            usage=usage,
        )


class SyntheticFactsClient:
    def __init__(self, stay: SyntheticStay, refusal_fraction: float = 0.0):
        self.messages = _Messages(stay, refusal_fraction)
