import json
from datetime import UTC, datetime

from nicu.config import Config, FhirConfig, PatientConfig
from nicu.store.db import connect
from nicu.store.raw import upsert_raw
from nicu.tools.shape import merge_shapes, shape_dump, shape_of

T = datetime(2026, 2, 5, tzinfo=UTC)


def _cfg(tmp_path):
    from datetime import date

    return Config(
        fhir=FhirConfig("https://x.test/", "c", "http://127.0.0.1/cb", "openid"),
        patients=(PatientConfig("twin_a", "Twin A", date(2026, 1, 1), 30, 0),),
        data_dir=tmp_path,
        keychain_service="svc",
    )


def test_shape_dump_never_leaks_values(tmp_path):
    conn = connect(tmp_path)
    patient = {
        "resourceType": "Patient",
        "id": "SENTINEL-RID",
        "birthDate": "SENTINEL-BIRTH",
        "name": [{"given": ["SENTINEL-NAME"], "family": "SENTINEL-FAM"}],
        "text": {"status": "generated", "div": "<div>SENTINEL-DIV</div>"},
        "extension": [{"url": "SENTINEL-URL", "valueString": "SENTINEL-EXT"}],
        "identifier": [{"system": "http://loinc.org", "value": "SENTINEL-ID"}],
        "address": [{"line": ["SENTINEL-LINE"], "city": "SENTINEL-CITY"}],
        "telecom": [{"system": "phone", "value": "SENTINEL-TEL"}],
        "meta": {"lastUpdated": "2026-02-03"},
    }
    obs = {
        "resourceType": "Observation",
        "id": "o1",
        "effectiveDateTime": "2026-02-03",
        "code": {"text": "SENTINEL-CCTEXT", "coding": [{"display": "SENTINEL-DISPLAY"}]},
        "valueQuantity": {"value": 4321.5, "unit": "SENTINEL-UNIT"},
        "valueString": "SENTINEL-VS",
        "note": [{"text": "SENTINEL-NOTE", "authorString": "SENTINEL-AUTH"}],
        "extension": [{"url": "u", "valueCoding": {"display": "SENTINEL-X", "code": ["SENTINEL-L"]}}],
    }
    binary = {
        "resourceType": "Binary",
        "id": "b1",
        "contentType": "text/html",
        "data": "SENTINEL-B64",
        "securityContext": {"reference": "SENTINEL-REF"},
    }
    for r in (patient, obs, binary):
        upsert_raw(conn, "twin_a", r, T)
    out = json.dumps(shape_dump(conn, _cfg(tmp_path)))
    for needle in (
        "SENTINEL",
        "2026-02-03",
        "4321",
        "twin_a",
        "Twin A",
    ):
        assert needle not in out, needle
    assert '"resourceType": "Binary"' in out
    assert "text/html" in out


def test_non_identifier_keys_are_redacted():
    out = json.dumps(shape_of({"okKey": 1, "Jane Doe 2026-01-01": 2}))
    assert "Jane" not in out and "okKey" in out


def test_codes_and_systems_kept():
    s = shape_of(
        {
            "resourceType": "DocumentReference",
            "coding": [{"system": "http://loinc.org", "code": "29463-7"}],
            "content": [{"attachment": {"contentType": "text/html"}}],
        }
    )
    assert s["coding"] == [{"system": "http://loinc.org", "code": "<code>"}]
    assert s["content"][0]["attachment"]["contentType"] == "text/html"
    assert s["resourceType"] == "DocumentReference"


def _coding(rtype, field, code, system="http://loinc.org"):
    return shape_of(
        {"resourceType": rtype, field: {"coding": [{"system": system, "code": code}]}}
    )


def test_condition_code_masked_but_system_kept():
    s = _coding("Condition", "code", "P07.31", "http://hl7.org/fhir/sid/icd-10-cm")
    assert s["code"]["coding"] == [
        {"system": "http://hl7.org/fhir/sid/icd-10-cm", "code": "<code>"}
    ]
    assert "P07" not in json.dumps(s)
    for rtype in ("MedicationRequest", "Procedure", "Medication"):
        field = "medicationCodeableConcept" if rtype == "MedicationRequest" else "code"
        assert "<code>" in json.dumps(_coding(rtype, field, "SENTINEL-CODE"))


