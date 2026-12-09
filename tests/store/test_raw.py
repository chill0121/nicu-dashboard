import json
from datetime import UTC, datetime, timedelta

from nicu.store.db import connect
from nicu.store.raw import Change, latest_resources, upsert_raw

T0 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def obs(text="a", last_updated="2026-01-01T00:00:00Z", rid="obs-1"):
    return {
        "resourceType": "Observation",
        "id": rid,
        "text": {"div": text},
        "meta": {"lastUpdated": last_updated},
    }


def test_first_insert_is_new(tmp_path):
    conn = connect(tmp_path)
    assert upsert_raw(conn, "twin_a", obs(), T0) is Change.NEW


def test_same_content_is_unchanged_and_updates_last_seen(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", obs(), T0)
    later = T0 + timedelta(hours=1)
    assert upsert_raw(conn, "twin_a", obs(), later) is Change.UNCHANGED
    row = conn.execute("SELECT first_seen, last_seen FROM raw_resources").fetchone()
    assert row["first_seen"] == T0.isoformat()
    assert row["last_seen"] == later.isoformat()


def test_amended_resource_is_changed_and_both_versions_kept(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", obs("a"), T0)
    assert upsert_raw(conn, "twin_a", obs("b"), T0 + timedelta(hours=1)) is Change.CHANGED
    assert conn.execute("SELECT count(*) FROM raw_resources").fetchone()[0] == 2
    latest = latest_resources(conn, "twin_a", "Observation")
    assert len(latest) == 1
    assert latest[0]["text"]["div"] == "b"


def test_meta_only_change_is_unchanged(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", obs(last_updated="2026-01-01T00:00:00Z"), T0)
    r = upsert_raw(conn, "twin_a", obs(last_updated="2026-02-01T00:00:00Z"), T0)
    assert r is Change.UNCHANGED


def test_patients_are_isolated(tmp_path):
    conn = connect(tmp_path)
    assert upsert_raw(conn, "twin_a", obs(), T0) is Change.NEW
    assert upsert_raw(conn, "twin_b", obs(), T0) is Change.NEW


def test_revert_to_earlier_version_is_changed_and_becomes_latest(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", obs("a"), T0)
    upsert_raw(conn, "twin_a", obs("b"), T0 + timedelta(hours=1))
    assert upsert_raw(conn, "twin_a", obs("a"), T0 + timedelta(hours=2)) is Change.CHANGED
    assert conn.execute("SELECT count(*) FROM raw_resources").fetchone()[0] == 2
    assert latest_resources(conn, "twin_a", "Observation")[0]["text"]["div"] == "a"
    assert upsert_raw(conn, "twin_a", obs("a"), T0 + timedelta(hours=3)) is Change.UNCHANGED


def test_latest_resources_one_row_per_id_on_timestamp_tie(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "twin_a", obs("a"), T0)
    upsert_raw(conn, "twin_a", obs("b"), T0)
    latest = latest_resources(conn, "twin_a", "Observation")
    assert len(latest) == 1
    assert latest[0]["text"]["div"] == "b"


def test_data_dir_and_db_file_are_private(tmp_path):
    import os
    import stat

    from nicu.store.db import connect

    d = tmp_path / "data"
    d.mkdir(mode=0o755)
    connect(d).close()
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(d / "nicu.db").st_mode) == 0o600
    new = tmp_path / "fresh" / "sub"
    connect(new).close()
    assert stat.S_IMODE(os.stat(new).st_mode) == 0o700


ADHERENCE = "http://hl7.org/fhir/us/core/StructureDefinition/us-core-medication-adherence"


def med_request(asserted, adherence="taking"):
    return {
        "resourceType": "MedicationRequest",
        "id": "mr-1",
        "extension": [
            {
                "url": ADHERENCE,
                "extension": [
                    {"url": "dateAsserted", "valueDateTime": asserted},
                    {"url": "medicationAdherence", "valueCodeableConcept": {"text": adherence}},
                ],
            }
        ],
    }


def test_volatile_date_asserted_is_unchanged(tmp_path):
    conn = connect(tmp_path)
    assert upsert_raw(conn, "k", med_request("2026-01-01T00:00:00Z"), T0) == Change.NEW
    later = T0 + timedelta(hours=1)
    assert upsert_raw(conn, "k", med_request("2026-01-02T09:09:09Z"), later) == Change.UNCHANGED
    # stored JSON keeps the original, unmodified resource
    stored = latest_resources(conn, "k", "MedicationRequest")[0]
    assert stored == med_request("2026-01-01T00:00:00Z")


def test_adherence_change_is_changed(tmp_path):
    conn = connect(tmp_path)
    upsert_raw(conn, "k", med_request("2026-01-01T00:00:00Z"), T0)
    later = T0 + timedelta(hours=1)
    res = upsert_raw(conn, "k", med_request("2026-01-01T00:00:00Z", "not-taking"), later)
    assert res == Change.CHANGED


def test_content_hash_does_not_mutate_input():
    from nicu.store.raw import content_hash

    r = med_request("2026-01-01T00:00:00Z")
    snapshot = json.loads(json.dumps(r))
    content_hash(r)
    assert r == snapshot
