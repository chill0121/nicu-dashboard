"""Server-side SVG charts built as plain strings.

Every label is escaped with html.escape and every number comes from the data.
Non-finite values are dropped; empty input never raises.
"""

import math
from datetime import date, timedelta
from html import escape

from nicu.web.units import fmt_lb_oz

_PAD = 4
_TICK = 15  # viewBox units; at 360 px wide the chart is nearly 1:1, so 12 px or more


def _fmt(v: float) -> str:
    """Compact number: no trailing zeros, never 'nan' or 'inf'."""
    return f"{v:.2f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))


def fmt_num(v: float) -> str:
    """Display number with a thousands separator: 1543 -> "1,543", 3.5 -> "3.5"."""
    text = f"{v:,.2f}".rstrip("0").rstrip(".")
    return text


def _lboz(v: float, unit: str) -> str:
    """' (6 lb 15 oz)' after an absolute weight in grams (text alternatives only); else ''."""
    text = fmt_lb_oz(v) if unit == "g" else ""
    return f" ({text})" if text else ""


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
          tick: float, *, x_axis: bool = True) -> str:
    """Visible axis lines (y at x0, x at y1) with tick marks, drawn in the neutral axis token.

    `x_axis=False` leaves out the x axis and its ticks (a tiny trend line has no room for labels).
    """
    parts = [f'<line class="axis-line" x1="{x0:.1f}" y1="{y0:.1f}" x2="{x0:.1f}" y2="{y1:.1f}"/>']
    if x_axis:
        parts.append(f'<line class="axis-line" x1="{x0:.1f}" y1="{y1:.1f}" x2="{x1:.1f}" y2="{y1:.1f}"/>')
    parts += [
        f'<line class="axis-line" x1="{x0 - tick:.1f}" y1="{y:.1f}" x2="{x0:.1f}" y2="{y:.1f}"/>'
        for y in yticks
    ]
    if x_axis:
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
        _axes(ax_x, width - _PAD, _PAD, ax_y, [xs[0], xs[-1]], sorted({min(ys), max(ys)}), 3,
               x_axis=False)
        + f'<polyline points="{_points(xs, ys)}" fill="none" stroke="currentColor" '
        'stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{xs[-1]:.1f}" cy="{ys[-1]:.1f}" r="2" fill="currentColor"/>'
    )
    return _svg(width, height, label, body)


_STEPS = (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000)


def _ticks(lo: float, hi: float, steps: tuple = _STEPS) -> list[float]:
    """Round axis values that enclose lo to hi, at most five."""
    step = next((s for s in steps if math.ceil(hi / s) - math.floor(lo / s) <= 4), steps[-1])
    a, b = math.floor(lo / step), math.ceil(hi / step)
    return [k * step for k in range(a, max(b, a + 1) + 1)]


