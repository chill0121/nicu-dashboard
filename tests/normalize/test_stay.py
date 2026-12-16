from nicu.normalize.stay import stay_from_raw

from .conftest import put


def enc(eid, start=None, end=None):
    period = {k: v for k, v in (("start", start), ("end", end)) if v}
    return {"resourceType": "Encounter", "id": eid, "period": period}


def test_no_encounter_gives_none(conn):
    assert stay_from_raw(conn, "twin_a") is None


def test_admitted_and_discharged(conn):
    put(conn, "twin_a", enc("e1", "2026-01-01T10:00:00Z", "2026-02-01T10:00:00Z"))
    assert stay_from_raw(conn, "twin_a") == {
        "admitted_at": "2026-01-01T10:00:00Z",
        "discharged_at": "2026-02-01T10:00:00Z",
    }


def test_open_encounter_has_no_discharge(conn):
    put(conn, "twin_a", enc("e1", "2026-01-01T10:00:00"))
    assert stay_from_raw(conn, "twin_a") == {
        "admitted_at": "2026-01-01T10:00:00Z",
        "discharged_at": None,
    }


def test_two_encounters_use_earliest_start(conn):
    put(conn, "twin_a", enc("e1", "2026-01-05T00:00:00Z"))
    put(conn, "twin_a", enc("e2", "2026-01-01T00:00:00Z"))
    assert stay_from_raw(conn, "twin_a")["admitted_at"] == "2026-01-01T00:00:00Z"


def test_encounter_without_start_ignored(conn):
    put(conn, "twin_a", enc("e1"))
    assert stay_from_raw(conn, "twin_a") is None
