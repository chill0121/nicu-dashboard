import hashlib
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


def lk(day, *ids, key="a"):
    """Expected lab-day key (fix round I9): date plus a digest of the sorted resource ids."""
    digest = hashlib.sha1(",".join(sorted(ids)).encode()).hexdigest()[:10]
    return f"labs:{key}:{day}:{digest}"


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


def test_labs_grouped_into_one_item_per_local_day(conn):
    add_lab(conn, "r1", "Potassium", "H")
    add_lab(conn, "r2", "Sodium", "L", at="2026-01-20T12:00:00Z")
    add_lab(conn, "r3", "Glucose", "A")
    add_lab(conn, "r4", "Calcium", "N")
    add_lab(conn, "r5", "Iron", None)
    add_lab(conn, "r6", "BUN", "H", at="2026-01-19T10:00:00Z")
    items = {i.dedupe_key: i for i in compute(conn, "a", LA, NOW)}
    today_key = lk("2026-01-20", "r1", "r2", "r3")
    assert set(items) == {today_key, lk("2026-01-19", "r6")}
    day = items[today_key]
    assert day.label == "Labs flagged: Potassium, Glucose, Sodium"
    assert "high" not in day.label and "low" not in day.label
    assert day.source == "lab" and day.category == "lab_flag" and day.quote is None
    assert day.at == "2026-01-20T12:00:00Z" and day.last_seen_at == day.at
    assert day.source_ref == "2026-01-20"
    assert items[lk("2026-01-19", "r6")].label == "Labs flagged: BUN"


def test_lab_day_uses_local_date(conn):
    add_lab(conn, "r1", "Potassium", "H", at="2026-01-21T02:00:00Z")  # Jan 20 local
    add_lab(conn, "r2", "Sodium", "H", at="2026-01-20T10:00:00Z")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.dedupe_key == lk("2026-01-20", "r1", "r2")


def test_lab_label_up_to_five_names_then_more(conn):
    names = ["A1", "B2", "C3", "D4", "E5", "F6", "G7"]
    for i, n in enumerate(names):
        add_lab(conn, f"r{i}", n, "H", at=f"2026-01-20T10:0{i}:00Z")
    add_lab(conn, "dup", "A1", "H", at="2026-01-20T11:00:00Z")  # same name: listed once
    (item,) = compute(conn, "a", LA, NOW)
    assert item.label == "Labs flagged: A1, B2, C3, D4, E5, +2 more"


def test_critical_lab_day_prefix(conn):
    add_lab(conn, "r1", "Potassium", "H")
    add_lab(conn, "r2", "Sodium", "LL")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.label == "Critical lab flagged: Potassium, Sodium"
    add_lab(conn, "r3", "Glucose", "HH", at="2026-01-19T10:00:00Z")
    labels = {i.dedupe_key: i.label for i in compute(conn, "a", LA, NOW)}
    assert labels[lk("2026-01-19", "r3")] == "Critical lab flagged: Glucose"


def test_lab_patients_do_not_collide(conn):
    add_lab(conn, "r1", "Potassium", "H", key="a")
    add_lab(conn, "r2", "Potassium", "H", key="b")
    assert compute(conn, "a", LA, NOW)[0].dedupe_key == lk("2026-01-20", "r1")
    assert compute(conn, "b", LA, NOW)[0].dedupe_key == lk("2026-01-20", "r2", key="b")


def test_lab_name_sanitized(conn):
    add_lab(conn, "r1", "Bad<script>name", "H")
    add_lab(conn, "r2", "x" * 61, "H")
    add_lab(conn, "r3", None, "L")
    add_lab(conn, "r4", "Sodium", "L")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.label == "Labs flagged: (name unavailable), Sodium"
    assert "script" not in item.label


