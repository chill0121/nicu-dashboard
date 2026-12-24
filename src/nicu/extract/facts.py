"""Fact tables from stored note facts.

rebuild_fact_tables clears and refills one patient's FACT_DERIVED tables and its
source='note' measurements from note_facts. It never touches RAW_DERIVED tables or
source='api' measurements (normalize.rebuild_normalized owns those), and it calls no API.

Which facts: for each `notes` row with status 'ok', only the ok note_facts rows for the
note's current doc_version (any prompt version or model; the newest created_at wins).
Facts from an older version are never used: an amended note shows nothing from the
notes AI until its new version is extracted, so a corrected value is never shadowed.

Stored facts were guarded at write time, but Binary text is volatile (spec 10.2): the
text can change while doc_version stays the same. So every chosen row is read back
through parse_facts and guarded again against the current notes.text; items whose quote
or values are no longer in the text are skipped and counted as stale_quote_skipped.

Tables: feeds holds observed feeds only; a feeding order goes to feeding_orders (shown
as "ordered"), the 24 h intake table to intakes (read by code when the AI skipped it), IDFS scores to idfs_scores, and every
note gets one brady_status row (events / none_reported / not_mentioned).

Every row takes `at` from notes.written_at. measurements.at is NOT NULL, so a note
without a time gives no measurements (counted as skipped_no_time); other tables keep
at=NULL. Brady counts are stored per note as extracted; per-day aggregation is derive's job.

Privacy: nothing here prints or logs; the returned dict holds counts only.
"""

import html
import sqlite3

from nicu.extract.notetext import bed_from_history, note_role
from nicu.extract.quotes import apply_guard, day_total_intake
from nicu.extract.schema import InvalidFacts, NoteFacts, parse_facts
from nicu.store.db import FACT_DERIVED

UNITS = {"weight_g": "g", "length_cm": "cm", "head_cm": "cm"}


def _chosen_facts(conn: sqlite3.Connection, patient_key: str) -> list[tuple]:
    """(doc_id, written_at, note text, facts_json) per note, oldest note first."""
    cur = conn.execute(
        "SELECT doc_id, written_at, text, facts_json FROM ("
        "  SELECT n.doc_id, n.written_at, n.text, f.facts_json, ROW_NUMBER() OVER ("
        "    PARTITION BY n.doc_id ORDER BY f.created_at DESC, f.rowid DESC"
        "  ) AS rank"
        "  FROM notes n JOIN note_facts f"
        "  ON f.patient_key=n.patient_key AND f.doc_id=n.doc_id AND f.doc_version=n.doc_version"
        "  WHERE n.patient_key=? AND n.status='ok' AND f.status='ok' AND f.facts_json IS NOT NULL"
        ") WHERE rank=1"
        " ORDER BY written_at IS NULL, written_at, doc_id",
        (patient_key,),
    )
    return [tuple(r) for r in cur.fetchall()]


def _plain(rows: dict[str, list[tuple]]) -> dict[str, list[tuple]]:
    """Texts with entities decoded: the prompt escapes <, > and &, and the model copies them."""
    return {t: [tuple(html.unescape(v) if isinstance(v, str) else v for v in row) for row in items]
            for t, items in rows.items()}


def _rows(doc_id: str, at: str | None, facts: NoteFacts) -> dict[str, list[tuple]]:
    rows: dict[str, list[tuple]] = {t: [] for t in (*FACT_DERIVED, "measurements")}
    rows["visits"].append((doc_id, at, facts.author_role))
    for f in facts.feeds:
        rows["feeds"].append(
            (doc_id, at, f.volume_ml, f.duration_min, f.route, f.milk, f.quote)
        )
    for b in facts.brady_events:
        rows["brady_events"].append((doc_id, at, b.count, b.time_text, b.stimulation,
                                     b.period_text, b.quote, b.event_date_text,
                                     int(b.count_stated), b.kind))  # fmt: skip
    rows["brady_status"].append((doc_id, at, facts.brady_status, facts.brady_none_quote))
    for i in facts.idfs:
        rows["idfs_scores"].append((doc_id, at, i.readiness, i.quality, i.quote))
    if facts.feeding_order is not None:
        o = facts.feeding_order
        rows["feeding_orders"].append((doc_id, at, o.cal_per_oz, o.milk, o.fortifier, o.route,
                                       o.volume_ml_per_feed, o.duration_min, o.ml_per_kg_day,
                                       o.interval_hours, o.quote))  # fmt: skip
    for n in facts.intakes:
        rows["intakes"].append((doc_id, at, n.total_ml_24h, n.ml_per_kg_24h, n.quote))
    for e in facts.events:
        rows["note_events"].append((doc_id, at, e.category, int(e.needs_followup), e.quote,
                                    e.due_text, e.topic))
    if facts.respiratory_support is not None:
        r = facts.respiratory_support
        rows["resp_support"].append((doc_id, at, r.mode, r.quote))
    if facts.oral_total is not None:
        t = facts.oral_total
        rows["oral_totals"].append((doc_id, at, t.volume_ml, t.percent, t.period, t.quote))
    if facts.crib is not None:
        rows["care_status"].append((doc_id, at, "crib", facts.crib.type, None, facts.crib.quote))
    if facts.caffeine is not None:
        c = facts.caffeine
        rows["care_status"].append((doc_id, at, "caffeine", c.status, c.date_text, c.quote))
    for m in facts.measurements:
        rows["measurements"].append((m.kind, m.value, UNITS[m.kind], at, doc_id, m.quote))
    return _plain(rows)


