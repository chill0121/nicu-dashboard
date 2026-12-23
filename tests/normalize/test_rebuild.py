from nicu.normalize import rebuild_normalized

from .conftest import binary, docref, obs, put

TABLES = ("measurements", "labs", "stay", "notes")


def seed(conn, key):
    put(conn, key, obs("o1", "29463-7", 1.5, "kg"))
    put(conn, key, obs("l1", "718-7", 9.1, "g/dL", category="laboratory"))
    put(conn, key, docref("d1"))
    put(conn, key, binary("b1", "<p>hi</p>"))
    put(
        conn,
        key,
        {"resourceType": "Encounter", "id": "e1", "period": {"start": "2026-01-01T00:00:00Z"}},
    )


def dump(conn, key):
    return {
        t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} WHERE patient_key=? ORDER BY rowid", (key,))]
        for t in TABLES
    }


def test_rebuild_twice_gives_identical_rows_and_no_duplicates(conn):
    seed(conn, "twin_a")
    counts = rebuild_normalized(conn, "twin_a")
    first = dump(conn, "twin_a")
    assert counts["measurements"] == 1 and counts["labs"] == 1
    assert counts["stay"] == 1 and counts["notes"] == 1
    assert counts["skipped_unit"] == 0
    assert rebuild_normalized(conn, "twin_a") == counts
    assert dump(conn, "twin_a") == first


def test_rebuild_only_touches_one_patient(conn):
    seed(conn, "twin_a")
    seed(conn, "twin_b")
    rebuild_normalized(conn, "twin_b")
    b = dump(conn, "twin_b")
    rebuild_normalized(conn, "twin_a")
    assert dump(conn, "twin_b") == b
    assert dump(conn, "twin_a")["notes"]


def test_rebuild_keeps_note_facts_followup_review_and_note_sourced_rows(conn):
    seed(conn, "twin_a")
    conn.executescript(
        """
        INSERT INTO measurements VALUES ('twin_a','weight',1400,'g','2026-01-01T00:00:00Z','note','d1','q');
        INSERT INTO measurements VALUES ('twin_a','weight',9999,'g','2026-01-01T00:00:00Z','api','old',NULL);
        INSERT INTO feeds VALUES ('twin_a','d1','2026-01-01T00:00:00Z',30,NULL,'ng','EBM','q');
        INSERT INTO brady_events VALUES ('twin_a','d1','2026-01-01T00:00:00Z',1,NULL,NULL,NULL,'q',NULL,1,'current');
        INSERT INTO note_facts VALUES ('twin_a','d1','v','p','m','ok','{}',1,1,0.0,'2026-01-01T00:00:00Z',NULL,NULL,NULL);
        INSERT INTO followup_review VALUES ('k','twin_a','me','2026-01-01T00:00:00Z');
        """
    )
    conn.commit()
    rebuild_normalized(conn, "twin_a")
    sources = [r[0] for r in conn.execute("SELECT source FROM measurements ORDER BY source, value")]
    assert sources == ["api", "note"]  # stale api row replaced, note row kept
    for t in ("feeds", "brady_events", "note_facts", "followup_review"):
        assert conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 1
