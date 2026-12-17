import re
from datetime import date

import pytest

from nicu.web.charts import bar_strip, line_chart, sparkline


def label(svg: str) -> str:
    m = re.search(r'aria-label="([^"]*)"', svg)
    assert m, svg
    return m.group(1)


def assert_clean(svg: str) -> None:
    low = svg.lower()
    assert "nan" not in re.findall(r"[a-z]+", low)
    assert "inf" not in re.findall(r"[a-z]+", low)
    assert "<script" not in low


def test_sparkline_empty_is_blank():
    assert sparkline([]) == ""


def test_sparkline_one_point():
    svg = sparkline([3.5])
    assert svg.startswith("<svg") and 'role="img"' in svg
    assert "3.5" in label(svg) and "1" in label(svg)
    assert_clean(svg)


def test_sparkline_two_points_label():
    svg = sparkline([1.0, 2.5, 4.0])
    lab = label(svg)
    assert "1" in lab and "4" in lab and "3 values" in lab
    assert "<polyline" in svg
    assert_clean(svg)


def test_sparkline_constant_series():
    svg = sparkline([2.0, 2.0, 2.0])
    assert_clean(svg)
    assert "<polyline" in svg


def test_line_chart_empty():
    svg = line_chart([], unit="g")
    assert svg.startswith("<svg") and 'role="img"' in svg
    assert "no data" in label(svg).lower()
    assert_clean(svg)


def test_line_chart_one_point():
    svg = line_chart([(date(2026, 12, 1), 1500.0)], unit="g")
    assert "1500" in label(svg) and "1 " in label(svg)
    assert_clean(svg)


def test_line_chart_two_points_label():
    pts = [(date(2026, 12, 1), 1500.0), (date(2026, 12, 3), 1560.0)]
    svg = line_chart(pts, unit="g")
    lab = label(svg)
    assert "1500 g" in lab and "1560 g" in lab and "2 points" in lab
    assert "2026-12-01" in lab and "2026-12-03" in lab
    assert_clean(svg)


def test_line_chart_constant_series_same_day():
    pts = [(date(2026, 12, 1), 5.0), (date(2026, 12, 1), 5.0)]
    assert_clean(line_chart(pts, unit="g"))


def test_line_chart_escapes_unit():
    svg = line_chart([(date(2026, 12, 1), 1.0)], unit='<b>"x"</b>')
    assert "<b>" not in svg
    assert_clean(svg)


def test_line_chart_sorts_by_date():
    pts = [(date(2026, 12, 3), 3.0), (date(2026, 12, 1), 1.0)]
    lab = label(line_chart(pts, unit="g"))
    assert lab.index("2026-12-01") < lab.index("2026-12-03")


def test_bar_strip_empty():
    svg = bar_strip([])
    assert 'role="img"' in svg and "no data" in label(svg).lower()
    assert_clean(svg)


def test_bar_strip_gap_day():
    days = [
        ("Dec 1", 2, "2 events"),
        ("Dec 2", None, "not recorded"),
        ("Dec 3", 0, "none"),
    ]
    svg = bar_strip(days)
    lab = label(svg)
    assert "3 days" in lab and "2" in lab and "0" in lab
    assert "not recorded" in svg
    assert_clean(svg)


def test_bar_strip_all_gaps():
    svg = bar_strip([("a", None, "n/a"), ("b", None, "n/a")])
    assert "no data" in label(svg).lower()
    assert_clean(svg)


def test_bar_strip_all_zero():
    assert_clean(bar_strip([("a", 0, "0"), ("b", 0, "0")]))


def test_bar_strip_escapes_labels():
    svg = bar_strip([("<script>alert(1)</script>", 1, '"><img src=x>')])
    assert "<script" not in svg and "<img" not in svg
    assert_clean(svg)


@pytest.mark.parametrize(
    "vals", [[float("nan")], [1.0, float("nan"), 2.0], [float("inf"), 1.0]]
)
def test_non_finite_values_never_leak(vals):
    assert_clean(sparkline(vals))
    assert_clean(
        line_chart([(date(2026, 12, i + 1), v) for i, v in enumerate(vals)], unit="g")
    )
