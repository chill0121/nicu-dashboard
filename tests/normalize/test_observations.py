from nicu.normalize.observations import vitals_and_labs

from .conftest import obs, put


def meas(conn):
    return vitals_and_labs(conn, "twin_a")[0]


def test_weight_kg_converts_to_grams_and_g_stays(conn):
    put(conn, "twin_a", obs("o1", "29463-7", 1.5, "kg"))
    put(conn, "twin_a", obs("o2", "3141-9", 1800, "g", when="2026-01-03T00:00:00Z"))
    rows = meas(conn)
    assert [(r["kind"], r["value"], r["unit"]) for r in rows] == [
        ("weight_g", 1500.0, "g"),
        ("weight_g", 1800.0, "g"),
    ]
    assert rows[0]["at"] == "2026-01-02T03:00:00Z"
    assert rows[0]["source"] == "api" and rows[0]["source_id"] == "o1"


def test_weight_outside_range_is_dropped_and_counted(conn):
    put(conn, "twin_a", obs("o1", "29463-7", 250, "g"))
    put(conn, "twin_a", obs("o2", "29463-7", 9, "kg"))
    put(conn, "twin_a", obs("o3", "29463-7", 300, "g"))
    put(conn, "twin_a", obs("o4", "29463-7", 8000, "g"))
    from nicu.normalize.observations import collect

    measurements, _, dropped, _ = collect(conn, "twin_a")
    assert [m["source_id"] for m in measurements] == ["o3", "o4"]
    assert dropped == 2


def test_other_vitals_map_to_kinds(conn):
    codes = {
        "9843-4": ("head_cm", "cm"),
        "8302-2": ("length_cm", "cm"),
        "8306-3": ("length_cm", "cm"),
        "8310-5": ("temp_c", "Cel"),
        "8867-4": ("heart_rate", "/min"),
        "9279-1": ("resp_rate", "/min"),
        "2708-6": ("spo2", "%"),
        "59408-5": ("spo2", "%"),
    }
    for i, (loinc, (_, unit)) in enumerate(codes.items()):
        put(conn, "twin_a", obs(f"o{i}", loinc, 10, unit))
    assert sorted(r["kind"] for r in meas(conn)) == sorted(k for k, _ in codes.values())


def test_blood_pressure_components(conn):
    bp = obs("bp1", "85354-9", 0, "mm[Hg]")
    del bp["valueQuantity"]
    bp["component"] = [
        {
            "code": {"coding": [{"system": "http://loinc.org", "code": "8480-6"}]},
            "valueQuantity": {"value": 62, "unit": "mmHg"},
        },
        {
            "code": {"coding": [{"system": "http://loinc.org", "code": "8462-4"}]},
            "valueQuantity": {"value": 35, "unit": "mmHg"},
        },
    ]
    put(conn, "twin_a", bp)
    rows = meas(conn)
    assert {r["kind"]: r["value"] for r in rows} == {"bp_sys": 62.0, "bp_dia": 35.0}
    assert all(r["source_id"] == "bp1" for r in rows)


def test_no_usable_timestamp_is_skipped(conn):
    put(conn, "twin_a", obs("o1", "8867-4", 150, "/min", when=None))
    put(conn, "twin_a", obs("o2", "8867-4", 150, "/min", when="not a date"))
    assert meas(conn) == []


def test_naive_timestamp_is_utc(conn):
    put(conn, "twin_a", obs("o1", "8867-4", 150, "/min", when="2026-01-02T03:00:00"))
    put(conn, "twin_a", obs("o2", "8867-4", 150, "/min", when="2026-01-02T03:00:00-05:00"))
    assert [r["at"] for r in meas(conn)] == ["2026-01-02T03:00:00Z", "2026-01-02T08:00:00Z"]


def test_labs_keep_flag_and_reference_range(conn):
    lab = obs("l1", "718-7", 9.1, "g/dL", category="laboratory")
    lab["code"]["coding"][0]["display"] = "Hemoglobin"
    lab["interpretation"] = [{"coding": [{"code": "L"}]}]
    lab["referenceRange"] = [{"low": {"value": 13.5}, "high": {"value": 17.5}}]
    put(conn, "twin_a", lab)
    text_lab = obs("l2", "600-7", 0, "x", when="2026-01-03T00:00:00Z", category="laboratory")
    del text_lab["valueQuantity"]
    text_lab["valueString"] = "No growth"
    put(conn, "twin_a", text_lab)
    _, labs = vitals_and_labs(conn, "twin_a")
    first = labs[0]
    assert (first["code"], first["name"], first["value"], first["unit"]) == (
        "718-7",
        "Hemoglobin",
        9.1,
        "g/dL",
    )
    assert (first["flag"], first["ref_low"], first["ref_high"]) == ("L", 13.5, 17.5)
    assert first["resource_id"] == "l1" and first["first_seen"]
    assert labs[1]["value"] is None and labs[1]["value_text"] == "No growth"


def test_lab_without_timestamp_skipped_and_vitals_not_in_labs(conn):
    put(conn, "twin_a", obs("l1", "718-7", 9.1, "g/dL", category="laboratory", when=None))
    put(conn, "twin_a", obs("o1", "8867-4", 150, "/min"))
    measurements, labs = vitals_and_labs(conn, "twin_a")
    assert labs == [] and len(measurements) == 1


VOCAB = {
    "weight_g", "length_cm", "head_cm", "temp_c", "heart_rate", "resp_rate",
    "spo2", "bp_sys", "bp_dia",
}


def test_kinds_are_within_the_fixed_vocabulary():
    from nicu.normalize.observations import KINDS

    assert set(KINDS.values()) == VOCAB


def test_unconvertible_unit_is_counted(conn):
    from nicu.normalize.observations import collect

    put(conn, "twin_a", obs("o1", "29463-7", 3, "[lb_av]"))
    put(conn, "twin_a", obs("o2", "29463-7", 2, "kg"))
    measurements, _, dropped, skipped = collect(conn, "twin_a")
    assert (len(measurements), dropped, skipped) == (1, 0, 1)
