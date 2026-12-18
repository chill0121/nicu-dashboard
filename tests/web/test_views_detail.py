from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path

import pytest

from nicu.config import AiConfig, Config, FhirConfig
from nicu.derive import followups
from nicu.store import runs
from nicu.store.db import connect
from nicu.synthetic.generator import FAKE_END_DATE, generate_stay
from nicu.synthetic.load import load_synthetic
from nicu.web.views import (
    PREVIEW_CHARS,
    BradyVM,
    DetailVM,
    FeedingVM,
    GrowthVM,
    LabVM,
    NoteVM,
    build_detail,
    build_note,
    build_overview,
)

TZ = "America/Los_Angeles"
NOW = datetime(
    FAKE_END_DATE.year, FAKE_END_DATE.month, FAKE_END_DATE.day, 23, 0, tzinfo=UTC
)


@cache
def patients():
    return generate_stay().patients


def make_cfg():
    return Config(
        fhir=FhirConfig("https://f.test/", "c", "http://127.0.0.1:1/cb", "openid"),
        patients=tuple(patients()),
        data_dir=Path("/nonexistent-synthetic"),
        keychain_service="svc-synthetic",
        timezone=TZ,
        ai=AiConfig(),
    )


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    """One loaded database for the tests that only read."""
    conn = connect(tmp_path_factory.mktemp("detail"))
    load_synthetic(conn, generate_stay(), NOW)
    yield conn, make_cfg()
    conn.close()


@pytest.fixture
def empty(tmp_path):
    return connect(tmp_path), make_cfg()


def test_unknown_key_raises(shared):
    conn, cfg = shared
    with pytest.raises(KeyError):
        build_detail(conn, cfg, "twin_z", NOW)


def test_header_matches_overview_card(shared):
    conn, cfg = shared
    d = build_detail(conn, cfg, "twin_a", NOW)
    card = next(c for c in build_overview(conn, cfg, NOW).cards if c.key == "twin_a")
    assert isinstance(d, DetailVM)
    assert d.header.key == "twin_a" and d.header.label == "Twin A"
    assert d.header.age_text == card.age_text
    assert d.header.stay_text == card.stay_text
    assert d.summary.none_yet is True


def test_growth_series_cover_the_stay(shared):
    conn, cfg = shared
    g = build_detail(conn, cfg, "twin_a", NOW).growth
    assert isinstance(g, GrowthVM)
    assert len(g.weight) > 7
    days = [d for d, _ in g.weight]
    assert days == sorted(days) and len(set(days)) == len(days)
    assert all(isinstance(v, float) for _, v in g.weight)


def test_feeding_parts_and_intake_series(shared):
    conn, cfg = shared
    f = build_detail(conn, cfg, "twin_a", NOW).feeding
    assert isinstance(f, FeedingVM)
    assert f.intake_series, "synthetic stay has intake rows"
    days = [d for d, _ in f.intake_series]
    assert days == sorted(days) and len(set(days)) == len(days)
    for text in (f.order_text, f.latest_feed_text, f.idfs_text, f.intake_text):
        assert text


def test_brady_matches_overview_text(shared):
    conn, cfg = shared
    d = build_detail(conn, cfg, "twin_a", NOW)
    card = next(c for c in build_overview(conn, cfg, NOW).cards if c.key == "twin_a")
    assert isinstance(d.brady, BradyVM)
    assert d.brady.text == card.brady_text
    assert d.brady.strip == card.brady_strip
    assert d.brady.total_text


def test_followups_are_visible_items_with_reviewed_ones_kept(tmp_path):
    conn = connect(tmp_path)
    for key in ("twin_a", "twin_b"):
        conn.execute(
            "INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote)"
            " VALUES (?,'d1','2031-03-31T18:00:00+00:00','antibiotics',1,'same shared quote')",
            (key,),
        )
    conn.commit()
    cfg = make_cfg()
    a = build_detail(conn, cfg, "twin_a", NOW).followups
    assert len(a) == 1 and not a[0].reviewed and a[0].quote_available
    assert a[0].reviewed_by_text == ""
    followups.mark_reviewed(conn, a[0].dedupe_key, "twin_a", "Parent One", NOW)
    a2 = build_detail(conn, cfg, "twin_a", NOW).followups
    assert [(i.reviewed, i.reviewed_by_text) for i in a2] == [(True, "Parent One")]
    b = build_detail(conn, cfg, "twin_b", NOW).followups
    assert len(b) == 1 and not b[0].reviewed and b[0].reviewed_by_text == ""
    assert "same shared quote" not in repr(b)


