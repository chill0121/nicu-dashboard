"""Synthetic stay generator: determinism, privacy, quote guard and clinical coverage."""

import base64
import importlib.util
import json
from collections import Counter
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

from nicu.ai.text import html_to_text
from nicu.derive.timeutil import local_day
from nicu.extract.quotes import apply_guard, normalize
from nicu.normalize.observations import LOINC
from nicu.synthetic.generator import FAKE_END_DATE, generate_stay

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("privacy_check", ROOT / "scripts" / "privacy_check.py")
pc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pc)

TZ = "America/Los_Angeles"


def _texts(stay) -> dict[str, dict[str, str]]:
    """{patient_key: {doc_id: plain text}} decoded the way normalization does."""
    out = {}
    for key, resources in stay.resources.items():
        binaries = {r["id"]: r for r in resources if r["resourceType"] == "Binary"}
        texts = {}
        for r in resources:
            if r["resourceType"] != "DocumentReference":
                continue
            url = r["content"][0]["attachment"]["url"]
            html = base64.b64decode(binaries[url.split("/")[-1]]["data"]).decode()
            texts[r["id"]] = html_to_text(html)
        out[key] = texts
    return out


def _dump(stay) -> str:
    return json.dumps(stay.resources, sort_keys=True)


def test_same_seed_identical_and_other_seed_differs():
    a, b, c = generate_stay(seed=3), generate_stay(seed=3), generate_stay(seed=4)
    assert _dump(a) == _dump(b)
    assert a.facts == b.facts
    assert a.patients == b.patients
    assert _dump(a) != _dump(c)


def test_default_shape_and_synthetic_birth_dates():
    stay = generate_stay()
    assert tuple(stay.resources) == ("twin_a", "twin_b")
    assert [p.label for p in stay.patients] == ["Twin A", "Twin B"]
    for p in stay.patients:
        assert (FAKE_END_DATE - p.birth_date).days == 18  # 19 days, fixed fake reference
        assert p.birth_date.year == FAKE_END_DATE.year or p.birth_date < FAKE_END_DATE
    types = {r["resourceType"] for r in stay.resources["twin_a"]}
    assert types == {"Patient", "Encounter", "Observation", "DocumentReference", "Binary"}


def test_end_date_anchor_moves_birth_date():
    stay = generate_stay(days=5, end_date=date(2032, 2, 10))
    assert stay.patients[0].birth_date == date(2032, 2, 6)


def test_names_are_only_twin_a_and_b():
    stay = generate_stay()
    for key, label in (("twin_a", "Twin A"), ("twin_b", "Twin B")):
        pat = next(r for r in stay.resources[key] if r["resourceType"] == "Patient")
        assert pat["name"][0]["text"] == label


def test_no_private_strings():
    stay = generate_stay()
    blob = _dump(stay) + json.dumps({h: f.model_dump() for h, f in stay.facts.items()})
    values = {
        v: k for v, k in pc.config_values([ROOT / "config.example.toml"]).items()
        if v not in ("Twin A", "Twin B", "twin_a", "twin_b")
    }
    assert values  # the example file does carry values to check against
    assert pc.find_violations({"stay.json": blob}, values) == []
    texts = " ".join(t for per in _texts(stay).values() for t in per.values())
    assert pc.find_violations({"notes.txt": texts}, values) == []
    assert "<" not in texts and "&" not in texts


def test_every_note_has_facts_and_every_quote_is_verbatim():
    stay = generate_stay()
    n = 0
    for per in _texts(stay).values():
        for text in per.values():
            import hashlib

            facts = stay.facts[hashlib.sha256(text.encode()).hexdigest()]
            norm = normalize(text)
            quotes = [i.quote for f in ("feeds", "brady_events", "measurements", "events",
                                        "idfs", "intakes")
                      for i in getattr(facts, f)]
            for single in (facts.respiratory_support, facts.feeding_order):
                if single:
                    quotes.append(single.quote)
            if facts.brady_none_quote:
                quotes.append(facts.brady_none_quote)
            assert all(normalize(q) in norm for q in quotes)
            n += 1
    assert n >= 19 * 2 * 3


def test_real_guard_drops_nothing():
    stay = generate_stay()
    import hashlib

    for per in _texts(stay).values():
        for text in per.values():
            facts = stay.facts[hashlib.sha256(text.encode()).hexdigest()]
            guarded, drops = apply_guard(facts, text)
            assert drops == {}
            assert guarded == facts


def _all_facts(stay, key=None):
    import hashlib

    for k, per in _texts(stay).items():
        if key and k != key:
            continue
        for doc_id, text in per.items():
            yield k, doc_id, text, stay.facts[hashlib.sha256(text.encode()).hexdigest()]


