import hashlib

from nicu.ai.text import html_to_text
from nicu.extract.runner import extract_one
from nicu.synthetic.fake_client import SyntheticFactsClient
from nicu.synthetic.generator import generate_stay


def _sample(stay):
    text = html_to_text(_html(stay))
    return text


def _html(stay):
    import base64

    res = stay.resources["twin_a"]
    b = next(r for r in res if r["resourceType"] == "Binary")
    return base64.b64decode(b["data"]).decode()


def test_returns_ground_truth_for_note_text():
    stay = generate_stay(days=3)
    text = _sample(stay)
    out = extract_one(SyntheticFactsClient(stay), "m", text)
    assert out.status == "ok"
    assert out.facts == stay.facts[hashlib.sha256(text.encode()).hexdigest()]


def test_refusal_fraction_all_and_none():
    stay = generate_stay(days=3)
    text = _sample(stay)
    assert extract_one(SyntheticFactsClient(stay, refusal_fraction=1.0), "m", text).status == "refused"
    assert extract_one(SyntheticFactsClient(stay, refusal_fraction=0.0), "m", text).status == "ok"
