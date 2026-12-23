# ruff: noqa: F811
"""Growth standard band and blood sugar section on a twin page (invented data only)."""

import html as htmllib
import re
from dataclasses import replace
from datetime import date, timedelta

from nicu.web import charts
from tests.web.test_path_home import ago, put
from tests.web.test_task7b import empty, get, text_of  # noqa: F401


def part(conn, cfg, id):
    m = re.search(rf'<section id="{id}".*?</section>', htmllib.unescape(get(conn, cfg, "/patient/twin_a").text), re.DOTALL)
    return m and m.group(0)


def with_sex(cfg, sex):
    return replace(cfg, patients=tuple(replace(p, sex=sex) for p in cfg.patients))


def weights(conn):
    for d in range(8, -1, -1):
        conn.execute("INSERT INTO measurements (patient_key, kind, value, unit, at, source)"
                     " VALUES ('twin_a','weight_g',?,'g',?,'api')", (1900 - 30 * d, ago(days=d, hours=1)))
    conn.commit()


def test_growth_shows_the_standard_when_the_sex_is_set(empty):
    conn, cfg = empty
    weights(conn)
    sec = part(conn, with_sex(cfg, "male"), "growth")
    t = text_of(sec)
    assert 'class="band"' in sec and "INTERGROWTH-21st" in t and "for preterm boys" in t
    assert "g/kg/day" in t
    assert "Scale starts" not in t


def test_growth_without_a_sex_has_no_band_and_no_claim(empty):
    conn, cfg = empty
    weights(conn)
    sec = part(conn, cfg, "growth")
    assert 'class="band"' not in sec and "INTERGROWTH" not in sec


def test_line_chart_places_points_by_date_not_by_count():
    pts = [(date(2031, 1, 1), 1.0), (date(2031, 1, 2), 2.0), (date(2031, 1, 11), 3.0)]
    x = [float(v) for v in re.findall(r'<circle cx="([\d.]+)"', charts.line_chart(pts, unit="g"))]
    assert abs((x[1] - x[0]) * 10 - (x[2] - x[0])) < 1


def test_band_is_named_on_the_chart_and_in_the_label():
    d = date(2031, 1, 1)
    band = [(d + timedelta(days=i), 1800.0 + i, 2200.0 + i, 2700.0 + i) for i in range(5)]
    svg = charts.line_chart([(d, 1900.0), (d + timedelta(days=4), 1990.0)], unit="g", bands=band)
    assert all(f">{n}<" in svg for n in ("90th", "50th", "10th"))
    assert "10th to 90th percentile" in re.search(r'aria-label="([^"]*)"', svg)[1]
    y = [float(v) for v in re.findall(r'cy="([\d.]+)"', svg)]
    assert y[0] > y[1]


def lab(conn, value, flag="", **kw):
    put_at = ago(**kw)
    conn.execute("INSERT INTO labs (patient_key, resource_id, code, name, value, unit, flag, at, ref_low, ref_high)"
                 " VALUES ('twin_a',?,'g','Glucose, POC',?,'mg/dL',?,?,70,99)", (put_at, value, flag, put_at))
    conn.commit()


def test_blood_sugar_shows_latest_range_readings_and_feed_changes(empty):
    conn, cfg = empty
    lab(conn, 53, "L", days=5)
    lab(conn, 81, days=3)
    lab(conn, 64, "L", hours=4)
    put(conn, "feeding_orders", at=ago(days=6), cal_per_oz=24, duration_min=60, route="tube")
    put(conn, "feeding_orders", at=ago(days=4), cal_per_oz=24, duration_min=90, route="tube", doc_id="d2")
    sec = part(conn, cfg, "glucose")
    t = text_of(sec)
    assert "64 mg/dL" in t and "flagged low" in t.lower()
    assert "2 of 3 readings in the last 14 days were flagged low" in t
    assert "Tube feeds lengthened from 60 to 90 minutes" in t
    assert "Shaded: normal range, 70 to 99 mg/dL" in t and "newborns" not in t and "care team" not in t
    assert 'class="glucose-mark is-low"' in sec and 'class="band"' in sec
    assert sec.count("<tr>") == 4  # the header and every reading
    html = get(conn, cfg, "/patient/twin_a").text
    assert 'href="#glucose"' in html
    assert html.index('id="feeds"') < html.index('id="glucose"') < html.index('id="tests"')


