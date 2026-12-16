"""Observations to measurements (vitals) and labs."""

import sqlite3

from nicu.normalize.common import dicts, first_seen_map, to_utc_iso
from nicu.store.raw import latest_resources

LOINC = "http://loinc.org"
WEIGHT_MIN_G, WEIGHT_MAX_G = 300, 8000

# Same fixed LOINC map as tools.probe._KEY_VITALS, mapped to measurement kinds.
KINDS = {
    "29463-7": "weight_g",
    "3141-9": "weight_g",
    "9843-4": "head_cm",
    "8302-2": "length_cm",
    "8306-3": "length_cm",
    "8310-5": "temp_c",
    "8867-4": "heart_rate",
    "9279-1": "resp_rate",
    "2708-6": "spo2",
    "59408-5": "spo2",
    "8480-6": "bp_sys",
    "8462-4": "bp_dia",
}
BP_PANEL = "85354-9"
_BP_COMPONENTS = ("8480-6", "8462-4")
_CANON_UNIT = {
    "weight_g": "g",
    "head_cm": "cm",
    "length_cm": "cm",
    "temp_c": "Cel",
    "heart_rate": "/min",
    "resp_rate": "/min",
    "spo2": "%",
    "bp_sys": "mmHg",
    "bp_dia": "mmHg",
}


def _loinc(concept) -> list[str]:
    codings = dicts(concept.get("coding")) if isinstance(concept, dict) else []
    return [c["code"] for c in codings if c.get("system") == LOINC and isinstance(c.get("code"), str)]


def _number(q) -> float | None:
    v = q.get("value") if isinstance(q, dict) else None
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def _convert(kind: str, value: float, unit) -> float | None:
    """Value in the canonical unit, or None when the unit is not understood."""
    u = unit.lower() if isinstance(unit, str) else ""
    if kind == "weight_g":
        factor = {"kg": 1000, "g": 1}.get(u)
        return round(value * factor, 3) if factor else None
    if kind in ("head_cm", "length_cm"):
        factor = {"cm": 1, "[in_i]": 2.54, "in": 2.54}.get(u)
        return round(value * factor, 3) if factor else None
    if kind == "temp_c":
        if u in ("cel", "c", "degc"):
            return value
        if u in ("[degf]", "f", "degf"):
            return round((value - 32) * 5 / 9, 3)
        return None
    return value


def _timestamp(o: dict) -> str | None:
    period = o.get("effectivePeriod")
    for raw in (
        o.get("effectiveDateTime"),
        o.get("effectiveInstant"),
        period.get("start") if isinstance(period, dict) else None,
        o.get("issued"),
    ):
        at = to_utc_iso(raw)
        if at:
            return at
    return None


def _is_lab(o: dict) -> bool:
    return any(
        c.get("code") == "laboratory"
        for cat in dicts(o.get("category"))
        for c in dicts(cat.get("coding"))
    )


def _vital_points(o: dict) -> list[tuple[str, dict]]:
    """(LOINC code, quantity holder) pairs for one vitals Observation."""
    codes = _loinc(o.get("code"))
    if BP_PANEL in codes:
        points = []
        for comp in dicts(o.get("component")):
            for code in _loinc(comp.get("code")):
                if code in _BP_COMPONENTS:
                    points.append((code, comp))
                    break
        return points
    for code in codes:
        if code in KINDS:
            return [(code, o)]
    return []


def _lab(o: dict, at: str, first_seen: str | None) -> dict:
    codings = dicts((o.get("code") or {}).get("coding"))
    loinc = _loinc(o.get("code"))
    code = loinc[0] if loinc else next((c["code"] for c in codings if c.get("code")), None)
    name = (o.get("code") or {}).get("text") or next(
        (c["display"] for c in codings if c.get("display")), None
    )
    q = o.get("valueQuantity")
    text = o.get("valueString")
    if text is None and isinstance(o.get("valueCodeableConcept"), dict):
        text = o["valueCodeableConcept"].get("text")
    interp = next(
        (
            c["code"]
            for i in dicts(o.get("interpretation"))
            for c in dicts(i.get("coding"))
            if isinstance(c.get("code"), str)
        ),
        None,
    )
    rng = next(iter(dicts(o.get("referenceRange"))), {})
    return {
        "resource_id": o["id"],
        "code": code,
        "name": name,
        "value": _number(q),
        "value_text": text if isinstance(text, str) else None,
        "unit": (q.get("unit") or q.get("code")) if isinstance(q, dict) else None,
        "flag": interp.upper() if interp else None,
        "at": at,
        "ref_low": _number(rng.get("low")),
        "ref_high": _number(rng.get("high")),
        "first_seen": first_seen,
    }


def collect(conn: sqlite3.Connection, key: str) -> tuple[list[dict], list[dict], int, int]:
    """(measurements, labs, dropped implausible weights, skipped unconvertible units)."""
    seen = first_seen_map(conn, key, "Observation")
    measurements, labs, dropped, skipped = [], [], 0, 0
    for o in latest_resources(conn, key, "Observation"):
        at = _timestamp(o)
        if at is None:
            continue
        points = _vital_points(o)
        if not points:
            if _is_lab(o):
                labs.append(_lab(o, at, seen.get(o["id"])))
            continue
        for code, holder in points:
            kind = KINDS[code]
            q = holder.get("valueQuantity")
            raw = _number(q)
            if raw is None:
                continue
            value = _convert(kind, raw, (q.get("code") or q.get("unit")))
            if value is None:
                skipped += 1
                continue
            if kind == "weight_g" and not WEIGHT_MIN_G <= value <= WEIGHT_MAX_G:
                dropped += 1
                continue
            measurements.append(
                {
                    "kind": kind,
                    "value": value,
                    "unit": _CANON_UNIT[kind],
                    "at": at,
                    "source": "api",
                    "source_id": o["id"],
                    "quote": None,
                }
            )
    measurements.sort(key=lambda m: (m["at"], m["kind"], m["source_id"]))
    labs.sort(key=lambda lab: (lab["at"], lab["code"] or "", lab["resource_id"]))
    return measurements, labs, dropped, skipped


def vitals_and_labs(conn: sqlite3.Connection, key: str) -> tuple[list[dict], list[dict]]:
    measurements, labs, _, _ = collect(conn, key)
    return measurements, labs