def test_clinical_coverage_in_facts():
    stay = generate_stay()
    facts = [f for *_, f in _all_facts(stay)]
    brady = [b for f in facts for b in f.brady_events]
    assert any(b.time_text == "02:15" for b in brady)
    assert any(b.time_text is None and b.count >= 2 for b in brady)
    assert any(b.time_text and b.time_text != "02:15" for b in brady)
    feeds = [x for f in facts for x in f.feeds]
    assert any(x.volume_ml and x.duration_min for x in feeds)
    assert any(x.route == "not_stated" and x.duration_min for x in feeds)  # "pump feeding"
    assert {x.route for x in feeds} >= {"tube", "bottle", "breast", "not_stated"}
    idfs = [i for f in facts for i in f.idfs]
    assert idfs and all(1 <= i.readiness <= 5 and 1 <= i.quality <= 4 for i in idfs)
    orders = [f.feeding_order for f in facts if f.feeding_order]
    assert any(o.volume_ml_per_feed and o.duration_min and o.cal_per_oz for o in orders)
    assert any(o.ml_per_kg_day and o.interval_hours for o in orders)
    assert any(f.intakes and f.intakes[0].total_ml_24h and f.intakes[0].ml_per_kg_24h
               for f in facts)
    assert {f.brady_status for f in facts} == {"events", "none_reported", "not_mentioned"}
    assert all((f.brady_none_quote is not None) == (f.brady_status == "none_reported")
               for f in facts)
    assert any(b.count is None and not b.count_stated for b in brady)
    assert any(b.event_date_text for b in brady)
    weights = [m for f in facts for m in f.measurements if m.kind == "weight_g"]
    assert any("lb" in m.quote and "kg" in m.quote for m in weights)
    assert any(m.quote.startswith("Weight today") for m in weights)
    assert any(e.needs_followup for f in facts for e in f.events)
    assert {f.author_role for f in facts} >= {
        "physician_neonatology", "nurse", "physical_therapy", "occupational_therapy",
        "speech_therapy", "music_therapy", "lactation", "dietitian",
    }


def _local(at: str) -> date:
    return local_day(at, TZ)


def test_labs_flagged_high_and_low():
    stay = generate_stay()
    for key, resources in stay.resources.items():
        flags = Counter()
        for r in resources:
            if r["resourceType"] == "Observation" and r["category"][0]["coding"][0]["code"] == "laboratory":
                flags[r["interpretation"][0]["coding"][0]["code"]] += 1
                assert r["code"]["coding"][0]["system"] == LOINC
        assert flags["H"] >= 1 and flags["L"] >= 1 and flags["N"] >= 1, key


def test_note_weight_conflicts_with_api_weight_same_day():
    stay = generate_stay()
    api = {}
    for r in stay.resources["twin_a"]:
        if r["resourceType"] == "Observation" and r["code"]["coding"][0]["code"] == "29463-7":
            api[_local(r["effectiveDateTime"])] = r["valueQuantity"]["value"]
    assert len(api) == 19
    diffs = 0
    for _, doc_id, _, f in _all_facts(stay, "twin_a"):
        doc = next(r for r in stay.resources["twin_a"] if r["id"] == doc_id)
        for m in f.measurements:
            if m.kind == "weight_g" and m.value != api[_local(doc["date"])]:
                diffs += 1
    assert diffs == 1


def test_weight_falls_three_days_at_end_for_twin_a():
    stay = generate_stay()
    pts = {}
    for r in stay.resources["twin_a"]:
        if r["resourceType"] == "Observation" and r["code"]["coding"][0]["code"] == "29463-7":
            pts[r["effectiveDateTime"]] = r["valueQuantity"]["value"]
    w = [pts[k] for k in sorted(pts)]
    assert w[-3] > w[-2] > w[-1]
    assert w[-4] < w[-3]


def test_days_parameter_and_timezone_days():
    stay = generate_stay(days=7, patient_keys=("twin_a",))
    assert tuple(stay.resources) == ("twin_a",)
    days = {
        _local(r["effectiveDateTime"])
        for r in stay.resources["twin_a"]
        if r["resourceType"] == "Observation" and r["code"]["coding"][0]["code"] == "29463-7"
    }
    assert len(days) == 7
    assert ZoneInfo(TZ)


def test_notes_keep_lines_and_tables():
    texts = [t for per in _texts(generate_stay()).values() for t in per.values()]
    assert all("\n" in t for t in texts)
    assert any("24 Hour Total" in t and " | " in t for t in texts)
    assert any("Infuse Over (min):" in t for t in texts)
    assert any("Weight change:" in t for t in texts)  # a change line is never a weight


def test_shift_column_intake_layout_is_guard_clean():
    import hashlib

    stay = generate_stay(days=6, intake_layout="shift_columns")
    texts = [t for per in _texts(stay).values() for t in per.values()]
    assert any(t.count("\n") and "24 Hour Total" in t and "NG/GT(mL/kg) |" in t for t in texts)
    intakes = 0
    for text in texts:
        facts = stay.facts[hashlib.sha256(text.encode()).hexdigest()]
        guarded, drops = apply_guard(facts, text)
        assert drops == {} and guarded == facts
        intakes += len(facts.intakes)
    assert intakes > 0
    default = generate_stay(days=6)
    assert _dump(default) != _dump(stay)  # the default seed keeps the row layout