_INSERT = {
    "visits": "INSERT INTO visits (patient_key, doc_id, at, role) VALUES (?,?,?,?)",
    "feeds": "INSERT INTO feeds (patient_key, doc_id, at, volume_ml, duration_min, route, milk,"
    " quote) VALUES (?,?,?,?,?,?,?,?)",
    "brady_events": "INSERT INTO brady_events (patient_key, doc_id, at, count, time_text,"
    " stimulation, period_text, quote, event_date_text, count_stated, kind)"
    " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
    "brady_status": "INSERT INTO brady_status (patient_key, doc_id, at, status, quote)"
    " VALUES (?,?,?,?,?)",
    "idfs_scores": "INSERT INTO idfs_scores (patient_key, doc_id, at, readiness, quality, quote)"
    " VALUES (?,?,?,?,?,?)",
    "feeding_orders": "INSERT INTO feeding_orders (patient_key, doc_id, at, cal_per_oz, milk,"
    " fortifier, route, volume_ml, duration_min, ml_per_kg_day, interval_hours, quote)"
    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
    "intakes": "INSERT INTO intakes (patient_key, doc_id, at, total_ml, ml_per_kg, quote)"
    " VALUES (?,?,?,?,?,?)",
    "note_events": "INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup,"
    " quote, due_text, topic) VALUES (?,?,?,?,?,?,?,?)",
    "oral_totals": "INSERT INTO oral_totals (patient_key, doc_id, at, volume_ml, percent, period,"
    " quote) VALUES (?,?,?,?,?,?,?)",
    "care_status": "INSERT INTO care_status (patient_key, doc_id, at, kind, value, date_text,"
    " quote) VALUES (?,?,?,?,?,?,?)",
    "resp_support": "INSERT INTO resp_support (patient_key, doc_id, at, mode, quote)"
    " VALUES (?,?,?,?,?)",
    "measurements": "INSERT INTO measurements (patient_key, kind, value, unit, at, source,"
    " source_id, quote) VALUES (?,?,?,?,?,'note',?,?)",
}


def rebuild_fact_tables(conn: sqlite3.Connection, patient_key: str) -> dict[str, int]:
    """Clear and refill FACT_DERIVED and source='note' measurements in one transaction.

    Returns row counts per table plus invalid_facts (stored facts that no longer parse),
    skipped_no_time (measurements dropped because the note has no time) and
    stale_quote_skipped (items the guard rejects against the current note text).
    """
    all_rows: dict[str, list[tuple]] = {t: [] for t in (*FACT_DERIVED, "measurements")}
    invalid = skipped = stale = 0
    for doc_id, at, text, body in _chosen_facts(conn, patient_key):
        try:
            facts = parse_facts(body)
        except InvalidFacts:
            invalid += 1
            continue
        facts, drops = apply_guard(facts, text if isinstance(text, str) else "")
        stale += sum(drops.values())
        text = text if isinstance(text, str) else ""
        rows = _rows(doc_id, at, facts)
        rows["visits"] = [(doc_id, at, note_role(facts.author_role, text))]
        if facts.crib is not None and (bed := bed_from_history(facts.crib.type, facts.crib.quote, text)):
            rows["care_status"] = [(d, t, k, bed[0], None, bed[1]) if k == "crib" else (d, t, k, *rest)
                                   for d, t, k, *rest in rows["care_status"]]
        if not rows["intakes"] and (day := day_total_intake(text)):
            rows["intakes"].append((doc_id, at, *day))
        if at is None:
            skipped += len(rows["measurements"])
            rows["measurements"] = []
        for table, items in rows.items():
            all_rows[table].extend(items)
    with conn:
        for table in FACT_DERIVED:
            conn.execute(f"DELETE FROM {table} WHERE patient_key=?", (patient_key,))
        conn.execute("DELETE FROM measurements WHERE patient_key=? AND source='note'", (patient_key,))
        for table, items in all_rows.items():
            conn.executemany(_INSERT[table], [(patient_key, *row) for row in items])
    counts = {table: len(items) for table, items in all_rows.items()}
    counts["invalid_facts"] = invalid
    counts["skipped_no_time"] = skipped
    counts["stale_quote_skipped"] = stale
    return counts