def test_only_last_three_local_days_of_labs_visible(conn):
    for d in (17, 18, 19, 20):
        add_lab(conn, f"r{d}", "Potassium", "H", at=f"2026-01-{d}T18:00:00Z")
    items = compute(conn, "a", LA, NOW)
    assert len(items) == 4  # compute keeps everything; visibility is visible()
    keys = [i.dedupe_key for i in visible(items, NOW)]
    assert keys == [lk("2026-01-20", "r20"), lk("2026-01-19", "r19"), lk("2026-01-18", "r18")]
    # local midnight: Jan 21 00:00 PST = 08:00Z hides Jan 18
    later = datetime(2026, 1, 21, 8, 0, tzinfo=UTC)
    assert len(visible(compute(conn, "a", LA, later), later)) == 2
    assert len(visible(compute(conn, "a", LA, later), later - timedelta(seconds=1))) == 3


def test_reviewed_lab_day_still_limited_to_three_days(conn):
    add_lab(conn, "r1", "Potassium", "H", at="2026-01-10T18:00:00Z")
    mark_reviewed(conn, lk("2026-01-10", "r1"), "a", "p", NOW)
    assert visible(compute(conn, "a", LA, NOW), NOW) == []


def test_note_item_label_fixed_quote_carried(conn):
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "transfusion", quote="SECRET WORDS")
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "antibiotics", follow=0)
    (item,) = compute(conn, "a", LA, NOW)
    assert item.source == "note" and item.category == "transfusion"
    assert item.label == CATEGORY_LABELS["transfusion"]
    assert "SECRET" not in item.label
    assert item.quote == "SECRET WORDS"
    norm = "secret words"
    digest = hashlib.sha1(norm[:80].encode()).hexdigest()[:12]
    assert item.dedupe_key == f"note:a:transfusion:{digest}"
    assert item.source_ref == "d1"
    assert item.at == item.last_seen_at == "2026-01-20T10:00:00Z"


def test_copy_forward_quote_dedupes_across_days(conn):
    add_event(conn, "d1", "2026-01-18T10:00:00Z", "procedure", quote="Eye exam 1/27")
    add_event(conn, "d2", "2026-01-19T10:00:00Z", "procedure", quote="  eye  EXAM 1/27 ")
    add_event(conn, "d3", "2026-01-20T10:00:00Z", "procedure", quote="Eye exam 1/27")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.at == "2026-01-18T10:00:00Z"
    assert item.last_seen_at == "2026-01-20T10:00:00Z"
    assert item.source_ref == "d3" and item.quote == "Eye exam 1/27"


def test_digits_are_kept_in_the_quote_key(conn):
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "procedure", quote="Eye exam 1/27")
    add_event(conn, "d2", "2026-01-20T11:00:00Z", "procedure", quote="Eye exam 2/03")
    assert len(compute(conn, "a", LA, NOW)) == 2


def test_same_quote_other_category_is_another_item(conn):
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "procedure", quote="Eye exam 1/27")
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "test_planned", quote="Eye exam 1/27")
    assert len(compute(conn, "a", LA, NOW)) == 2


def test_different_quotes_same_day_and_category_are_separate(conn):
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "procedure", quote="one thing")
    add_event(conn, "d2", "2026-01-20T18:00:00Z", "procedure", quote="another thing")
    assert len(compute(conn, "a", LA, NOW)) == 2


def test_note_item_hidden_when_no_longer_in_recent_notes(conn):
    add_event(conn, "d1", "2026-01-15T10:00:00Z", "procedure", quote="old plan")
    add_event(conn, "d2", "2026-01-18T10:00:00Z", "procedure", quote="recent plan")
    items = compute(conn, "a", LA, NOW)
    assert len(items) == 2
    assert [i.quote for i in visible(items, NOW)] == ["recent plan"]
    edge = datetime(2026, 1, 21, 10, 0, tzinfo=UTC)  # exactly 3 days after last seen
    assert [i.quote for i in visible(items, edge)] == ["recent plan"]
    assert visible(items, edge + timedelta(seconds=1)) == []


