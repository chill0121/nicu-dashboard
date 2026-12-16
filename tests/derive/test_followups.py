import typing
from datetime import UTC, datetime, timedelta

import pytest

from nicu.derive import followups
from nicu.derive.followups import (
    CATEGORY_LABELS,
    FollowUp,
    compute,
    mark_reviewed,
    visible,
)
from nicu.extract.schema import EventCategory
from nicu.store.db import connect

LA = "America/Los_Angeles"
NOW = datetime(2026, 1, 20, 20, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "data")


def add_lab(conn, rid, name, flag, at="2026-01-20T10:00:00Z", key="a"):
    conn.execute(
        "INSERT INTO labs (patient_key, resource_id, code, name, flag, at) VALUES (?,?,?,?,?,?)",
        (key, rid, "c", name, flag, at),
    )


def add_event(conn, doc, at, cat, follow=1, quote="q text", key="a"):
    conn.execute(
        "INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote)"
        " VALUES (?,?,?,?,?,?)",
        (key, doc, at, cat, follow, quote),
    )


def add_w(conn, v, at, source="api", key="a"):
    conn.execute(
        "INSERT INTO measurements (patient_key, kind, value, unit, at, source) VALUES (?,?,?,?,?,?)",
        (key, "weight_g", v, "g", at, source),
    )


def test_every_category_has_label():
    cats = set(typing.get_args(EventCategory))
    assert cats == set(CATEGORY_LABELS)


def test_lab_items_and_direction_wording(conn):
    add_lab(conn, "r1", "Potassium", "H")
    add_lab(conn, "r2", "Sodium", "LL")
    add_lab(conn, "r3", "Glucose", "A")
    add_lab(conn, "r4", "Calcium", "N")
    add_lab(conn, "r5", "Iron", None)
    items = {i.dedupe_key: i for i in compute(conn, "a", LA, NOW)}
    assert set(items) == {"lab:r1", "lab:r2", "lab:r3"}
    assert items["lab:r1"].label == "Lab flagged high: Potassium"
    assert items["lab:r2"].label == "Lab flagged low: Sodium"
    assert items["lab:r3"].label == "Lab flagged abnormal: Glucose"
    assert items["lab:r1"].source == "lab" and items["lab:r1"].quote is None
    assert items["lab:r1"].source_ref == "r1"


def test_lab_name_sanitized(conn):
    add_lab(conn, "r1", "Bad<script>name", "H")
    add_lab(conn, "r2", "x" * 61, "H")
    add_lab(conn, "r3", None, "L")
    labels = {i.dedupe_key: i.label for i in compute(conn, "a", LA, NOW)}
    assert labels["lab:r1"] == "Lab flagged high: (name unavailable)"
    assert labels["lab:r2"] == "Lab flagged high: (name unavailable)"
    assert labels["lab:r3"] == "Lab flagged low: (name unavailable)"


def test_note_item_label_fixed_quote_carried(conn):
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "transfusion", quote="SECRET WORDS")
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "antibiotics", follow=0)
    (item,) = compute(conn, "a", LA, NOW)
    assert item.source == "note" and item.category == "transfusion"
    assert item.label == CATEGORY_LABELS["transfusion"]
    assert "SECRET" not in item.label
    assert item.quote == "SECRET WORDS"
    assert item.dedupe_key == "note:a:2026-01-20:transfusion"
    assert item.source_ref == "d1"


def test_duplicate_category_same_local_day_collapses(conn):
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "procedure")
    add_event(conn, "d2", "2026-01-20T18:00:00Z", "procedure")
    add_event(conn, "d3", "2026-01-21T10:00:00Z", "procedure")  # next local day
    items = compute(conn, "a", LA, NOW)
    assert len(items) == 2


def test_local_day_boundary(conn):
    # 02:00Z Jan 21 is Jan 20 local
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "procedure")
    add_event(conn, "d2", "2026-01-21T02:00:00Z", "procedure")
    assert len(compute(conn, "a", LA, NOW)) == 1


