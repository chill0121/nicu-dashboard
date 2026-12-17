"""Server-side SVG charts built as plain strings.

Every label is escaped with html.escape and every number comes from the data.
Non-finite values are dropped; empty input never raises.
"""

import math
from datetime import date
from html import escape

_PAD = 4


def _fmt(v: float) -> str:
    """Compact number: no trailing zeros, never 'nan' or 'inf'."""
    return f"{v:.2f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))


def _finite(values: list[float]) -> list[float]:
    return [float(v) for v in values if math.isfinite(v)]


def _svg(width: int, height: int, label: str, body: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" aria-label="{escape(label)}">'
        f"{body}</svg>"
    )


def _scale(vals: list[float], lo_px: float, hi_px: float) -> list[float]:
    """Map values to pixels (larger value = smaller y). Constant series sit mid-range."""
    lo, hi = min(vals), max(vals)
    if hi == lo:
        return [(lo_px + hi_px) / 2 for _ in vals]
    return [hi_px - (v - lo) / (hi - lo) * (hi_px - lo_px) for v in vals]


def _xs(n: int, lo_px: float, hi_px: float) -> list[float]:
    if n == 1:
        return [(lo_px + hi_px) / 2]
    return [lo_px + i * (hi_px - lo_px) / (n - 1) for i in range(n)]


def _points(xs: list[float], ys: list[float]) -> str:
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys, strict=True))


def sparkline(values: list[float], *, width: int = 120, height: int = 28) -> str:
    vals = _finite(values)
    if not vals:
        return ""
    xs = _xs(len(vals), _PAD, width - _PAD)
    ys = _scale(vals, _PAD, height - _PAD)
    label = (
        f"Trend: first {_fmt(vals[0])}, last {_fmt(vals[-1])}, "
        f"{len(vals)} value{'s' if len(vals) != 1 else ''}"
    )
    body = (
        f'<polyline points="{_points(xs, ys)}" fill="none" stroke="currentColor" '
        'stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{xs[-1]:.1f}" cy="{ys[-1]:.1f}" r="2" fill="currentColor"/>'
    )
    return _svg(width, height, label, body)


def line_chart(
    points: list[tuple[date, float]], *, unit: str, width: int = 320, height: int = 140
) -> str:
    pts = sorted((d, float(v)) for d, v in points if math.isfinite(v))
    if not pts:
        body = (
            f'<text x="{width / 2:.1f}" y="{height / 2:.1f}" text-anchor="middle" '
            'fill="currentColor" font-size="12">No data</text>'
        )
        return _svg(width, height, "No data", body)
    left, right, top, bottom = 40, 8, 8, 22
    vals = [v for _, v in pts]
    xs = _xs(len(pts), left, width - right)
    ys = _scale(vals, top, height - bottom)
    u = escape(unit)
    first, last = pts[0], pts[-1]
    label = (
        f"Line chart: first {_fmt(first[1])} {unit} on {first[0].isoformat()}, "
        f"last {_fmt(last[1])} {unit} on {last[0].isoformat()}, "
        f"{len(pts)} point{'s' if len(pts) != 1 else ''}"
    )
    dots = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="currentColor">'
        f"<title>{d.isoformat()}: {_fmt(v)} {u}</title></circle>"
        for x, y, (d, v) in zip(xs, ys, pts, strict=True)
    )
    line = (
        f'<polyline points="{_points(xs, ys)}" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linejoin="round"/>'
        if len(pts) > 1
        else ""
    )
    ylab = (
        f'<text x="{left - 4}" y="{top + 4}" text-anchor="end" font-size="10" '
        f'fill="currentColor">{escape(_fmt(max(vals)))}</text>'
        f'<text x="{left - 4}" y="{height - bottom}" text-anchor="end" font-size="10" '
        f'fill="currentColor">{escape(_fmt(min(vals)))}</text>'
    )
    xlab = (
        f'<text x="{left}" y="{height - 6}" font-size="10" fill="currentColor">'
        f"{first[0].isoformat()}</text>"
        f'<text x="{width - right}" y="{height - 6}" text-anchor="end" font-size="10" '
        f'fill="currentColor">{last[0].isoformat()}</text>'
    )
    return _svg(width, height, label, ylab + xlab + line + dots)


def bar_strip(days: list[tuple[str, int | None, str]]) -> str:
    """One bar per day: (label, count or None for a gap, text for the tooltip)."""
    bar_w, gap, height, base = 12, 3, 40, 34
    width = max(len(days), 1) * (bar_w + gap) + gap
    recorded = [(lab, v) for lab, v, _ in days if v is not None]
    if not recorded:
        body = (
            f'<text x="{width / 2:.1f}" y="{height / 2:.1f}" text-anchor="middle" '
            'fill="currentColor" font-size="11">No data</text>'
        )
        return _svg(width, height, "No data", body)
    top = max(v for _, v in recorded)
    parts: list[str] = []
    for i, (lab, v, text) in enumerate(days):
        x = gap + i * (bar_w + gap)
        tip = f"<title>{escape(lab)}: {escape(text)}</title>"
        if v is None:
            parts.append(
                f'<rect x="{x}" y="{base - 2}" width="{bar_w}" height="2" '
                f'fill="currentColor" opacity="0.3">{tip}</rect>'
            )
        else:
            h = 2 if top <= 0 else max(2.0, v / top * (base - 4))
            parts.append(
                f'<rect x="{x}" y="{base - h:.1f}" width="{bar_w}" height="{h:.1f}" '
                f'fill="currentColor">{tip}</rect>'
            )
    first, last = recorded[0], recorded[-1]
    label = (
        f"Daily counts: first {_item(first)}, last {_item(last)}, "
        f"{len(days)} day{'s' if len(days) != 1 else ''}"
    )
    return _svg(width, height, label, "".join(parts))


def _item(item: tuple[str, int | None]) -> str:
    lab, v = item
    return f"{v} on {lab}"
