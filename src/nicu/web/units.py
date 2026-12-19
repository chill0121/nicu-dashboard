"""Pounds and ounces for absolute body weights (grams stay the primary unit)."""

import math

GRAMS_PER_LB = 453.59237
GRAMS_PER_OZ = 28.349523125


def lb_oz(grams: float | None) -> tuple[int, int] | None:
    """(pounds, ounces) to the nearest whole ounce, 16 oz carried; None when not a usable weight."""
    if grams is None or not math.isfinite(grams) or grams < 0:
        return None
    total = math.floor(grams / GRAMS_PER_OZ + 0.5)  # round half up
    return divmod(total, 16)


def fmt_lb_oz(grams: float | None) -> str:
    """'6 lb 15 oz'; below one pound just '14 oz'; '' when there is no weight."""
    parts = lb_oz(grams)
    if parts is None:
        return ""
    lb, oz = parts
    return f"{lb} lb {oz} oz" if lb else f"{oz} oz"


def fmt_lb_oz_words(grams: float | None) -> str:
    """Same weight spelled out for screen readers: '6 pounds 15 ounces'."""
    parts = lb_oz(grams)
    if parts is None:
        return ""
    lb, oz = parts
    ounces = f"{oz} {'ounce' if oz == 1 else 'ounces'}"
    return f"{lb} {'pound' if lb == 1 else 'pounds'} {ounces}" if lb else ounces