def line_chart(
    points: list[tuple[date, float]], *, unit: str, width: int = 320, height: int = 150,
    bands: list[tuple[date, float, float, float]] = (),
) -> str:
    """Values by date. `bands` (day, 10th, 50th, 90th percentile) draws a growth standard behind
    them, named at its right edge; the chart is then taller, with round axis values."""
    pts = sorted((d, float(v)) for d, v in points if math.isfinite(v))
    if not pts:
        body = (
            f'<text class="axis" x="{width / 2:.1f}" y="{height / 2:.1f}" text-anchor="middle" '
            'fill="currentColor" font-size="13">No data</text>'
        )
        return _svg(width, height, "No data", body)
    left, right, top, bottom = 70, 8, 10, 26
    if bands:
        right, height = 42, 220
    axis_y = height - bottom  # the x axis; data sits clear of both axes
    vals = [v for _, v in pts]
    first, last = pts[0], pts[-1]
    px0, px1, days = left + 10, width - right - 4, (last[0] - first[0]).days

    def X(d: date) -> float:
        return px0 + (d - first[0]).days / days * (px1 - px0) if days else (px0 + px1) / 2

    ticks = sorted({min(vals), max(vals)})
    if bands:
        ticks = _ticks(min(*vals, *(b[1] for b in bands)), max(*vals, *(b[3] for b in bands)))
    lo, hi = ticks[0], ticks[-1]

    def Y(v: float) -> float:
        if hi == lo:
            return (top + 4 + axis_y - 10) / 2
        return axis_y - 10 - (v - lo) / (hi - lo) * (axis_y - 10 - (top + 4))

    xs, ys = [X(d) for d, _ in pts], [Y(v) for v in vals]
    u = escape(unit)
    label = (
        f"Line chart: first {_fmt(first[1])} {unit}{_lboz(first[1], unit)} on {first[0].isoformat()}, "
        f"last {_fmt(last[1])} {unit}{_lboz(last[1], unit)} on {last[0].isoformat()}, "
        f"{len(pts)} point{'s' if len(pts) != 1 else ''}"
    )
    back = ""
    if bands:
        near = min(bands, key=lambda b: abs((b[0] - last[0]).days))
        label += (
            f". Growth standard on {near[0].isoformat()}: 10th to 90th percentile "
            f"{_fmt(round(near[1], 1))} to {_fmt(round(near[3], 1))} {unit}, middle {_fmt(round(near[2], 1))} {unit}"
        )
        if len(bands) > 1:
            bx = [X(b[0]) for b in bands]
            up = _points(bx, [Y(b[3]) for b in bands])
            down = _points(bx[::-1], [Y(b[1]) for b in bands][::-1])
            mid = _points(bx, [Y(b[2]) for b in bands])
            back = f'<polygon class="band" points="{up} {down}"/><polyline class="band-mid" points="{mid}"/>'
            end = bands[-1]
            back += "".join(
                f'<text class="axis" x="{bx[-1] + 7:.1f}" y="{Y(v) + 4:.1f}" font-size="13" '
                f'fill="currentColor">{name}</text>'
                for name, v in (("90th", end[3]), ("50th", end[2]), ("10th", end[1]))
            )
    dots = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="currentColor">'
        f"<title>{d.isoformat()}: {_fmt(v)} {u}{_lboz(v, unit)}</title></circle>"
        for x, y, (d, v) in zip(xs, ys, pts, strict=True)
    )
    line = (
        f'<polyline class="draw-line" pathLength="1" points="{_points(xs, ys)}" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linejoin="round"/>'
        if len(pts) > 1
        else ""
    )
    ylab = "".join(
        f'<text class="axis" x="{left - 9}" y="{Y(t) + 5:.1f}" text-anchor="end" font-size="{_TICK}" '
        f'fill="currentColor">{escape(fmt_num(t))} {u}</text>'
        for t in reversed(ticks)
    )
    axes = _axes(left, width - right, top, axis_y, sorted(set(xs)), sorted({Y(t) for t in ticks}), 5)
    xlab = (
        f'<text class="axis" x="{left}" y="{height - 6}" font-size="{_TICK}" fill="currentColor">'
        f"{first[0].isoformat()}</text>"
        f'<text class="axis" x="{width - 8}" y="{height - 6}" text-anchor="end" font-size="{_TICK}" '
        f'fill="currentColor">{last[0].isoformat()}</text>'
    )
    return _svg(width, height, label, back + axes + ylab + xlab + line + dots)


