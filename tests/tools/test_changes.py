import json
from datetime import UTC, date, datetime, timedelta

from nicu.cli import main
from nicu.config import Config, FhirConfig, PatientConfig
from nicu.store.db import connect
from nicu.store.raw import upsert_raw
from nicu.tools.changes import build_changes, format_changes

T1 = datetime(2026, 2, 1, 12, tzinfo=UTC)
T2 = T1 + timedelta(days=1)
T3 = T1 + timedelta(days=2)
S = "LEAKSENT"
URL = "http://example.org/fhir/ext-a"


def _cfg(tmp_path):
    return Config(
        fhir=FhirConfig("https://x.test/", "c", "http://127.0.0.1/cb", "openid"),
        patients=(
            PatientConfig("twin_a", "Labelled Baby", date(2026, 1, 1), 30, 0),
            PatientConfig("twin_b", "Other Label", date(2026, 1, 1), 30, 0),
        ),
        data_dir=tmp_path,
        keychain_service="svc-changes",
    )


def _pair(tmp_path, old, new, rtype="Observation", rid="r1"):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", {"resourceType": rtype, "id": rid, **old}, T1)
    upsert_raw(conn, "twin_a", {"resourceType": rtype, "id": rid, **new}, T2)
    return build_changes(conn, _cfg(tmp_path))


def _paths(rep, rtype="Observation"):
    return rep["twin_a"][rtype]["paths"]


def test_changed_added_removed_leaves(tmp_path):
    rep = _pair(
        tmp_path,
        {"status": S + "1", "gone": S + "2", "same": "x", "nest": {"a": 1, "b": 2}},
        {"status": S + "3", "new": S + "4", "same": "x", "nest": {"a": 1, "b": 3}},
    )
    assert rep["twin_a"]["Observation"]["resources_changed"] == 1
    assert _paths(rep) == {"status": 1, "gone": 1, "new": 1, "nest.b": 1}
    assert "truncated" not in rep["twin_a"]["Observation"]


def test_added_subtree_reports_leaf_paths(tmp_path):
    rep = _pair(tmp_path, {}, {"code": {"coding": [{"system": S, "code": S}]}})
    assert _paths(rep) == {"code.coding[].system": 1, "code.coding[].code": 1}


def test_list_element_change_uses_brackets(tmp_path):
    rep = _pair(
        tmp_path,
        {"given": ["a", "b"], "name": [{"family": "x"}]},
        {"given": ["a", "c"], "name": [{"family": "y"}]},
    )
    assert _paths(rep) == {"given[]": 1, "name[].family": 1}


def test_list_length_change(tmp_path):
    rep = _pair(tmp_path, {"given": ["a"]}, {"given": ["a", "b"]})
    assert _paths(rep) == {"given[]": 1}


def test_extension_url_only_when_safe(tmp_path):
    def ext(url):
        return [{"url": url, "valueString": "v"}]

    def ext_changed(url):
        return [{"url": url, "valueString": S}]

    for i, (url, expect) in enumerate(
        [
            (URL, f"extension[url={URL}].valueString"),
            ("urn:oid:1.2.3", "extension[url=urn:oid:1.2.3].valueString"),
            ("http://bad host/" + S, "extension[].valueString"),
            ("ftp://x.test/a", "extension[].valueString"),
            ("http://café.test/a", "extension[].valueString"),
            ("http://x.test/" + "a" * 250, "extension[].valueString"),
            (5, "extension[].valueString"),
        ]
    ):
        d = tmp_path / f"case{i}"
        d.mkdir()
        rep = _pair(d, {"extension": ext(url)}, {"extension": ext_changed(url)})
        assert _paths(rep) == {expect: 1}, url
        assert S not in json.dumps(rep)


def test_modifier_extension_and_nested(tmp_path):
    old = {"modifierExtension": [{"url": URL, "extension": [{"url": URL + "2", "valueString": "a"}]}]}
    new = {"modifierExtension": [{"url": URL, "extension": [{"url": URL + "2", "valueString": "b"}]}]}
    rep = _pair(tmp_path, old, new)
    assert _paths(rep) == {
        f"modifierExtension[url={URL}].extension[url={URL}2].valueString": 1
    }