def test_notes_newest_first_with_bounded_preview(shared):
    conn, cfg = shared
    notes = build_detail(conn, cfg, "twin_a", NOW).notes
    assert notes and all(isinstance(n, NoteVM) for n in notes)
    assert all(n.doc_id.startswith("twin_a") for n in notes)
    assert all(len(n.preview) <= PREVIEW_CHARS for n in notes)
    assert all(n.type_label and n.role_label and n.written_local for n in notes)
    assert all(n.version_count == 1 for n in notes)
    rows = conn.execute(
        "SELECT doc_id FROM notes WHERE patient_key='twin_a' AND written_at <= ?"
        " ORDER BY written_at DESC, doc_id DESC",
        (NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),),
    ).fetchall()
    assert [n.doc_id for n in notes] == [r["doc_id"] for r in rows]


def test_long_note_preview_is_cut_at_200_and_full_text_kept(tmp_path):
    conn = connect(tmp_path)
    text = ("word " * 120).strip() + "\n\nend"
    conn.execute(
        "INSERT INTO notes (patient_key, doc_id, written_at, type_label, text, status)"
        " VALUES ('twin_a','long','2031-03-31T10:00:00+00:00','Progress Notes',?,'ok')",
        (text,),
    )
    conn.commit()
    cfg = make_cfg()
    n = build_detail(conn, cfg, "twin_a", NOW).notes[0]
    assert 0 < len(n.preview) <= 200
    assert "\n" not in n.preview
    assert n.role_label == "not stated"
    full = build_note(conn, "twin_a", "long")
    assert full is not None and full.text == text
    assert full.preview == n.preview


def test_version_count_comes_from_raw_versions(tmp_path):
    conn = connect(tmp_path)
    conn.execute(
        "INSERT INTO notes (patient_key, doc_id, written_at, type_label, text, status)"
        " VALUES ('twin_a','n1','2031-03-31T10:00:00+00:00','Progress Notes','t','ok')"
    )
    for v in ("h1", "h2", "h3"):
        conn.execute(
            "INSERT INTO raw_resources VALUES ('twin_a','DocumentReference','n1',?,'{}','x','x',1)",
            (v,),
        )
    conn.execute(  # same id under the other twin must not count
        "INSERT INTO raw_resources VALUES ('twin_b','DocumentReference','n1','h9','{}','x','x',1)"
    )
    conn.commit()
    assert build_detail(conn, make_cfg(), "twin_a", NOW).notes[0].version_count == 3
    assert build_note(conn, "twin_a", "n1").version_count == 3


def test_build_note_other_twin_or_missing_is_none(shared):
    conn, _ = shared
    row = conn.execute(
        "SELECT doc_id FROM notes WHERE patient_key='twin_b' LIMIT 1"
    ).fetchone()
    assert build_note(conn, "twin_b", row["doc_id"]) is not None
    assert build_note(conn, "twin_a", row["doc_id"]) is None
    assert build_note(conn, "twin_a", "no-such-note") is None


def test_twins_with_the_same_doc_id_stay_apart(tmp_path):
    conn = connect(tmp_path)
    for key, text in (("twin_a", "alpha text"), ("twin_b", "beta text")):
        conn.execute(
            "INSERT INTO notes (patient_key, doc_id, written_at, type_label, text, status)"
            " VALUES (?,'same','2031-03-31T10:00:00+00:00','Progress Notes',?,'ok')",
            (key, text),
        )
    conn.commit()
    assert build_note(conn, "twin_a", "same").text == "alpha text"
    assert build_note(conn, "twin_b", "same").text == "beta text"
    assert [n.preview for n in build_detail(conn, make_cfg(), "twin_b", NOW).notes] == [
        "beta text"
    ]