def test_no_readings_no_section(empty):
    conn, cfg = empty
    put(conn, "care_status", at=ago(hours=5), kind="crib", value="isolette")
    assert part(conn, cfg, "glucose") is None
    assert 'href="#glucose"' not in get(conn, cfg, "/patient/twin_a").text


def test_only_old_readings_say_so_without_a_chart(empty):
    conn, cfg = empty
    lab(conn, 80, days=20)
    t = text_of(part(conn, cfg, "glucose"))
    assert "No readings in the last 14 days" in t and "80 mg/dL" in t


def test_glucose_chart_never_leaks_bad_numbers():
    assert "nan" not in charts.glucose_chart([], [], (None, None))


def test_shading_is_explained_before_the_charts(empty):
    conn, cfg = empty
    weights(conn)
    sec = part(conn, with_sex(cfg, "female"), "growth")
    assert sec.index("for preterm girls") < sec.index("<svg")


def dietitian(conn, days, weight, length=52, head=33):
    id, at = f"dt{days}", ago(days=days)
    conn.execute("INSERT INTO visits VALUES ('twin_a',?,?,'dietitian')", (id, at))
    conn.execute(
        "INSERT INTO notes (patient_key, doc_id, written_at, type_label, text) VALUES ('twin_a',?,?,'N',?)",
        (id, at, (f"Growth Chart: Fenton 2013 Weight/Age %tile: {weight} %ile Length/Age %tile: {length} %ile "
                 f"HC/Age %tile: {head} %ile")))
    conn.commit()


def table(sec):
    m = re.search(r'<table class="pair-table percentiles">.*?</table>', sec, re.DOTALL)
    return m and [[text_of(c).strip() for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", r, re.DOTALL)]
                  for r in re.findall(r"<tr>(.*?)</tr>", m.group(0), re.DOTALL)]


def test_both_standards_side_by_side_with_the_nicus_first(empty):
    conn, cfg = empty
    weights(conn)
    dietitian(conn, 8, 88)
    dietitian(conn, 1, 91)
    sec = part(conn, with_sex(cfg, "male"), "growth")
    rows = table(sec)
    assert rows[0][1].startswith("Fenton 2013") and "used by the NICU" in rows[0][1]
    assert "INTERGROWTH-21st" in rows[0][2]
    assert rows[1][:2] == ["Weight", "91st"] and re.fullmatch(r"(above |below )?\d+(st|nd|rd|th)", rows[1][2])
    assert rows[2][:2] == ["Length", "52nd"] and rows[2][2] == "-"  # no length measured
    t = text_of(sec)
    assert "Weight on Fenton by week, oldest first: 88th, 91st" in t
    assert "your" not in t.lower().split() and "more right" not in t
    assert sec.index("percentiles") < sec.index("<svg")


def test_without_a_sex_only_the_nicus_percentiles_show(empty):
    conn, cfg = empty
    weights(conn)
    dietitian(conn, 1, 91)
    sec = part(conn, cfg, "growth")
    assert table(sec)[1] == ["Weight", "91st"] and "INTERGROWTH" not in sec


def test_without_a_dietitian_note_only_the_calculated_one_shows(empty):
    conn, cfg = empty
    weights(conn)
    rows = table(part(conn, with_sex(cfg, "male"), "growth"))
    assert len(rows[1]) == 2 and "INTERGROWTH-21st" in rows[0][1]


def test_extreme_percentiles_never_read_100th():
    from nicu.web.views import _ordinal
    assert [_ordinal(v) for v in (99.7, 0.2, 11.4, 62, 93)] == ["above 99th", "below 1st", "11th", "62nd", "93rd"]