def test_odd_segments(tmp_path):
    rep = _pair(tmp_path, {"bad key!": 1, "café": 1, "k" * 41: 1}, {"bad key!": 2, "café": 2, "k" * 41: 2})
    assert _paths(rep) == {"(odd)": 1}


def test_meta_ignored(tmp_path):
    rep = _pair(
        tmp_path,
        {"meta": {"lastUpdated": S + "a"}, "status": "a"},
        {"meta": {"lastUpdated": S + "b"}, "status": "b"},
    )
    assert _paths(rep) == {"status": 1}
    # a resource whose only differences are in meta has the same hash: not a change
    d = tmp_path / "m"
    d.mkdir()
    rep = _pair(d, {"meta": {"v": "1"}}, {"meta": {"v": "2"}})
    assert rep["twin_a"] == {}


def test_single_version_and_unchanged_not_reported(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", {"resourceType": "Patient", "id": "p", "x": 1}, T1)
    upsert_raw(conn, "twin_a", {"resourceType": "Patient", "id": "p", "x": 1}, T2)
    upsert_raw(conn, "twin_a", {"resourceType": "Observation", "id": "o", "x": 1}, T1)
    rep = build_changes(conn, _cfg(tmp_path))
    assert rep == {"twin_a": {}, "twin_b": {}}


def test_only_two_newest_versions_compared(tmp_path):
    conn = connect(tmp_path)
    for t, v in [(T1, {"a": 1, "b": 1}), (T2, {"a": 2, "b": 1}), (T3, {"a": 2, "b": 2})]:
        upsert_raw(conn, "twin_a", {"resourceType": "Observation", "id": "r", **v}, t)
    rep = build_changes(conn, _cfg(tmp_path))
    assert _paths(rep) == {"b": 1}


def test_counts_across_resources_sorted(tmp_path):
    conn = connect(tmp_path)
    for rid, old, new in [
        ("r1", {"a": 1, "z": 1}, {"a": 2, "z": 2}),
        ("r2", {"a": 1, "m": 1}, {"a": 2, "m": 2}),
        ("r3", {"a": 1}, {"a": 1}),
    ]:
        upsert_raw(conn, "twin_a", {"resourceType": "Observation", "id": rid, **old}, T1)
        upsert_raw(conn, "twin_a", {"resourceType": "Observation", "id": rid, **new}, T2)
    obs = build_changes(conn, _cfg(tmp_path))["twin_a"]["Observation"]
    assert obs["resources_changed"] == 2
    assert list(obs["paths"].items()) == [("a", 2), ("m", 1), ("z", 1)]


def test_cap_at_25_paths(tmp_path):
    old = {f"k{i:02d}": 1 for i in range(30)}
    new = {f"k{i:02d}": 2 for i in range(30)}
    obs = _pair(tmp_path, old, new)["twin_a"]["Observation"]
    assert len(obs["paths"]) == 25 and obs["truncated"] is True
    exact = tmp_path / "e"
    exact.mkdir()
    obs = _pair(exact, {f"k{i}": 1 for i in range(25)}, {f"k{i}": 2 for i in range(25)})["twin_a"]["Observation"]
    assert len(obs["paths"]) == 25 and "truncated" not in obs


def test_no_values_in_report_or_text(tmp_path):
    rep = _pair(
        tmp_path,
        {"valueString": S + "old", "name": [{"family": S + "f1"}], "extension": [{"url": URL, "valueString": S + "e1"}]},
        {"valueString": S + "new", "name": [{"family": S + "f2"}], "extension": [{"url": URL, "valueString": S + "e2"}]},
    )
    text = format_changes(rep)
    assert S not in json.dumps(rep) and S not in text
    assert "twin_a:" in text and "  Observation: 1 resources changed" in text
    assert "    valueString: 1" in text
    assert "Labelled Baby" not in text


CONFIG = """
data_dir = "{data_dir}"
keychain_service = "svc-changes"

[fhir]
base_url = "https://fhir.example.test/R4/"
client_id = "c"
redirect_uri = "http://127.0.0.1:8765/callback"
scopes = "openid"

[[patients]]
key = "twin_a"
label = "Twin A"
birth_date = 2026-01-01
ga_weeks = 30
ga_days = 0
"""


def test_cli_changes(tmp_path, memory_keyring, capsys):
    data = tmp_path / "data"
    data.mkdir()
    cfg = data / "config.toml"
    cfg.write_text(CONFIG.format(data_dir=data))
    conn = connect(data)
    upsert_raw(conn, "twin_a", {"resourceType": "Observation", "id": "o", "v": S + "1"}, T1)
    upsert_raw(conn, "twin_a", {"resourceType": "Observation", "id": "o", "v": S + "2"}, T2)
    conn.close()
    assert main(["changes", "--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines() == ["twin_a:", "  Observation: 1 resources changed", "    v: 1"]


# --- fix round 1: version ordering, sorting, resource type labels ---
def _obs(**fields):
    return {"resourceType": "Observation", "id": "r", **fields}


def _latest(conn):
    from nicu.store.raw import latest_resources

    return latest_resources(conn, "twin_a", "Observation")[0]


def test_a_b_a_compares_current_with_the_one_before(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", _obs(a=1, b=1), T1)
    upsert_raw(conn, "twin_a", _obs(a=2, b=1), T2)  # B
    upsert_raw(conn, "twin_a", _obs(a=1, b=1), T3)  # back to A
    assert _latest(conn)["a"] == 1
    assert _paths(build_changes(conn, _cfg(tmp_path))) == {"a": 1}


def test_a_b_a_with_equal_last_seen_uses_seq(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", _obs(a=1, c=1), T1)
    upsert_raw(conn, "twin_a", _obs(a=2, c=1), T1)  # B, same timestamp
    upsert_raw(conn, "twin_a", _obs(a=1, c=1), T1)  # A again, same timestamp
    assert _latest(conn)["a"] == 1
    rep = build_changes(conn, _cfg(tmp_path))
    assert rep["twin_a"]["Observation"]["resources_changed"] == 1
    assert _paths(rep) == {"a": 1}


def test_older_seen_at_inserted_later_is_not_current(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", _obs(a=1, b=1), T2)  # A
    upsert_raw(conn, "twin_a", _obs(a=2, b=1), T3)  # B, current
    upsert_raw(conn, "twin_a", _obs(a=1, b=2), T1)  # older version arriving late
    assert _latest(conn)["a"] == 2
    # current is B, the one before is A (T2): only "a" differs, not "b"
    assert _paths(build_changes(conn, _cfg(tmp_path))) == {"a": 1}


def test_higher_count_sorts_before_alphabetical(tmp_path):
    conn = connect(tmp_path)
    for rid, old, new in [
        ("r1", {"a": 1, "z": 1}, {"a": 2, "z": 2}),
        ("r2", {"z": 1}, {"z": 2}),
    ]:
        upsert_raw(conn, "twin_a", {"resourceType": "Observation", "id": rid, **old}, T1)
        upsert_raw(conn, "twin_a", {"resourceType": "Observation", "id": rid, **new}, T2)
    obs = build_changes(conn, _cfg(tmp_path))["twin_a"]["Observation"]
    assert list(obs["paths"].items()) == [("z", 2), ("a", 1)]


def test_odd_resource_type_is_sanitized(tmp_path):
    odd = f"<{S}-type>"
    rep = _pair(tmp_path, {"x": 1}, {"x": 2}, rtype=odd)
    assert list(rep["twin_a"]) == ["(redacted)"]
    assert S not in json.dumps(rep) and S not in format_changes(rep)
    assert "  (redacted): 1 resources changed" in format_changes(rep)