def test_labs_latest_per_test_flag_trend_and_new_first(tmp_path):
    conn = connect(tmp_path)
    rows = [
        ("r1", "bili", "Bilirubin total", 6.4, "N", "2031-03-27T12:00:00+00:00"),
        ("r2", "bili", "Bilirubin total", 9.0, "N", "2031-03-29T12:00:00+00:00"),
        ("r3", "bili", "Bilirubin total", 14.2, "H", "2031-03-31T12:00:00+00:00"),
        ("r4", "na", "Sodium", 139.0, "N", "2031-03-31T13:00:00+00:00"),
    ]
    for rid, code, name, val, flag, at in rows:
        first_seen = "2031-03-31T20:00:00+00:00" if rid in ("r3", "r4") else at
        conn.execute(
            "INSERT INTO labs (patient_key, resource_id, code, name, value, unit, flag, at,"
            " first_seen) VALUES ('twin_a',?,?,?,?,'mg/dL',?,?,?)",
            (rid, code, name, val, flag, at, first_seen),
        )
    conn.execute(  # other twin's lab must not appear
        "INSERT INTO labs (patient_key, resource_id, code, name, value, flag, at, first_seen)"
        " VALUES ('twin_b','x','k','Potassium',4.0,'N','2031-03-31T14:00:00+00:00',"
        "'2031-03-31T20:00:00+00:00')"
    )
    # two successful syncs: the labs seen in the later one are new
    for start, end in ((NOW - timedelta(hours=10), NOW - timedelta(hours=9)),
                       (NOW - timedelta(hours=4), NOW - timedelta(hours=3))):  # fmt: skip
        rid = runs.start_run(conn, "pipeline", start)
        runs.record_patient_result(conn, rid, "twin_a", runs.PatientResult("ok"))
        runs.finish_run(conn, rid, end)
    conn.commit()
    labs = build_detail(conn, make_cfg(), "twin_a", NOW).labs
    assert all(isinstance(x, LabVM) for x in labs)
    assert [x.name for x in labs] == ["Bilirubin total", "Sodium"]
    assert "Potassium" not in repr(labs)
    bili = next(x for x in labs if x.name == "Bilirubin total")
    assert bili.value_text == "14.2 mg/dL"
    assert bili.flagged and bili.flag_text
    assert bili.trend == [6.4, 9.0, 14.2]
    assert bili.is_new
    assert all(x.is_new for x in labs)


def test_labs_not_new_when_seen_before_previous_sync(tmp_path):
    conn = connect(tmp_path)
    conn.execute(
        "INSERT INTO labs (patient_key, resource_id, code, name, value, flag, at, first_seen)"
        " VALUES ('twin_a','r1','na','Sodium',139,'N','2031-03-30T10:00:00+00:00',"
        "'2031-03-30T10:30:00+00:00')"
    )
    conn.execute(
        "INSERT INTO labs (patient_key, resource_id, code, name, value, flag, at, first_seen)"
        " VALUES ('twin_a','r2','k','Potassium',4,'H','2031-03-31T10:00:00+00:00',"
        "'2031-03-31T21:00:00+00:00')"
    )
    for start, end in ((NOW - timedelta(hours=10), NOW - timedelta(hours=9)),
                       (NOW - timedelta(hours=4), NOW - timedelta(hours=3))):  # fmt: skip
        rid = runs.start_run(conn, "pipeline", start)
        runs.record_patient_result(conn, rid, "twin_a", runs.PatientResult("ok"))
        runs.finish_run(conn, rid, end)
    labs = build_detail(conn, make_cfg(), "twin_a", NOW).labs
    assert [(x.name, x.is_new) for x in labs] == [
        ("Potassium", True),
        ("Sodium", False),
    ]


def test_sparse_twin_has_empty_lists_and_not_stated_texts(empty):
    conn, cfg = empty
    d = build_detail(conn, cfg, "twin_b", NOW)
    assert d.followups == [] and d.labs == [] and d.notes == []
    assert d.growth.weight == d.growth.length == d.growth.head == []
    assert d.growth.latest_text == "not stated"
    assert d.feeding.intake_series == []
    for text in (d.feeding.order_text, d.feeding.latest_feed_text, d.feeding.idfs_text,
                 d.feeding.intake_text, d.header.stay_text):  # fmt: skip
        assert text == "not stated"
    assert d.brady.text and len(d.brady.strip) == 7
    assert d.summary.none_yet is True


def test_naive_now_rejected(shared):
    conn, cfg = shared
    with pytest.raises(ValueError):
        build_detail(conn, cfg, "twin_a", NOW.replace(tzinfo=None))
