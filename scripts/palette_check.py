"""Contrast and colour-blind check for the web colour tokens (stdlib only, no network).

Reads the two token blocks in src/nicu/web/static/app.css and prints:
- WCAG contrast of every text/UI token on the surfaces it sits on, both themes;
- CIELAB distance (dE76) between the pairs that must stay apart, for normal vision and
  for protanopia and deuteranopia (Machado et al. 2009, severity 1.0, applied in linear RGB).

Run: python scripts/palette_check.py [--markdown]
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

CSS = Path(__file__).resolve().parents[1] / "src/nicu/web/static/app.css"

TEXT_ON_SURFACES = (
    "color-text",
    "color-muted",
    "color-primary",
    "color-alert",
    "color-critical",
    "twin-a-text",
    "twin-b-text",
    "subject-summary",
    "subject-followups",
    "subject-growth",
    "subject-brady",
    "subject-feeds",
    "subject-labs",
    "subject-notes",
)
UI_ON_SURFACES = ("color-border-strong", "color-outline", "twin-a", "twin-b")
# Pairs that must be told apart (they can sit next to each other or share a screen).
PAIRS = (
    ("subject-summary", "twin-a"),
    ("subject-summary", "subject-notes"),
    ("subject-summary", "subject-feeds"),
    ("subject-summary", "subject-labs"),
    ("subject-feeds", "subject-followups"),
    ("subject-feeds", "subject-growth"),
    ("subject-followups", "subject-brady"),
    ("subject-brady", "color-critical"),
    ("twin-a", "twin-b"),
    ("twin-b-text", "subject-labs"),
    ("color-primary", "twin-a-text"),
    ("subject-notes", "color-border-strong"),
    ("subject-growth", "subject-labs"),
    ("subject-growth", "subject-feeds"),
    ("subject-feeds", "subject-notes"),
)
# Filled pills (current twin, Overview): the focus ring is drawn in --focus-on-fill, inside the
# fill, so it must reach 3:1 against each fill it sits on.
FOCUS_FILLS = ("twin-a", "twin-b", "nav-home")
PROTAN = (
    (0.152286, 1.052583, -0.204868),
    (0.114503, 0.786281, 0.099216),
    (-0.003882, -0.048116, 1.051998),
)
DEUTAN = (
    (0.367322, 0.860646, -0.227968),
    (0.280085, 0.672501, 0.047413),
    (-0.011820, 0.042940, 0.968881),
)


def blocks() -> tuple[dict[str, str], dict[str, str]]:
    css = re.sub(r"/\*.*?\*/", "", CSS.read_text(), flags=re.DOTALL)
    root = re.search(r":root\s*\{(.*?)\n\}", css, re.DOTALL).group(1)
    dark = re.search(
        r"@media \(prefers-color-scheme: dark\)\s*\{\s*:root\s*\{(.*?)\}\s*\}",
        css,
        re.DOTALL,
    ).group(1)
    pick = lambda b: dict(re.findall(r"--([a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{6})", b))
    light = pick(root)
    return light, {**light, **pick(dark)}


def rgb(h: str) -> tuple[float, float, float]:
    h = h.lstrip("#")
    return tuple(int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))


def lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def lum(h: str) -> float:
    r, g, b = (lin(c) for c in rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a: str, b: str) -> float:
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def lab(h: str, m=None) -> tuple[float, float, float]:
    r, g, b = (lin(c) for c in rgb(h))
    if m:
        r, g, b = (
            max(0.0, min(1.0, sum(m[i][j] * (r, g, b)[j] for j in range(3))))
            for i in range(3)
        )
    x = 0.4124 * r + 0.3576 * g + 0.1805 * b
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = 0.0193 * r + 0.1192 * g + 0.9505 * b
    f = lambda t: t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116
    fx, fy, fz = f(x / 0.95047), f(y), f(z / 1.08883)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def de(a: str, b: str, m=None) -> float:
    return sum((p - q) ** 2 for p, q in zip(lab(a, m), lab(b, m), strict=True)) ** 0.5


MEANINGS = {
    "color-bg": ("Page background", "body", "bg"),
    "color-surface": (
        "Card surface",
        "cards, panels, tiles, sidebar, tab bar, chips, status strip",
        "surface",
    ),
    "color-raised": (
        "Raised surface",
        "card header bars, hover, twin header panel",
        "raised",
    ),
    "color-border": ("Hairline border", "dividers inside cards (decorative)", "hair"),
    "color-outline": (
        "Card outline",
        "outline of every card, tile and strip, so a card is visible on the page",
        "outline",
    ),
    "color-border-strong": (
        "UI boundary (3:1 or more)",
        "tag and chip outlines, hollow row markers",
        "ui",
    ),
    "color-text": ("Body text", "all body text, headings", "text"),
    "color-muted": ("Secondary text", "captions, previews, labels, axis text", "text"),
    "color-on-fill": (
        "Text on a filled accent",
        "current nav item, primary button",
        "none",
    ),
    "color-primary": (
        "Primary actions and links",
        "links (always underlined), buttons, focus ring",
        "text",
    ),
    "color-alert": (
        "Needs attention / follow-up",
        "banner edge, follow-up items and tile count, flagged lab tag",
        "text",
    ),
    "color-alert-bg": (
        "Tint behind attention items",
        "banner, follow-up items",
        "none",
    ),
    "color-critical": ("Critical or error only", "failed-update strip", "text"),
    "color-critical-bg": ("Tint behind critical", "reserved", "none"),
    "twin-a": (
        "Twin A identity (fill, edge)",
        "nav item, tile and card edge, header edge",
        "ui",
    ),
    "twin-a-text": (
        "Twin A identity as text",
        "tile and card title, nav label",
        "text",
    ),
    "twin-b": (
        "Twin B identity (fill, edge)",
        "nav item, tile and card edge, header edge",
        "ui",
    ),
    "twin-b-text": (
        "Twin B identity as text",
        "tile and card title, nav label",
        "text",
    ),
    "subject-summary": (
        "Subject: Summary (ink)",
        "summary card edge, chip, heading dot",
        "text",
    ),
    "subject-followups": (
        "Subject: Follow-ups (same hue as alert)",
        "follow-ups edge, chip, tile marker",
        "text",
    ),
    "subject-growth": ("Subject: Growth", "growth edge, charts, weight marker", "text"),
    "subject-brady": (
        "Subject: Bradycardia",
        "brady edge, event strip, marker",
        "text",
    ),
    "subject-feeds": ("Subject: Feeds", "feeds edge, intake strip, marker", "text"),
    "subject-labs": ("Subject: Labs", "labs edge, lab sparklines, marker", "text"),
    "subject-notes": ("Subject: Notes (taupe)", "notes edge, chip only", "text"),
    "nav-home": ("Overview item accent", "Overview nav item", "text"),
    "focus-on-fill": (
        "Focus ring on a filled nav item",
        "ring inside the current nav item",
        "focus",
    ),
}


def _cell(t: dict[str, str], tok: str, kind: str) -> str:
    v = t[tok]
    if kind == "none":
        return "see below"
    if kind == "focus":
        return " / ".join(f"{ratio(v, t[f]):.1f} on {f}" for f in FOCUS_FILLS)
    if kind == "hair":
        return f"{ratio(v, t['color-surface']):.1f} on surface (decorative)"
    if kind == "outline":
        return f"{ratio(v, t['color-bg']):.1f} on page"
    if kind in ("bg", "surface", "raised"):
        return f"{ratio(t['color-text'], v):.1f} (text on it)"
    return f"{ratio(v, t['color-surface']):.1f} surface / {ratio(v, t['color-raised']):.1f} raised"


def markdown() -> None:
    light, dark = blocks()
    print(
        "| Token | Dark | Light | Meaning | Where used | Contrast, dark | Contrast, light |"
    )
    print("|---|---|---|---|---|---|---|")
    for tok, (meaning, where, kind) in MEANINGS.items():
        print(
            f"| `--{tok}` | `{dark[tok]}` | `{light[tok]}` | {meaning} | {where} | "
            f"{_cell(dark, tok, kind)} | {_cell(light, tok, kind)} |"
        )


def main() -> None:
    if "--markdown" in sys.argv:
        markdown()
        return
    light, dark = blocks()
    for name, t in (("dark", dark), ("light", light)):
        print(f"== {name}: contrast on surface / raised / bg")
        for k in TEXT_ON_SURFACES + UI_ON_SURFACES:
            print(
                f"{k:22} {t[k]}  {ratio(t[k], t['color-surface']):5.2f} {ratio(t[k], t['color-raised']):5.2f} {ratio(t[k], t['color-bg']):5.2f}"
            )
        print(
            f"card outline on page bg: {ratio(t['color-outline'], t['color-bg']):.2f}; hairline border on surface {ratio(t['color-border'], t['color-surface']):.2f}"
        )
        print(
            "focus ring on filled pills: "
            + ", ".join(f"{f} {ratio(t['focus-on-fill'], t[f]):.1f}" for f in FOCUS_FILLS)
        )
        print(
            f"== {name}: dE76 normal / protan / deutan (want >= 15; labels carry the rest)"
        )
        for a, b in PAIRS:
            print(
                f"{a:20} vs {b:20} {de(t[a], t[b]):5.1f} {de(t[a], t[b], PROTAN):5.1f} {de(t[a], t[b], DEUTAN):5.1f}"
            )


if __name__ == "__main__":
    main()
    sys.exit(0)