def test_reviewed_note_item_follows_review_rule_only(conn):
    add_event(conn, "d1", "2026-01-10T10:00:00Z", "procedure", quote="old plan")
    key = compute(conn, "a", LA, NOW)[0].dedupe_key
    mark_reviewed(conn, key, "a", "p", NOW - timedelta(days=1))
    assert len(visible(compute(conn, "a", LA, NOW), NOW)) == 1
    later = NOW + timedelta(days=3)
    assert visible(compute(conn, "a", LA, later), later) == []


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
    mark_reviewed(conn, lk("2026-01-20", "r1"), "a", "parent", NOW)
    (item,) = compute(conn, "a", LA, NOW)
    assert item.reviewed and item.reviewed_by == "parent"
    assert item.reviewed_at == NOW.isoformat()


def test_review_survives_rebuilds(conn):
    from nicu.extract.facts import rebuild_fact_tables
    from nicu.normalize import rebuild_normalized

    mark_reviewed(conn, lk("2026-01-20", "r1"), "a", "parent", NOW)
    rebuild_normalized(conn, "a")
    rebuild_fact_tables(conn, "a")
    assert conn.execute("SELECT COUNT(*) FROM followup_review").fetchone()[0] == 1
    add_lab(conn, "r1", "Potassium", "H")
    assert compute(conn, "a", LA, NOW)[0].reviewed


def test_review_follows_the_quote_across_rebuilds_and_days(conn):
    add_event(conn, "d1", "2026-01-19T10:00:00Z", "procedure", quote="Eye exam 1/27")
    key = compute(conn, "a", LA, NOW)[0].dedupe_key
    mark_reviewed(conn, key, "a", "p", NOW)
    # fact tables rebuilt; the copy-forward text appears in a later note too
    conn.execute("DELETE FROM note_events")
    add_event(conn, "d1", "2026-01-19T10:05:00Z", "procedure", quote="Eye exam 1/27")
    add_event(conn, "d2", "2026-01-20T10:00:00Z", "procedure", quote="eye exam 1/27")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.dedupe_key == key and item.reviewed


def test_changed_quote_is_a_new_item(conn):
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "procedure", quote="Eye exam 1/27")
    key = compute(conn, "a", LA, NOW)[0].dedupe_key
    mark_reviewed(conn, key, "a", "p", NOW)
    conn.execute("DELETE FROM note_events")
    add_event(conn, "d1", "2026-01-20T10:05:00Z", "procedure", quote="Eye exam moved to 1/29")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.dedupe_key != key and not item.reviewed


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


def test_first_and_last_seen_do_not_depend_on_row_order(conn):
    add_event(conn, "d3", "2026-01-20T10:00:00Z", "procedure", quote="Eye exam 1/27")
    add_event(conn, "d1", "2026-01-18T10:00:00Z", "procedure", quote="Eye exam 1/27")
    add_event(conn, "d2", "2026-01-19T10:00:00Z", "procedure", quote="Eye exam 1/27")
    (item,) = compute(conn, "a", LA, NOW)
    assert (item.at, item.last_seen_at, item.source_ref) == (
        "2026-01-18T10:00:00Z", "2026-01-20T10:00:00Z", "d3")


def test_first_and_last_seen_compare_instants_not_text(conn):
    add_event(conn, "late", "2026-01-20T02:00:00-08:00", "procedure", quote="Eye exam 1/27")
    add_event(conn, "early", "2026-01-20T09:00:00Z", "procedure", quote="Eye exam 1/27")
    (item,) = compute(conn, "a", LA, NOW)
    assert (item.at, item.source_ref) == ("2026-01-20T09:00:00Z", "late")


# --- fix round I9, M1, M6 --------------------------------------------------------


def test_new_lab_same_day_after_review_is_a_new_unreviewed_item(conn):
    add_lab(conn, "r1", "BUN", "H", at="2026-01-20T17:00:00Z")  # 09:00 local
    (first,) = compute(conn, "a", LA, NOW)
    mark_reviewed(conn, first.dedupe_key, "a", "parent", NOW)
    add_lab(conn, "r2", "Potassium", "HH", at="2026-01-20T22:00:00Z")  # 14:00 local
    later = NOW + timedelta(hours=3)
    (item,) = compute(conn, "a", LA, later)
    assert item.dedupe_key != first.dedupe_key and not item.reviewed
    assert item.label == "Critical lab flagged: BUN, Potassium"
    assert visible([item], later) == [item]


