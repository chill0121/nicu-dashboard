# ruff: noqa: F811
"""The newest shift's share by mouth, and exact daily shares over a rounded line (invented data)."""
from datetime import timedelta

from nicu.derive.pathhome import path_home
from nicu.derive.timeutil import today as local_today
from nicu.web.views import _feeding_parts, _share_marks, build_overview
from tests.web.test_audit_fixes import at, note
from tests.web.test_path_home import put, section
from tests.web.test_task7b import NOW, empty  # noqa: F401


def nurse(conn, when, percent, doc="n"):
    conn.execute("INSERT INTO visits VALUES ('twin_a',?,?,'nurse')", (doc, when))
    put(conn, "oral_totals", doc_id=doc, at=when, percent=percent, period="shift", quote=f"Nippled {percent}% in 12 hrs")


def doctor(conn, cfg, when, days_back, po, total, doc="p", running=""):
    """A doctor's table for the 7 AM day that began `days_back` days ago and the one after it."""
    d = local_today(NOW, cfg.timezone) - timedelta(days=days_back)
    a, b, c = (f"{d + timedelta(days=n):%m/%d/%y}" for n in range(3))
    third, tot3 = po // 3, total // 3
    r, rt = running or ("", "")
    text = (f"Date | {a} 0700 - {b} 0659 | {b} 0700 - {c} 0659\n"
            "Shift | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total\n"
            f"P.O. | {third} | {third} | {third} | {po} | {r} | | | {r}\n"
            f"Shift Total | {tot3} | {tot3} | {tot3} | {total} | {rt} | | | {rt}\n")
    note(conn, doc, when, "physician_neonatology", text)
    conn.commit()


def rough(conn, when, doc="r"):
    put(conn, "oral_totals", doc_id=doc, at=when, percent=50, period="not_stated", quote="taking ~50% PO")


def tile(conn, cfg):
    return build_overview(conn, cfg, NOW).cards[0].feed_tile_bottles


def test_the_nurses_shift_share_shows_when_no_bottle_has_an_amount(empty):
    conn, cfg = empty
    put(conn, "intakes", doc_id="i", at=at(-1, 13), total_ml=360, ml_per_kg=None)
    nurse(conn, at(-1, 18, 49), 40)
    assert tile(conn, cfg) == "Latest shift 40% by mouth \u00b7 note yesterday 6:49 PM"
    assert "Latest shift" in section(conn, cfg)[1] and "40% by mouth" in section(conn, cfg)[1]
    assert "latest shift 40% by mouth" in _feeding_parts(conn, "twin_a", NOW, cfg.timezone)[1]


def test_the_newer_of_bottle_and_shift_is_on_the_tile(empty):
    conn, cfg = empty
    put(conn, "intakes", doc_id="i", at=at(-1, 13), total_ml=360, ml_per_kg=None)
    put(conn, "feeds", doc_id="s", at=at(-1, 18), volume_ml=17, route="bottle", quote="Bottle 17 mL")
    assert tile(conn, cfg).startswith("Latest bottle 17 mL")
    nurse(conn, at(-1, 18, 49), 40)
    assert tile(conn, cfg).startswith("Latest shift 40%")
    rows = section(conn, cfg)[1]
    assert "Latest bottles" in rows and "Latest shift" in rows


def test_an_old_shift_is_not_the_latest(empty):
    conn, cfg = empty
    nurse(conn, at(-3, 18), 40)
    assert tile(conn, cfg) == "" and "Latest shift" not in section(conn, cfg)[1]


def test_the_table_gives_a_shift_and_the_one_before_it(empty):
    conn, cfg = empty
    nurse(conn, at(-2, 18, 49), 44)
    doctor(conn, cfg, at(-1, 12, 40), 2, 120, 360, running=("25", "100"))
    assert tile(conn, cfg) == "Latest shift 25 of 100 mL by mouth \u00b7 note yesterday 12:40 PM"
    row = section(conn, cfg)[1]
    assert "since 7 AM" in row and "the shift before 40 of 120 mL" in row


def test_exact_daily_shares_beat_a_repeated_rounded_line(empty):
    conn, cfg = empty
    doctor(conn, cfg, at(-2, 13), 3, 210, 360, doc="p1")
    doctor(conn, cfg, at(-1, 13), 2, 150, 360, doc="p2")
    rough(conn, at(-2, 15), "r1")
    rough(conn, at(-1, 15), "r2")
    p = path_home(conn, "twin_a", cfg.timezone, NOW)
    assert [v for _, v in p.share_days] == [58.3, 41.7]
    assert (p.oral.percent, p.oral.volume_ml, p.oral.period) == (41.7, 150, "24h")
    assert all("about" not in m[2] for m in _share_marks(p))
    assert "24 h to 7 AM" in section(conn, cfg)[1]


def test_a_stated_24_h_share_beats_the_rounded_line_and_the_rounded_line_says_about(empty):
    conn, cfg = empty
    put(conn, "oral_totals", doc_id="s", at=at(-2, 10), percent=57, period="24h", quote="Nippled 57% of feeds")
    rough(conn, at(-2, 15), "r1")
    rough(conn, at(-1, 15), "r2")
    p = path_home(conn, "twin_a", cfg.timezone, NOW)
    assert [v for _, v in p.share_days] == [57, 50]
    marks = _share_marks(p)
    assert "about" not in marks[0][2] and "about 50% by mouth" in marks[1][2]
    assert "about 50% by mouth" in build_overview(conn, cfg, NOW).cards[0].feeding_row_text