def glucose_chart(
    readings: list[tuple[date, float, float, str, str]], changes: list[tuple[date, str]],
    ref: tuple[float | None, float | None], *, start: date | None = None, end: date | None = None,
) -> str:
    """Blood sugar over time. Readings are (day, hour of the day, value, "low"/"high"/"", title);
    changes are (day, text) and become numbered lines, explained under the chart. Low readings are
    downward triangles and high ones upward, so the mark differs by shape and not only by colour.
    """
    pts = [r for r in readings if math.isfinite(r[2])]
    w, h, left, right, top, bottom = 350, 230, 40, 10, 30, 28
    if not pts or start is None or end is None:
        return _svg(w, h, "No data", f'<text class="axis" x="{w / 2}" y="{h / 2}" text-anchor="middle" '
                    'font-size="14" fill="currentColor">No data</text>')
    x0, x1, axis_y = left, w - right, h - bottom
    span = max((end - start).days + 1, 1)

    def X(d: date, hour: float = 0) -> float:
        return x0 + 8 + ((d - start).days + hour / 24) / span * (x1 - x0 - 16)

    vals = [r[2] for r in pts]
    ticks = _ticks(min(*vals, *(v for v in ref if v is not None), vals[0]),
                   max(*vals, *(v for v in ref if v is not None), vals[0]), (10, 20, 50, 100, 200))
    lo, hi = ticks[0], ticks[-1]

    def Y(v: float) -> float:
        return axis_y - 6 - (v - lo) / (hi - lo) * (axis_y - 6 - (top + 6))

    parts = []
    if None not in ref:
        parts.append(f'<rect class="band" x="{x0}" y="{Y(ref[1]):.1f}" width="{x1 - x0}" '
                     f'height="{Y(ref[0]) - Y(ref[1]):.1f}"/>')
    step = max(1, math.ceil(span / 4))
    days = [start + timedelta(days=i) for i in range(0, span, step)]
    parts.append(_axes(x0, x1, top, axis_y, [X(d, 12) for d in days], [Y(t) for t in ticks], 5))
    parts += [f'<text class="axis" x="{x0 - 9}" y="{Y(t) + 5:.1f}" text-anchor="end" font-size="14" '
              f'fill="currentColor">{fmt_num(t)}</text>' for t in ticks]
    parts += [f'<text class="axis" x="{X(d, 12):.1f}" y="{h - 7}" text-anchor="middle" font-size="14" '
              f'fill="currentColor">{d:%b} {d.day}</text>' for d in days]
    for n, (d, text) in enumerate(changes, 1):
        x = X(d, 12)
        parts.append(
            f'<g class="feed-change"><title>{escape(text)}</title>'
            f'<line x1="{x:.1f}" y1="{top - 8}" x2="{x:.1f}" y2="{axis_y}"/>'
            f'<circle cx="{x:.1f}" cy="{top - 18}" r="10"/>'
            f'<text x="{x:.1f}" y="{top - 13}" text-anchor="middle" font-size="14" font-weight="700">{n}</text></g>')
    xy = [(X(d, hour), Y(v)) for d, hour, v, _, _ in pts]
    if len(xy) > 1:
        parts.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in xy)}" fill="none" '
                     'stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" opacity="0.55"/>')
    for (x, y), (_, _, _, kind, title) in zip(xy, pts, strict=True):
        tip = f"<title>{escape(title)}</title>"
        if kind:
            s = 1 if kind == "low" else -1
            tri = f"{x - 6:.1f},{y - 4.5 * s:.1f} {x + 6:.1f},{y - 4.5 * s:.1f} {x:.1f},{y + 6 * s:.1f}"
            parts.append(f'<polygon class="glucose-mark is-{kind}" points="{tri}">{tip}</polygon>')
        else:
            parts.append(f'<circle class="glucose-mark" cx="{x:.1f}" cy="{y:.1f}" r="4" fill="currentColor">{tip}</circle>')
    label = (f"Blood sugar in mg/dL, {len(pts)} reading{'s' if len(pts) != 1 else ''}, lowest {fmt_num(min(vals))}, "
             f"highest {fmt_num(max(vals))}, latest {pts[-1][4]}. The table lists every reading.")
    return _svg(w, h, label, "".join(parts))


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
    width, height = n * step, 90
    cy, y_time, y_rule, y_day = 34, 66, 72, 87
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
            + (
                f'<text class="axis" x="{cx:.1f}" y="{y_time}" text-anchor="middle" font-size="13" '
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
    # One date label per run of dots from the same day, centred under the run with a thin rule.
    i = 0
    while i < len(days):
        j = i
        while j + 1 < len(days) and days[j + 1] == days[i]:
            j += 1
        x_a, x_b = step * i + 8, step * (j + 1) - 8
        parts.append(
            f'<line class="axis-line idfs-day-rule" x1="{x_a:.1f}" y1="{y_rule}" x2="{x_b:.1f}" y2="{y_rule}"/>'
            f'<text class="axis idfs-day" x="{(x_a + x_b) / 2:.1f}" y="{y_day}" text-anchor="middle" '
            f'font-size="13" fill="currentColor">{escape(days[i])}</text>'
        )
        i = j + 1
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


def day_marks(days: list[tuple[str, int | None, str, str]], top: float | None = None) -> str:
    """Labelled day strip: (day label, count, kind, title) per day.

    kind "count": filled bar with the number above it. "none": hollow box with "0"
    (none reported). "some": dashed bar with "1+" (events without a count). "blank": a dash and
    no bar (not in the notes). Any other kind: dashed outline with "?" (unclear). "count-plus"
    is a minimum ("2+"). A kind ending in "-help" adds the word "help" under the day. The marks
    differ by shape and text, not only by tint. `top` fixes the scale so two strips compare;
    a larger count is drawn at full height.
    """
    bar_w, gap, base, text_h = 20, 10, 42, 14
    height = 80 if any(kind.endswith("-help") for _, _, kind, _ in days) else 66
    width = max(len(days), 1) * (bar_w + gap) + gap
    if top is None:
        top = max((v for _, v, kind, _ in days if kind.startswith("count") and v is not None), default=0)
    parts: list[str] = []
    notes: list[str] = []
    for i, (lab, v, kind, title) in enumerate(days):
        x = gap + i * (bar_w + gap)
        cx = x + bar_w / 2
        helped = kind.endswith("-help")
        kind = kind.removesuffix("-help")
        tip = f"<title>{escape(title)}</title>"
        if kind in ("count", "count-plus") and v is not None:
            h = 2 if top <= 0 else max(2.0, min(v / top, 1) * (base - text_h - 6))
            y = base - h
            mark = f'<rect x="{x}" y="{y:.1f}" width="{bar_w}" height="{h:.1f}" fill="currentColor"/>'
            top_txt = f"{v}+" if kind == "count-plus" else str(v)
        elif kind == "blank":
            y, mark, top_txt = base, "", "\u2013"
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
            top_txt = "1+" if kind == "some" else "?"
        parts.append(
            f"<g>{tip}{mark}"
            f'<text class="axis" x="{cx:.1f}" y="{y - 3:.1f}" text-anchor="middle" font-size="13" '
            f'fill="currentColor">{escape(top_txt)}</text>'
            f'<text class="axis" x="{cx:.1f}" y="61" text-anchor="middle" font-size="13" '
            f'fill="currentColor">{escape(lab)}</text>'
            + (f'<text class="axis" x="{cx:.1f}" y="75" text-anchor="middle" font-size="13" '
               'fill="currentColor">help</text>' if helped else "")
            + "</g>"
        )
        notes.append(title)
    label = "Daily events: " + "; ".join(notes) if notes else "No data"
    return _svg(width, height, label, "".join(parts))


SHARE_GOAL = 80  # percent by mouth: the NICU's milestone, held for a few days, for removing the feeding tube


def _share_svg(days, *, left: int, right: int, slot: int, bar_w: int, top: int, base: int, bottom: int,
               under: str, track: bool, on_top: bool, goal_label: str) -> str:
    """Bars on a fixed 0 to 100% scale, then the goal line over them, then the numbers over both."""
    def y_of(v: float) -> float:
        return base - min(max(v, 0), 100) / 100 * (base - top)

    end = left + slot * max(len(days), 1)
    bars, texts, goal = [], [], y_of(SHARE_GOAL)
    for i, (lab, v, title) in enumerate(days):
        cx, y, text = left + slot * i + slot / 2, float(base), "\u2013"
        if v is not None:
            y = y_of(v)
            box = f'x="{cx - bar_w / 2:.1f}" width="{bar_w}" fill="currentColor"'
            back = f'<rect class="track" {box} y="{top}" height="{base - top}" opacity="0.16"/>' if track else ""
            bars.append(f"<g><title>{escape(title)}</title>{back}"
                        f'<rect class="bar" {box} y="{y:.1f}" height="{base - y:.1f}"/></g>')
            text = _fmt(round(v) if 1 <= v <= 99 else v) + ("" if track else "%")
        bold = ' font-weight="700"' if track and i == len(days) - 1 else ""
        for cls, ty, words in (("axis share-num", (top if on_top else y) - 5, text), ("axis", base + bottom, lab)):
            texts.append(f'<text class="{cls}" x="{cx:.1f}" y="{ty:.1f}" text-anchor="middle" font-size="13"{bold} '
                         f'fill="currentColor">{escape(words)}</text>')
    at = f'x1="{left}" y1="{goal:.1f}" x2="{end}" y2="{goal:.1f}"'
    line = f'<line class="goal-edge" {at}/><line class="goal" {at}/>{goal_label.format(y=goal + 4, end=end)}'
    label = ("Share by mouth: " + "; ".join(t for _, _, t in days) + f"; milestone line at {SHARE_GOAL}%"
             if days else "No data")
    return _svg(end + right, base + bottom + 5, label, under + "".join(bars) + line + "".join(texts))


def share_bars(days: list[tuple[str, float | None, str]]) -> str:
    """The same days as share_strip, small enough for a tile: each bar on a track that is 100%."""
    return _share_svg(
        days, left=0, right=36, slot=32, bar_w=20, top=18, base=66, bottom=15, under="", track=True, on_top=True,
        goal_label='<text class="axis" x="{end}" y="{y:.1f}" dx="3" font-size="13" fill="currentColor">'
                   f"{SHARE_GOAL}%</text>")


def share_strip(days: list[tuple[str, float | None, str]]) -> str:
    """The share by mouth per day, always on a 0 to 100% axis: (day label, percent or None, title).

    None is a dash, never a zero. The bars keep their width whatever the number of days.
    """
    left, slot, top, base = 40, 42, 20, 120
    width = left + slot * max(len(days), 1) + 4

    def tick(pct: int, y: float) -> str:
        return (f'<text class="axis" x="{left - 5}" y="{y + 4:.1f}" text-anchor="end" font-size="13" '
                f'fill="currentColor">{pct}%</text>')
    under = "".join(
        f'<line class="axis-line grid" x1="{left}" y1="{y}" x2="{width}" y2="{y}" opacity="0.35"/>' + tick(pct, y)
        for pct, y in ((100, top), (50, (top + base) // 2), (0, base)))
    goal = tick(SHARE_GOAL, base - SHARE_GOAL / 100 * (base - top))
    return _share_svg(days, left=left, right=4, slot=slot, bar_w=26, top=top, base=base, bottom=17, under=under,
                      track=False, on_top=False, goal_label=goal)


# --- Design round 6: both twins on one pair of axes -------------------------------------------

_PAIR_W, _PAIR_H = 350, 250
_NICE_STEPS = (10, 20, 50, 100, 200, 500, 1000, 2000, 5000)


def _nice_axis(lo: float, hi: float) -> tuple[float, float, float]:
    """(axis low, axis high, step): round numbers around the data, at most five ticks."""
    span = hi - lo
    step = next((s for s in _NICE_STEPS if span / s <= 4), _NICE_STEPS[-1])
    a_lo = math.floor(lo / step) * step
    a_hi = math.ceil(hi / step) * step
    if a_hi == a_lo:
        a_hi = a_lo + step
    return a_lo, a_hi, step


_END_CHARS, _END_LINES, _END_LH = 11, 3, 16  # end-label line width (characters), max lines, line height


def _wrap(text: str, n: int = _END_CHARS) -> list[str]:
    """Word-wrap to lines of at most n characters; a word longer than n is broken."""
    lines: list[str] = []
    cur = ""
    for word in text.split():
        while len(word) > n:
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(word[:n])
            word = word[n:]
        if not cur:
            cur = word
        elif len(cur) + 1 + len(word) <= n:
            cur += " " + word
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines or [""]


def _end_lines(label: str, others: list[str]) -> list[str]:
    """The full label wrapped over up to three lines. Only when it does not fit, the words every
    label shares at the start are dropped first, so what is left is what tells the twins apart;
    a last resort is an ellipsis on the third line. The full label is always in the title,
    the aria-label and the table."""
    lines = _wrap(label)
    if len(lines) <= 2:
        return lines
    words = [label.split()] + [o.split() for o in others]
    k = 0
    while all(len(w) > k + 1 for w in words) and len({w[k] for w in words}) == 1:
        k += 1
    if k:
        lines = _wrap(" ".join(label.split()[k:]))
    if len(lines) > _END_LINES:
        lines = lines[:_END_LINES]
        lines[-1] = lines[-1][: _END_CHARS - 1] + "\u2026"
    return lines


_PAIR_DASH = {1: "", 2: "8 5", 3: "2 5", 0: "11 4 2 4"}  # per twin position: line pattern as a non-colour cue


def _marker(slot: int, x: float, y: float, tip: str) -> str:
    """A distinct shape per twin position, so the lines differ without colour: circle, square,
    triangle, diamond."""
    shape = (slot - 1) % 4
    t = f"<title>{tip}</title>"
    if shape == 0:
        return f'<circle class="pair-mark" cx="{x:.1f}" cy="{y:.1f}" r="4.5" fill="currentColor">{t}</circle>'
    if shape == 1:
        return (
            f'<rect class="pair-mark" x="{x - 4:.1f}" y="{y - 4:.1f}" width="8" height="8" '
            f'fill="currentColor">{t}</rect>'
        )
    if shape == 2:
        pts = f"{x:.1f},{y - 5.5:.1f} {x + 5.2:.1f},{y + 4:.1f} {x - 5.2:.1f},{y + 4:.1f}"
        return f'<polygon class="pair-mark" points="{pts}" fill="currentColor">{t}</polygon>'
    pts = f"{x:.1f},{y - 6:.1f} {x + 5:.1f},{y:.1f} {x:.1f},{y + 6:.1f} {x - 5:.1f},{y:.1f}"
    return f'<polygon class="pair-mark" points="{pts}" fill="currentColor">{t}</polygon>'


def paired_rows(series) -> list[tuple[int, list[float | None]]]:
    """The chart as a table: one row per day of life, one value (or None) per twin."""
    days = sorted({d for s in series for d, _ in s.points})
    lookup = [dict(s.points) for s in series]
    return [(d, [m.get(d) for m in lookup]) for d in days]


def paired_line_chart(series, *, unit: str = "g") -> str:
    """Weight for every twin on shared axes (x: days since birth, y: one shared scale).

    `series` items have .label, .slot (1-based; picks colour class and marker shape), .points
    [(day of life, value)] and .dates. Direct labels sit at the line ends (no legend); the colour
    comes from the twin-N class through CSS, the shape from the slot. No fill, no bands, no target.
    """
    live = [s for s in series if any(math.isfinite(v) for _, v in s.points)]
    w, h = _PAIR_W, _PAIR_H
    if not live:
        body = (
            f'<text class="axis" x="{w / 2:.1f}" y="{h / 2:.1f}" text-anchor="middle" '
            'font-size="14" fill="currentColor">No data</text>'
        )
        return _svg(w, h, "No data", body)
    left, right, top, bottom = 52, 104, 12, 46
    x0, x1, axis_y = left, w - right, h - bottom
    all_v = [v for s in live for _, v in s.points if math.isfinite(v)]
    a_lo, a_hi, step = _nice_axis(min(all_v), max(all_v))
    max_day = max(d for s in live for d, _ in s.points)
    max_day = max(max_day, 1)
    px0, px1 = x0 + 10, x1 - 6

    def X(day: float) -> float:
        return px0 + day / max_day * (px1 - px0)

    def Y(v: float) -> float:
        return axis_y - 8 - (v - a_lo) / (a_hi - a_lo) * (axis_y - 8 - (top + 8))

    yticks, v = [], a_lo
    while v <= a_hi + 1e-9:
        yticks.append(v)
        v += step
    day_step = next((d for d in (7, 14, 28, 56) if max_day / d <= 5), 56)
    xticks = list(range(0, max_day + 1, day_step))
    if max_day - xticks[-1] >= 3 and X(max_day) - X(xticks[-1]) >= 30:
        xticks.append(max_day)
    parts = [
        _axes(x0, x1, top, axis_y, [X(d) for d in xticks], [Y(t) for t in yticks], 5),
    ]
    for t in yticks:
        parts.append(
            f'<text class="axis" x="{x0 - 9}" y="{Y(t) + 5:.1f}" text-anchor="end" font-size="14" '
            f'fill="currentColor">{escape(fmt_num(t))}</text>'
        )
    for d in xticks:
        parts.append(
            f'<text class="axis" x="{X(d):.1f}" y="{axis_y + 21}" text-anchor="middle" font-size="14" '
            f'fill="currentColor">{d}</text>'
        )
    parts.append(
        f'<text class="axis" x="{(x0 + x1) / 2:.1f}" y="{h - 5}" text-anchor="middle" font-size="14" '
        'fill="currentColor">Days since birth</text>'
    )
    u = escape(unit)
    ends: list[list] = []  # [y, label, value text, x, slot]
    said: list[str] = []
    for s in live:
        pts = sorted((d, float(v)) for d, v in s.points if math.isfinite(v))
        xs = [X(d) for d, _ in pts]
        ys = [Y(v) for _, v in pts]
        slot = max(int(s.slot), 1)
        shown = [
            i for i, (d, _) in enumerate(pts) if i in (0, len(pts) - 1) or d % 7 == 0
        ]
        marks = "".join(
            _marker(
                slot, xs[i], ys[i],
                f"{escape(s.label)}, day {pts[i][0]}: {escape(fmt_num(pts[i][1]))} {u}{_lboz(pts[i][1], unit)}",
            )
            for i in shown
        )
        dash = _PAIR_DASH[slot % 4]
        line = (
            f'<g class="pair-reveal"><polyline class="pair-line" points="{_points(xs, ys)}" fill="none" '
            'stroke="currentColor" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"'
            + (f' stroke-dasharray="{dash}"' if dash else "")
            + "/></g>"
            if len(pts) > 1
            else ""
        )
        parts.append(f'<g class="twin-{slot} pair-series">{line}{marks}</g>')
        ends.append([ys[-1], s.label, f"{fmt_num(pts[-1][1])} {unit}", xs[-1], slot, _lboz(pts[-1][1], unit)])
        said.append(
            f"{s.label}: first {fmt_num(pts[0][1])} {unit}{_lboz(pts[0][1], unit)} on day {pts[0][0]}, "
            f"latest {fmt_num(pts[-1][1])} {unit}{_lboz(pts[-1][1], unit)} on day {pts[-1][0]}"
        )
    # Direct labels at the line ends (full label, wrapped), pushed apart by their own height so
    # two close ends never overlap.
    ends.sort(key=lambda e: e[0])
    blocks = [_end_lines(e[1], [o[1] for o in ends if o is not e]) for e in ends]
    for i in range(1, len(ends)):
        need = _END_LH * (len(blocks[i - 1]) + 1) + 4
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + need)
    over = ends[-1][0] - 2 + _END_LH * len(blocks[-1]) - (axis_y - 4)
    if over > 0:
        for e in ends:
            e[0] -= over
    for (y, full, val, x, slot, lb), lines in zip(ends, blocks, strict=True):
        lx = min(x + 12, w - 98)
        if len(lines) == 1:
            name = (
                f'<text class="pair-label" x="{lx:.1f}" y="{y - 2:.1f}" font-size="14" font-weight="700">'
                f"{escape(lines[0])}</text>"
            )
        else:
            spans = "".join(
                f'<tspan x="{lx:.1f}" dy="{0 if i == 0 else _END_LH}">{escape(t)}</tspan>'
                for i, t in enumerate(lines)
            )
            name = (
                f'<text class="pair-label" x="{lx:.1f}" y="{y - 2:.1f}" font-size="14" font-weight="700">'
                f"{spans}</text>"
            )
        vy = y - 2 + _END_LH * len(lines)
        parts.append(
            f'<g class="twin-{slot} pair-end"><title>{escape(full)}, latest {escape(val)}{escape(lb)}</title>{name}'
            f'<text class="pair-value" x="{lx:.1f}" y="{vy:.1f}" font-size="14">{escape(val)}</text>'
            "</g>"
        )
    label = f"Line chart, weight in {unit} by day since birth, both on one scale. " + ". ".join(said)
    return _svg(w, h, label, "".join(parts))
