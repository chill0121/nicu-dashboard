from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path

import pytest

from nicu.config import AiConfig, Config, FhirConfig
from nicu.derive import brady, followups
from nicu.derive.age import age_info
from nicu.derive.timeutil import today as local_today
from nicu.store import runs
from nicu.store.db import connect
from nicu.synthetic.generator import FAKE_END_DATE, generate_stay
from nicu.synthetic.load import load_synthetic
from nicu.web.views import build_overview, fmt_rel_day, fmt_weight

TZ = "America/Los_Angeles"
NOW = datetime(
    FAKE_END_DATE.year, FAKE_END_DATE.month, FAKE_END_DATE.day, 23, 0, tzinfo=UTC
)


def make_cfg(patients):
    return Config(
        fhir=FhirConfig("https://f.test/", "c", "http://127.0.0.1:1/cb", "openid"),
        patients=tuple(patients),
        data_dir=Path("/nonexistent-synthetic"),
        keychain_service="svc-synthetic",
        timezone=TZ,
        ai=AiConfig(),
    )


@cache
def patients():
    return generate_stay().patients


@pytest.fixture
def loaded(tmp_path):
    """Fresh database, for tests that write."""
    conn = connect(tmp_path)
    stay = generate_stay()
    load_synthetic(conn, stay, NOW)
    return conn, make_cfg(stay.patients), stay


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    """One loaded database for the tests that only read."""
    conn = connect(tmp_path_factory.mktemp("overview"))
    stay = generate_stay()
    load_synthetic(conn, stay, NOW)
    yield conn, make_cfg(stay.patients), stay
    conn.close()


def card(vm, key):
    return next(c for c in vm.cards if c.key == key)


def test_cards_in_config_order_with_labels(shared):
    conn, cfg, _ = shared
    vm = build_overview(conn, cfg, NOW)
    assert [c.key for c in vm.cards] == ["twin_a", "twin_b"]
    assert [c.label for c in vm.cards] == ["Twin A", "Twin B"]


def test_age_and_stay_text(shared):
    conn, cfg, _ = shared
    p = cfg.patients[0]
    stay_row = conn.execute(
        "SELECT * FROM stay WHERE patient_key=?", (p.key,)
    ).fetchone()
    info = age_info(p, dict(stay_row), local_today(NOW, TZ), tz=TZ)
    c = card(build_overview(conn, cfg, NOW), "twin_a")
    assert f"day {info.day_of_life}" in c.age_text.lower()
    assert f"{info.corrected_weeks}w{info.corrected_days}d" in c.age_text.replace(
        " ", ""
    )
    assert str(info.stay_days) in c.stay_text


def test_weight_with_signed_change_and_trend(shared):
    conn, cfg, _ = shared
    c = card(build_overview(conn, cfg, NOW), "twin_a")
    assert c.weight_text.endswith(" g") and c.weight_text != "not stated"
    assert c.weight_change_text.startswith(("Up ", "Down ", "No change"))
    assert "(" not in c.weight_change_text
    assert 1 < len(c.trend) <= 7
    assert c.tags["weight_text"] in ("from note", "")  # flowsheet values carry no tag (6b)


def test_fmt_weight_and_rel_day():
    assert fmt_weight(1234.0) == "1,234 g"
    assert fmt_weight(None) == "not stated"
    now = datetime(2031, 3, 31, 3, 0, tzinfo=UTC)  # local 2031-03-30 evening
    assert fmt_rel_day(datetime(2031, 3, 31, 2, 0, tzinfo=UTC), now, TZ) == "today"
    assert fmt_rel_day(datetime(2031, 3, 30, 2, 0, tzinfo=UTC), now, TZ) == "yesterday"
    assert (
        fmt_rel_day(datetime(2031, 3, 27, 20, 0, tzinfo=UTC), now, TZ) == "3 days ago"
    )


def test_twin_without_data_shows_not_stated(tmp_path):
    conn = connect(tmp_path)
    cfg = make_cfg(patients())
    vm = build_overview(conn, cfg, NOW)
    assert vm.updated_at_text == "never"
    assert vm.last_run_ok is False
    assert vm.last_success_text is None
    assert vm.followup_count == 0
    for c in vm.cards:
        for name in (
            "age_text",
            "stay_text",
            "weight_text",
            "weight_change_text",
            "length_head_text",
            "feeding_text",
            "brady_text",
            "resp_text",
            "new_results_text",
            "notable_text",
        ):
            assert getattr(c, name), name
        assert c.weight_text == "not stated"
        assert c.feeding_text == "not stated"
        assert c.stay_text == "not stated"
        assert c.trend == []
        assert c.visits == []
        assert c.followups == []
        assert len(c.brady_strip) == 7
        assert all(n is None for _, n, _ in c.brady_strip)