def test_observation_and_allowed_code_paths_kept():
    s = _coding("Observation", "code", "29463-7")
    assert s["code"]["coding"][0]["code"] == "29463-7"
    s = shape_of({"resourceType": "Observation", "interpretation": [{"coding": [{"code": "H"}]}]})
    assert s["interpretation"] == [{"coding": [{"code": "H"}]}]
    s = shape_of({"resourceType": "Observation", "valueQuantity": {"code": "g", "value": 1}})
    assert s["valueQuantity"]["code"] == "g"
    assert _coding("DocumentReference", "type", "11506-3")["type"]["coding"][0]["code"] == "11506-3"
    assert _coding("Encounter", "class", "IMP")["class"]["coding"][0]["code"] == "IMP"
    # allowed resource, non-allowed field
    s = shape_of({"resourceType": "Observation", "extension": [{"valueCoding": {"code": "X1"}}]})
    assert s["extension"][0]["valueCoding"]["code"] == "<code>"


def test_date_shaped_code_rejected():
    s = _coding("Observation", "code", "2026-02-03T10:00")
    assert s["code"]["coding"][0]["code"] == "<str>"
    assert "2026" not in json.dumps(s)


def test_kept_key_with_non_string_value_is_redacted():
    assert shape_of({"code": 5, "system": True, "contentType": None}) == {
        "code": "<number>",
        "system": "<bool>",
        "contentType": "<null>",
    }
    assert shape_of({"code": ["SENTINEL"]}) == {"code": ["<str>"]}


def test_list_shapes_merge_keys():
    assert shape_of([{"a": 1}, {"b": "x"}]) == [{"a": "<number>", "b": "<str>"}]


def test_merge_shapes_keeps_distinct_codes_and_mixed_types():
    assert merge_shapes({"code": "a"}, {"code": "b"}) == {"code": "a|b"}
    assert merge_shapes({"code": "a"}, {"code": "a"}) == {"code": "a"}
    assert merge_shapes("<str>", {"x": 1}) == {"<variants>": ["<str>", {"x": 1}]}


def test_kept_values_are_format_checked():
    s = shape_of(
        {
            "resourceType": "Patient LEAK7",
            "a": {"code": "LEAK2 free text?", "system": "LEAK3 John Smith"},
            "b": {"contentType": "text/html; name=LEAK6.html"},
            "c": {"code": "29463-7", "system": "http://loinc.org"},
            "d": {"contentType": "Text/HTML ; charset=utf-8"},
            "e": {"contentType": "LEAK8 text"},
        }
    )
    out = json.dumps(s)
    assert "LEAK" not in out
    assert s["resourceType"] == "<str>"
    assert s["a"] == {"code": "<code>", "system": "<str>"}
    assert s["b"] == {"contentType": "text/html"}
    assert s["c"] == {"code": "<code>", "system": "http://loinc.org"}
    assert s["d"] == {"contentType": "text/html"}
    assert s["e"] == {"contentType": "<str>"}


def test_dict_keys_must_look_like_field_names():
    s = shape_of({"JaneDoe": 1, "jane doe": 2, "_birthDate": 3, "valueString": 4})
    assert set(s) == {"<key>", "_birthDate", "valueString"}


def test_trailing_newline_and_non_ascii_are_rejected():
    s = shape_of(
        {
            "a": {"code": "code\n"},
            "b": {"system": "http://x\n"},
            "c": {"resourceType": "Patient\n"},
            "d": {"code": "JoséSmith"},
            "e": {"system": "http://josé"},
            "f": {"contentType": "text/html\n"},
            "name\n": 1,
        }
    )
    assert s["a"] == {"code": "<code>"}  # masked by path; format check below
    assert s["b"] == {"system": "<str>"}
    assert s["c"] == {"resourceType": "<str>"}
    assert s["d"] == {"code": "<code>"}
    assert s["e"] == {"system": "<str>"}
    assert s["f"] == {"contentType": "text/html"}  # stripped by design, clean value
    assert shape_of({"contentType": "text/ht\nml"}) == {"contentType": "<str>"}
    assert "<key>" in s and "name\n" not in s


def test_code_format_checked_on_kept_paths():
    def code(v):
        return shape_of({"resourceType": "Observation", "code": {"code": v}})["code"]["code"]

    assert code("code\n") == "<str>"
    assert code("JoséSmith") == "<str>"
    assert code("LEAK2 free text?") == "<str>"
    assert code("29463-7") == "29463-7"