def test_patients_do_not_collide(conn):
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "procedure", key="a")
    add_event(conn, "d2", "2026-01-20T10:00:00Z", "procedure", key="b")
    ka = compute(conn, "a", LA, NOW)[0].dedupe_key
    kb = compute(conn, "b", LA, NOW)[0].dedupe_key
    assert ka != kb
    mark_reviewed(conn, ka, "a", "me", NOW)
    assert compute(conn, "b", LA, NOW)[0].reviewed is False


def test_mark_reviewed_state_and_persistence(conn):
    add_lab(conn, "r1", "Potassium", "H")
    mark_reviewed(conn, "lab:r1", "a", "parent", NOW)
    (item,) = compute(conn, "a", LA, NOW)
    assert item.reviewed and item.reviewed_by == "parent"
    assert item.reviewed_at == NOW.isoformat()


def test_review_survives_rebuilds(conn):
    from nicu.extract.facts import rebuild_fact_tables
    from nicu.normalize import rebuild_normalized

    mark_reviewed(conn, "lab:r1", "a", "parent", NOW)
    rebuild_normalized(conn, "a")
    rebuild_fact_tables(conn, "a")
    assert conn.execute("SELECT COUNT(*) FROM followup_review").fetchone()[0] == 1
    add_lab(conn, "r1", "Potassium", "H")
    assert compute(conn, "a", LA, NOW)[0].reviewed


def test_amended_note_keeps_review(conn):
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "procedure")
    key = compute(conn, "a", LA, NOW)[0].dedupe_key
    mark_reviewed(conn, key, "a", "p", NOW)
    # amendment: fact tables rebuilt, same doc, new text, same day and category
    conn.execute("DELETE FROM note_events")
    add_event(conn, "d1", "2026-01-20T10:05:00Z", "procedure", quote="changed")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.dedupe_key == key and item.reviewed


def test_visible_drops_reviewed_after_three_days():
    def fu(k, rev_at):
        return FollowUp(
            k,
            "lab",
            "lab",
            "l",
            "2026-01-01T00:00:00+00:00",
            "r",
            None,
            rev_at is not None,
            "p" if rev_at else None,
            rev_at,
        )

    items = [
        fu("u", None),
        fu("fresh", (NOW - timedelta(days=2, hours=23)).isoformat()),
        fu("old", (NOW - timedelta(days=3, minutes=1)).isoformat()),
    ]
    assert [i.dedupe_key for i in visible(items, NOW)] == ["u", "fresh"]


def test_old_unreviewed_still_computed(conn):
    add_lab(conn, "r1", "Potassium", "H", at="2025-12-01T10:00:00Z")
    assert len(compute(conn, "a", LA, NOW)) == 1


def test_weight_down_fires_once_and_clears(conn):
    add_w(conn, 1500, "2026-01-17T18:00:00Z")
    add_w(conn, 1490, "2026-01-18T18:00:00Z")
    assert [i for i in compute(conn, "a", LA, NOW) if i.source == "computed"] == []
    add_w(conn, 1480, "2026-01-19T18:00:00Z")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.source == "computed" and item.quote is None
    assert item.dedupe_key == "calc:a:weight_down:2026-01-17"
    # a fourth lower day keeps the same key (fires once)
    add_w(conn, 1470, "2026-01-20T18:00:00Z")
    (again,) = compute(conn, "a", LA, NOW)
    assert again.dedupe_key == item.dedupe_key
    # weight rises: clears
    add_w(conn, 1500, "2026-01-21T18:00:00Z")
    assert compute(conn, "a", LA, NOW + timedelta(days=1)) == []


def test_weight_flat_does_not_fire_and_api_wins(conn):
    add_w(conn, 1500, "2026-01-17T18:00:00Z")
    add_w(conn, 1490, "2026-01-18T18:00:00Z")
    add_w(conn, 1480, "2026-01-19T18:00:00Z", "api")
    add_w(conn, 1600, "2026-01-19T19:00:00Z", "note")  # ignored: api wins
    assert len(compute(conn, "a", LA, NOW)) == 1
    add_w(conn, 1480, "2026-01-20T18:00:00Z", "api")  # equal, not lower
    assert compute(conn, "a", LA, NOW) == []


def test_module_exports():
    assert followups.visible is visible