def test_brady_text_comes_from_tracker(shared):
    conn, cfg, _ = shared
    t = brady.tracker(conn, "twin_a", TZ, NOW)
    c = card(build_overview(conn, cfg, NOW), "twin_a")
    assert t.today_text in c.brady_text
    if t.since_last_text:
        assert t.since_last_text in c.brady_text
    assert [n for _, n, _ in c.brady_strip] == [n for _, n in t.strip_7d]
    assert [f for _, _, f in c.brady_strip] == list(t.day_flags_7d.values())


def test_count_only_brady_never_shows_hours(tmp_path):
    conn = connect(tmp_path)
    cfg = make_cfg(patients())
    note_at = "2031-03-31T15:00:00+00:00"
    conn.execute(
        "INSERT INTO visits (patient_key, doc_id, at, role) VALUES ('twin_a','d1',?,'nurse')",
        (note_at,),
    )
    conn.execute(
        "INSERT INTO brady_events (patient_key, doc_id, at, count, count_stated, time_text,"
        " event_date_text, period_text, quote) VALUES ('twin_a','d1',?,3,3,NULL,NULL,NULL,'q')",
        (note_at,),
    )
    conn.commit()
    t = brady.tracker(conn, "twin_a", TZ, NOW)
    assert t.since_last_text and "last recorded" in t.since_last_text
    c = card(build_overview(conn, cfg, NOW), "twin_a")
    assert "last recorded" in c.brady_text
    assert "hour" not in c.brady_text.lower()


def test_visits_most_recent_first_and_relative(tmp_path):
    conn = connect(tmp_path)
    cfg = make_cfg(patients())
    rows = [
        ("d1", "2031-03-31T20:00:00+00:00", "nurse"),  # today (local 13:00)
        ("d2", "2031-03-30T20:00:00+00:00", "music_therapy"),  # yesterday
        ("d3", "2031-03-28T20:00:00+00:00", "dietitian"),  # 3 days ago
        ("d4", "2031-03-31T07:30:00+00:00", "lactation"),  # today, 00:30 local
        ("d5", "2031-03-31T06:30:00+00:00", "other"),  # ignored role
    ]
    for d, at, role in rows:
        conn.execute(
            "INSERT INTO visits (patient_key, doc_id, at, role) VALUES ('twin_a',?,?,?)",
            (d, at, role),
        )
    conn.commit()
    c = card(build_overview(conn, cfg, NOW), "twin_a")
    assert [r.split(" · ")[0] for _, r in c.visits] == [
        "today", "today", "yesterday", "3 days ago"]  # 6b: relative and absolute together
    assert all(" · " in r for _, r in c.visits)
    assert c.visits[0][0].lower() == "nurse"
    assert c.visits[2][0].lower() == "music therapy"
    assert card(build_overview(conn, cfg, NOW), "twin_b").visits == []


def test_feeding_text_order_and_tags(tmp_path):
    conn = connect(tmp_path)
    cfg = make_cfg(patients())
    at = "2031-03-31T18:00:00+00:00"
    conn.execute(
        "INSERT INTO feeding_orders (patient_key, doc_id, at, cal_per_oz, milk, fortifier, route,"
        " volume_ml, duration_min, ml_per_kg_day, interval_hours)"
        " VALUES ('twin_a','d1',?,24,'breast','HMF','ng',30,30,150,3)",
        (at,),
    )
    conn.execute(
        "INSERT INTO intakes (patient_key, doc_id, at, total_ml, ml_per_kg, quote)"
        " VALUES ('twin_a','d1',?,240,120,'q')",
        (at,),
    )
    conn.execute(
        "INSERT INTO idfs_scores (patient_key, doc_id, at, readiness, quality)"
        " VALUES ('twin_a','d1',?,2,3)",
        (at,),
    )
    conn.commit()
    c = card(build_overview(conn, cfg, NOW), "twin_a")
    t = c.feeding_text
    assert t.startswith("ordered")
    assert t.index("ordered") < t.index("intake") < t.index("IDFS")
    assert c.tags["feeding_text"] == "from note"
    assert card(build_overview(conn, cfg, NOW), "twin_b").tags["feeding_text"] == ""


