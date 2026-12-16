"""Shared fakes for the notes explorer tests. Nothing here talks to the network."""

import base64
import json
import threading
from types import SimpleNamespace

from nicu.store.raw import upsert_raw

NAME = "Jane Sentinelperson"
TAG = "<SENTINEL>"
SENTENCE = "The attending discussed the overnight events with mother at the bedside today"
SENTINELS = (NAME, "Sentinelperson", "SENTINEL", SENTENCE)


def ok_payload(**overrides) -> dict:
    base = {
        "author_profession": "dietitian_nutrition",
        "note_kind": "daily_progress",
        "has_weight": True,
        "has_length_or_head_circumference": False,
        "has_vitals": False,
        "has_feeding": True,
        "has_respiratory_support": False,
        "has_medications": False,
        "has_labs_or_imaging_results": False,
        "has_lines_or_tubes": False,
        "has_infection_or_antibiotics": False,
        "has_status_change_or_event": False,
        "has_family_update_or_plan": True,
        "has_discharge_planning": False,
        "weight_grams": 1500,
        "feed_volume_ml_per_feed": 25,
        "feeds_per_day": 8,
        "temperature_c": None,
        "heart_rate": None,
        "respiratory_rate": None,
        "spo2_percent": None,
        "other_topics": ["kangaroo care", NAME, TAG, SENTENCE.lower()],
    }
    base.update(overrides)
    return base


def response(payload=None, stop_reason="end_turn", text=None, usage=(100, 40)):
    if text is None:
        text = json.dumps(payload if payload is not None else ok_payload())
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
        usage=SimpleNamespace(input_tokens=usage[0], output_tokens=usage[1]),
    )


class FakeMessages:
    def __init__(self, behaviour):
        self._behaviour = behaviour
        self.calls: list[dict] = []
        self._lock = threading.Lock()

    def create(self, **kwargs):
        with self._lock:
            self.calls.append(kwargs)
        result = self._behaviour(kwargs)
        if isinstance(result, BaseException):
            raise result
        return result


class FakeClient:
    def __init__(self, behaviour=None):
        self.messages = FakeMessages(behaviour or (lambda kw: response()))


def note_html(extra: str = "") -> str:
    return (
        "<html><head><style>.x{color:red}</style><script>var s='SCRIPTLEAK';</script></head>"
        f"<body><p>Infant doing well.</p><p>Seen by {NAME}, RD. {TAG}</p>"
        f"<div>{SENTENCE}</div>{extra}</body></html>"
    )


def doc_ref(rid, binary_id, display="Progress Note", roles=(), ctype="text/html", url=None):
    note = {
        "resourceType": "DocumentReference",
        "id": rid,
        "type": {"coding": [{"display": display}]},
        "content": [
            {"attachment": {"contentType": ctype, "url": url or f"Binary/{binary_id}"}}
        ],
    }
    if roles:
        note["context"] = {
            "extension": [{"valueCodeableConcept": {"coding": [
                {"system": "urn:oid:2.16.840.1.113883.6.101", "code": c, "display": d}
                for c, d in roles
            ]}}]
        }
    return note


def binary(bid, html, ctype="text/html"):
    data = base64.b64encode(html.encode()).decode()
    return {"resourceType": "Binary", "id": bid, "contentType": ctype, "data": data}


def seed_note(conn, key, rid, html, at, **kw):
    bid = "bin-" + rid
    upsert_raw(conn, key, doc_ref(rid, bid, **kw), at)
    upsert_raw(conn, key, binary(bid, html), at)


# --- real SDK client over httpx2.MockTransport (no network) ---
TEST_KEY = "sk-ant-QZXW-test-only-middle-K9J7"
KEY_FRAGMENTS = (TEST_KEY[:8], TEST_KEY[-4:])


def message_json(payload=None, stop_reason="end_turn") -> dict:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": json.dumps(payload if payload is not None else ok_payload())},
        ],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 11, "output_tokens": 7},
    }


def mock_sdk_client(requests: list, respond=None):
    """A real anthropic.Anthropic built by notes.make_anthropic_client on a MockTransport."""
    import httpx2

    from nicu.tools import notes

    def handler(request):
        requests.append(request)
        if respond is not None:
            return respond(request)
        return httpx2.Response(200, json=message_json())

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    return notes.make_anthropic_client(notes.ApiKey(TEST_KEY), http_client=http)
