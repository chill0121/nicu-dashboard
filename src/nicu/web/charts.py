"""Server-side SVG charts built as plain strings.

Every label is escaped with html.escape and every number comes from the data.
Non-finite values are dropped; empty input never raises.
"""

import math
from datetime import date
from html import escape

_PAD = 4
_TICK = 15  # viewBox units; at 360 px wide the chart is nearly 1:1, so 12 px or more


def _fmt(v: float) -> str:
    """Compact number: no trailing zeros, never 'nan' or 'inf'."""
    return f"{v:.2f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))


def fmt_num(v: float) -> str:
    """Display number with a thousands separator: 1543 -> "1,543", 3.5 -> "3.5"."""
    text = f"{v:,.2f}".rstrip("0").rstrip(".")
    return text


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


def _axes(x0: float, x1: float, y0: float, y1: float, xticks: list[float], yticks: list[float],
          tick: float) -> str:
    """Visible axis lines (y at x0, x at y1) with tick marks, drawn in the neutral axis token."""
    parts = [
        f'<line class="axis-line" x1="{x0:.1f}" y1="{y0:.1f}" x2="{x0:.1f}" y2="{y1:.1f}"/>',
        f'<line class="axis-line" x1="{x0:.1f}" y1="{y1:.1f}" x2="{x1:.1f}" y2="{y1:.1f}"/>',
    ]
    parts += [
        f'<line class="axis-line" x1="{x0 - tick:.1f}" y1="{y:.1f}" x2="{x0:.1f}" y2="{y:.1f}"/>'
        for y in yticks
    ]
    parts += [
        f'<line class="axis-line" x1="{x:.1f}" y1="{y1:.1f}" x2="{x:.1f}" y2="{y1 + tick:.1f}"/>'
        for x in xticks
    ]
    return "".join(parts)


def sparkline(values: list[float], *, width: int = 120, height: int = 28) -> str:
    vals = _finite(values)
    if not vals:
        return ""
    ax_x, ax_y = 5, height - 5  # axis lines; ticks reach 3 units past them
    xs = _xs(len(vals), ax_x + 6, width - _PAD)
    ys = _scale(vals, _PAD, ax_y - 6)
    label = (
        f"Trend: first {_fmt(vals[0])}, last {_fmt(vals[-1])}, "
        f"{len(vals)} value{'s' if len(vals) != 1 else ''}"
    )
    body = (
        _axes(ax_x, width - _PAD, _PAD, ax_y, [xs[0], xs[-1]], sorted({min(ys), max(ys)}), 3)
        + f'<polyline points="{_points(xs, ys)}" fill="none" stroke="currentColor" '
        'stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{xs[-1]:.1f}" cy="{ys[-1]:.1f}" r="2" fill="currentColor"/>'
    )
    return _svg(width, height, label, body)


def line_chart(
    points: list[tuple[date, float]], *, unit: str, width: int = 320, height: int = 150
) -> str:
    pts = sorted((d, float(v)) for d, v in points if math.isfinite(v))
    if not pts:
        body = (
            f'<text class="axis" x="{width / 2:.1f}" y="{height / 2:.1f}" text-anchor="middle" '
            'fill="currentColor" font-size="13">No data</text>'
        )
        return _svg(width, height, "No data", body)
    left, right, top, bottom = 70, 8, 10, 26
    axis_y = height - bottom  # the x axis; data sits clear of both axes
    vals = [v for _, v in pts]
    xs = _xs(len(pts), left + 10, width - right - 4)
    ys = _scale(vals, top + 4, axis_y - 10)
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
    y_hi, y_lo = min(ys), max(ys)
    ylab = (
        f'<text class="axis" x="{left - 9}" y="{y_hi + 5:.1f}" text-anchor="end" font-size="{_TICK}" '
        f'fill="currentColor">{escape(fmt_num(max(vals)))} {u}</text>'
    )
    if y_lo != y_hi:
        ylab += (
            f'<text class="axis" x="{left - 9}" y="{y_lo + 5:.1f}" text-anchor="end" font-size="{_TICK}" '
            f'fill="currentColor">{escape(fmt_num(min(vals)))} {u}</text>'
        )
    axes = _axes(left, width - right, top, axis_y, xs, sorted({y_hi, y_lo}), 5)
    xlab = (
        f'<text class="axis" x="{left}" y="{height - 6}" font-size="{_TICK}" fill="currentColor">'
        f"{first[0].isoformat()}</text>"
        f'<text class="axis" x="{width - right}" y="{height - 6}" text-anchor="end" font-size="{_TICK}" '
        f'fill="currentColor">{last[0].isoformat()}</text>'
    )
    return _svg(width, height, label, axes + ylab + xlab + line + dots)