def test_resp_results_and_notable(tmp_path):
    conn = connect(tmp_path)
    cfg = make_cfg(patients())
    conn.execute(
        "INSERT INTO resp_support (patient_key, doc_id, at, mode, quote)"
        " VALUES ('twin_a','d1','2031-03-31T18:00:00+00:00','high_flow','q')"
    )
    conn.execute(
        "INSERT INTO labs (patient_key, resource_id, code, name, flag, at)"
        " VALUES ('twin_a','r1','c','Hematocrit',NULL,'2031-03-31T10:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO labs (patient_key, resource_id, code, name, flag, at)"
        " VALUES ('twin_a','r2','c','Sodium',NULL,'2031-03-20T10:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote)"
        " VALUES ('twin_a','d1','2031-03-30T20:00:00+00:00','transfusion',0,'secret quote')"
    )
    conn.commit()
    c = card(build_overview(conn, cfg, NOW), "twin_a")
    assert "high flow" in c.resp_text.lower()
    assert c.new_results_text == "none new since the last update"  # Task 7b definition
    assert "Transfusion" in c.notable_text and "yesterday" in c.notable_text
    assert "secret quote" not in c.notable_text
    b = card(build_overview(conn, cfg, NOW), "twin_b")
    assert b.resp_text == b.new_results_text == b.notable_text == "not stated"


def test_run_status_texts(tmp_path):
    conn = connect(tmp_path)
    cfg = make_cfg(patients())
    ok_start = NOW - timedelta(hours=5)
    rid = runs.start_run(conn, "pipeline", ok_start)
    runs.record_patient_result(conn, rid, "twin_a", runs.PatientResult("ok"))
    runs.finish_run(conn, rid, ok_start + timedelta(minutes=2))
    vm = build_overview(conn, cfg, NOW)
    assert vm.last_run_ok is True
    assert vm.last_success_text and vm.updated_at_text.startswith("4 h ago · ")  # 6b
    rid2 = runs.start_run(conn, "web", NOW - timedelta(hours=1))
    runs.record_patient_result(
        conn, rid2, "twin_a", runs.PatientResult("error", error="x")
    )
    runs.finish_run(conn, rid2, NOW - timedelta(minutes=58))
    rid3 = runs.start_run(conn, "web", NOW - timedelta(minutes=1))  # still running
    vm2 = build_overview(conn, cfg, NOW)
    assert rid3 and vm2.last_run_ok is False
    assert vm2.last_success_text == vm.last_success_text
    assert vm2.updated_at_text == vm.updated_at_text
    assert vm.run_state == "ok" and vm2.run_state == "failed"


def test_followup_count_matches_visible_and_excludes_reviewed(loaded):
    conn, cfg, _ = loaded
    expected = {}
    for p in cfg.patients:
        items = followups.visible(followups.compute(conn, p.key, TZ, NOW), NOW)
        expected[p.key] = [i for i in items if not i.reviewed]
    vm = build_overview(conn, cfg, NOW)
    assert vm.followup_count == sum(len(v) for v in expected.values())
    for c in vm.cards:
        assert len(c.followups) == len(expected[c.key])
    victim = next((k for k, v in expected.items() if v), None)
    assert victim is not None, "synthetic stay should yield a follow-up"
    followups.mark_reviewed(
        conn, expected[victim][0].dedupe_key, victim, "Parent 1", NOW
    )
    vm2 = build_overview(conn, cfg, NOW)
    assert vm2.followup_count == vm.followup_count - 1
    assert len(card(vm2, victim).followups) == len(expected[victim]) - 1


def test_two_twins_sharing_a_quote_are_independent(tmp_path):
    conn = connect(tmp_path)
    cfg = make_cfg(patients())
    for key in ("twin_a", "twin_b"):
        conn.execute(
            "INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote)"
            " VALUES (?,'d1','2031-03-31T18:00:00+00:00','antibiotics',1,'same shared quote')",
            (key,),
        )
    conn.commit()
    vm = build_overview(conn, cfg, NOW)
    assert vm.followup_count == 2
    a_item = card(vm, "twin_a").followups[0]
    followups.mark_reviewed(conn, a_item.dedupe_key, "twin_a", "Parent 1", NOW)
    vm2 = build_overview(conn, cfg, NOW)
    assert card(vm2, "twin_a").followups == []
    assert len(card(vm2, "twin_b").followups) == 1
    assert vm2.followup_count == 1
    assert "same shared quote" not in repr(card(vm2, "twin_b"))


def test_naive_now_rejected(shared):
    conn, cfg, _ = shared
    with pytest.raises(ValueError):
        build_overview(conn, cfg, NOW.replace(tzinfo=None))
