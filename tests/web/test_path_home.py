# ruff: noqa: F811
"""The "Path home" section on a twin page (invented data only)."""

import re
from datetime import timedelta

from tests.web.test_task7b import NOW, empty, get, rule, text_of  # noqa: F401


def put(conn, table, **row):
    row = {"patient_key": "twin_a", "doc_id": "d1", "quote": "q", **row}
    conn.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                 tuple(row.values()))
    conn.commit()


def section(conn, cfg):
    html = get(conn, cfg, "/patient/twin_a").text
    m = re.search(r'<section id="pathhome".*?</section>', html, re.DOTALL)
    return html, m and m.group(0)


def rows(sec):
    return {text_of(a).strip(): text_of(b).strip()
            for a, b in re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", sec, re.DOTALL)}


def ago(**kw):
    return (NOW - timedelta(**kw)).isoformat()


def test_shows_each_step_with_the_note_it_came_from(empty):
    conn, cfg = empty
    conn.execute("INSERT INTO visits VALUES ('twin_a','d1',?,'nurse')", (ago(days=3),))
    put(conn, "oral_totals", at=ago(days=1), volume_ml=90, percent=31, period="24h")
    put(conn, "oral_totals", at=ago(hours=5), volume_ml=118, percent=37, period="24h")
    put(conn, "care_status", at=ago(hours=5), kind="crib", value="open_crib")
    put(conn, "care_status", at=ago(hours=5), kind="caffeine", value="stopped")
    put(conn, "brady_events", at=ago(days=3), count=1, count_stated=1, kind="current")
    due = (NOW + timedelta(days=5)).strftime("%m/%d")
    put(conn, "note_events", at=ago(hours=5), category="test_planned", needs_followup=1,
        quote=f"Eye exam {due}", due_text=due, topic="eye_exam")
    html, sec = section(conn, cfg)
    r = rows(sec)
    assert list(r) == ["By mouth", "Bed", "Caffeine", "Last brady", "Coming up"]
    assert "37%" in r["By mouth"] and "118 mL" in r["By mouth"] and "note today" in r["By mouth"]
    assert "31%" in sec and "37%" in sec  # the chart by day
    assert "open crib" in r["Bed"] and "note today" in r["Bed"]
    assert "stopped" in r["Caffeine"]
    assert "3 days ago" in r["Last brady"] and "from notes" in r["Last brady"] and "incomplete" not in r["Last brady"]
    assert "Eye exam" in r["Coming up"]
    assert "care team" not in text_of(sec)
    at = [html.index(f'id="{i}"') for i in ("followups", "keyfacts", "pathhome", "growth")]
    assert at == sorted(at) and 'href="#pathhome"' in html


def test_missing_facts_say_not_stated_never_zero(empty):
    conn, cfg = empty
    put(conn, "care_status", at=ago(hours=5), kind="crib", value="isolette")
    conn.execute("INSERT INTO visits VALUES ('twin_a','d1',?,'nurse')", (ago(hours=5),))
    conn.commit()
    r = rows(section(conn, cfg)[1])
    assert r["By mouth"] == r["Caffeine"] == r["Last brady"] == "not stated"
    assert r["Coming up"] == "no dates in the notes" and "isolette" in r["Bed"]


def test_shift_total_is_labelled_as_a_shift(empty):
    conn, cfg = empty
    put(conn, "oral_totals", at=ago(hours=5), volume_ml=None, percent=60, period="shift")
    conn.execute("INSERT INTO visits VALUES ('twin_a','d1',?,'nurse')", (ago(hours=5),))
    conn.commit()
    r = rows(section(conn, cfg)[1])["By mouth"]
    assert "60%" in r and "one shift" in r


def test_no_section_before_anything_was_read(empty):
    conn, cfg = empty
    assert section(conn, cfg)[1] is None


def test_rows_are_two_columns_on_a_phone():
    assert "grid-template-columns" in rule(".steps > div")


def test_occasional_events_since_the_last_brady_are_never_hidden(empty):
    conn, cfg = empty
    conn.execute("INSERT INTO visits VALUES ('twin_a','d1',?,'nurse')", (ago(days=3),))
    conn.execute("INSERT INTO visits VALUES ('twin_a','d2',?,'physician_neonatology')", (ago(hours=2),))
    put(conn, "brady_events", at=ago(days=3), count=1, count_stated=1, kind="current")
    put(conn, "brady_events", doc_id="d2", at=ago(hours=2), count=None, count_stated=0, kind="standing")
    html, sec = section(conn, cfg)
    last = rows(sec)["Last brady"]
    assert "3 days ago" in last and "later notes mention occasional events" in last
    assert "No count in today" not in html and "Occasional events mentioned" in text_of(html)


def test_only_occasional_events_known(empty):
    conn, cfg = empty
    conn.execute("INSERT INTO visits VALUES ('twin_a','d1',?,'physician_neonatology')", (ago(hours=2),))
    put(conn, "brady_events", at=ago(hours=2), count=None, count_stated=0, kind="standing")
    last = rows(section(conn, cfg)[1])["Last brady"]
    assert "no date given" in last and "occasional events" in last