def idfs_strip(
    values: list[int | None], days: list[str], *, name: str, times: list[str] | None = None
) -> str:
    """One row of numbered dots for one IDFS part, oldest first; the last dot is the latest.

    The latest dot is larger and filled and carries the word "Latest"; earlier ones are hollow.
    A part the note did not state is a dashed dot with "?". Every dot has a title and the
    whole figure a label that lists each value with its date.
    """
    step, r_old, r_new = 48, 10, 12
    n = max(len(values), 1)
    times = times or [""] * len(values)
    width, height = n * step, 84
    cy = 34
    parts: list[str] = []
    said: list[str] = []
    for i, (v, day, clock) in enumerate(zip(values, days, times, strict=True)):
        cx = step * i + step / 2
        latest = i == len(values) - 1
        stated = v is not None
        word = f"{name} {v}" if stated else f"{name} not stated"
        when = f"{day} {clock}".strip()
        tip = f"<title>{escape(word)}, {escape(when)}{', latest' if latest else ''}</title>"
        said.append(f"{v if stated else 'not stated'} on {when}")
        r = r_new if latest else r_old
        if latest and stated:
            dot = f'<circle class="idfs-dot is-latest" cx="{cx:.1f}" cy="{cy}" r="{r}" fill="currentColor"/>'
            txt_cls = "idfs-num on-fill"
        elif stated:
            dot = (f'<circle class="idfs-dot" cx="{cx:.1f}" cy="{cy}" r="{r}" fill="none" '
                   'stroke="currentColor" stroke-width="2"/>')
            txt_cls = "idfs-num"
        else:
            dot = (f'<circle class="idfs-dot" cx="{cx:.1f}" cy="{cy}" r="{r}" fill="none" '
                   'stroke="currentColor" stroke-width="1.5" stroke-dasharray="3 2"/>')
            txt_cls = "idfs-num"
        parts.append(
            f"<g>{tip}{dot}"
            f'<text class="{txt_cls}" x="{cx:.1f}" y="{cy + 5}" text-anchor="middle" font-size="14" '
            f'font-weight="700">{escape(str(v) if stated else "?")}</text>'
            f'<text class="axis" x="{cx:.1f}" y="{height - 19}" text-anchor="middle" font-size="13" '
            f'fill="currentColor">{escape(day)}</text>'
            + (
                f'<text class="axis" x="{cx:.1f}" y="{height - 4}" text-anchor="middle" font-size="13" '
                f'fill="currentColor">{escape(clock)}</text>'
                if clock else ""
            )
            + (
                f'<text class="idfs-latest-word" x="{cx:.1f}" y="12" text-anchor="middle" '
                f'font-size="13" font-weight="700" fill="currentColor">Latest</text>'
                if latest else ""
            )
            + "</g>"
        )
    label = f"{name}, oldest to latest: " + "; ".join(said)
    return _svg(width, height, label, "".join(parts))


def bar_strip(days: list[tuple[str, int | None, str]]) -> str:
    """One bar per day: (label, count or None for a gap, text for the tooltip)."""
    bar_w, gap, height, base = 12, 3, 40, 34
    width = max(len(days), 1) * (bar_w + gap) + gap
    recorded = [(lab, v) for lab, v, _ in days if v is not None]
    if not recorded:
        body = (
            f'<text class="axis" x="{width / 2:.1f}" y="{height / 2:.1f}" text-anchor="middle" '
            'fill="currentColor" font-size="13">No data</text>'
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


def day_marks(days: list[tuple[str, int | None, str, str]]) -> str:
    """Labelled day strip: (day label, count, kind, title) per day.

    kind "count": filled bar with the number above it. "none": hollow box with "0"
    (none reported). Any other kind: dashed outline with "?" (not stated). The marks differ
    by shape and text, not only by tint.
    """
    bar_w, gap, base, text_h = 20, 10, 42, 14
    height = 66
    width = max(len(days), 1) * (bar_w + gap) + gap
    recorded = [(lab, v) for lab, v, kind, _ in days if kind == "count" and v is not None]
    top = max((v for _, v in recorded), default=0)
    parts: list[str] = []
    notes: list[str] = []
    for i, (lab, v, kind, title) in enumerate(days):
        x = gap + i * (bar_w + gap)
        cx = x + bar_w / 2
        tip = f"<title>{escape(title)}</title>"
        if kind == "count" and v is not None:
            h = 2 if top <= 0 else max(2.0, v / top * (base - text_h - 6))
            y = base - h
            mark = f'<rect x="{x}" y="{y:.1f}" width="{bar_w}" height="{h:.1f}" fill="currentColor"/>'
            top_txt = str(v)
        elif kind == "none":
            y = base - 10
            mark = (
                f'<rect x="{x}" y="{y}" width="{bar_w}" height="10" fill="none" '
                'stroke="currentColor" stroke-width="1.5"/>'
            )
            top_txt = "0"
        else:
            y = base - 10
            mark = (
                f'<rect x="{x}" y="{y}" width="{bar_w}" height="10" fill="none" '
                'stroke="currentColor" stroke-width="1.5" stroke-dasharray="3 2"/>'
            )
            top_txt = "?"
        parts.append(
            f"<g>{tip}{mark}"
            f'<text class="axis" x="{cx:.1f}" y="{y - 3:.1f}" text-anchor="middle" font-size="13" '
            f'fill="currentColor">{escape(top_txt)}</text>'
            f'<text class="axis" x="{cx:.1f}" y="{height - 5}" text-anchor="middle" font-size="13" '
            f'fill="currentColor">{escape(lab)}</text></g>'
        )
        notes.append(title)
    label = "Daily events: " + "; ".join(notes) if notes else "No data"
    return _svg(width, height, label, "".join(parts))