def test_lab_key_falls_back_to_code_and_time_without_resource_id(conn):
    conn.execute("INSERT INTO labs (patient_key, resource_id, code, name, flag, at)"
                 " VALUES ('a', NULL, 'c1', 'BUN', 'H', '2026-01-20T10:00:00Z')")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.dedupe_key == lk("2026-01-20", "c1@2026-01-20T10:00:00Z")


def test_trivial_quote_variants_are_one_item(conn):
    base = ("Consider repeat head ultrasound at term equivalent age to evaluate for "
            "late findings")
    assert len(base) > 80
    add_event(conn, "d1", "2026-01-18T10:00:00Z", "test_planned", quote=base + ".")
    add_event(conn, "d2", "2026-01-19T10:00:00Z", "test_planned", quote="- " + base.upper())
    add_event(conn, "d3", "2026-01-20T10:00:00Z", "test_planned",
              quote="  " + base.replace(" ", "  ") + " and white matter injury;")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.at == "2026-01-18T10:00:00Z" and item.source_ref == "d3"


def test_quote_key_strips_edge_punctuation_only():
    assert followups.quote_key("Eye exam 1/27.") == followups.quote_key("eye exam 1/27")
    assert followups.quote_key("Eye exam 1/27") != followups.quote_key("Eye exam 1/28")


def test_followup_repr_hides_the_quote(conn):
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "procedure", quote="SECRET WORDS")
    (item,) = compute(conn, "a", LA, NOW)
    text = repr(item) + str(item)
    assert "SECRET" not in text and "secret" not in text
    assert item.dedupe_key in text


# --- dated items ---------------------------------------------------------------------
def shown(conn, now=NOW):
    return visible(compute(conn, "a", LA, now), now)


def test_reviewed_dated_item_stays_until_its_date_passes(conn):
    add_event(conn, "d1", "2026-01-19T10:00:00Z", "test_planned", quote="Eye exam booked 1/27")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.due.day.isoformat() == "2026-01-27"
    mark_reviewed(conn, item.dedupe_key, "a", "p", NOW)
    (kept,) = shown(conn, datetime(2026, 1, 28, 7, 0, tzinfo=UTC))  # 11 PM on Jan 27, local
    assert kept.reviewed
    assert shown(conn, datetime(2026, 1, 28, 9, 0, tzinfo=UTC)) == []


def test_unreviewed_dated_item_stays_when_notes_stop_repeating_it(conn):
    add_event(conn, "d1", "2026-01-10T10:00:00Z", "test_planned", quote="Eye exam booked 1/27")
    assert len(shown(conn)) == 1
    assert shown(conn, NOW + timedelta(days=10)) == []


def test_same_dated_quote_under_two_categories_is_one_item(conn):
    add_event(conn, "d1", "2026-01-19T10:00:00Z", "test_planned", quote="Eye exam booked 1/27")
    add_event(conn, "d2", "2026-01-20T10:00:00Z", "other", quote="Eye exam booked 1/27.")
    (item,) = shown(conn)
    mark_reviewed(conn, item.dedupe_key, "a", "p", NOW)
    (item,) = shown(conn)
    assert item.reviewed


def test_different_appointments_on_one_day_stay_separate(conn):
    add_event(conn, "d1", "2026-01-19T10:00:00Z", "test_planned", quote="Eye exam booked 1/27")
    add_event(conn, "d1", "2026-01-19T10:00:00Z", "other", quote="Lactation visit 1/27")
    assert len(shown(conn)) == 2


def test_review_made_before_entities_were_decoded_still_counts(conn):
    old = followups.quote_key("Eye exam (&lt;32 weeks)")
    mark_reviewed(conn, f"note:a:test_planned:{old}", "a", "p", NOW)
    add_event(conn, "d1", "2026-01-20T10:00:00Z", "test_planned", quote="Eye exam (<32 weeks)")
    (item,) = compute(conn, "a", LA, NOW)
    assert item.reviewed
