from nicu.summary.timeline import TimelineItem, build_timeline

from .helpers import NOW, TZ, add_weight, make_db


def test_no_data_is_empty(tmp_path):
    assert build_timeline(make_db(tmp_path), "a", TZ, NOW) == []


def test_one_weight_item_per_day_unique_refs_ordered(tmp_path):
    conn = make_db(tmp_path)
    add_weight(conn, "a", "2026-12-08T18:00:00Z", 1500)
    add_weight(conn, "a", "2026-12-08T20:00:00Z", 1510)  # same local day
    add_weight(conn, "a", "2026-12-09T18:00:00Z", 1530)
    add_weight(conn, "b", "2026-12-09T18:00:00Z", 999)
    items = build_timeline(conn, "a", TZ, NOW)
    weights = [i for i in items if i.kind == "weight"]
    assert [i.ref for i in weights] == ["wt:2026-12-08", "wt:2026-12-09"]
    assert "1510" in weights[0].text.replace(",", "") and "999" not in "".join(i.text for i in items)
    refs = [i.ref for i in items]
    assert len(refs) == len(set(refs))
    assert items == sorted(items, key=lambda i: (i.day, i.kind, i.ref))
    assert isinstance(items[0], TimelineItem)


def test_future_rows_are_left_out(tmp_path):
    conn = make_db(tmp_path)
    add_weight(conn, "a", "2026-12-20T18:00:00Z", 2000)
    assert build_timeline(conn, "a", TZ, NOW) == []


def test_other_kinds_are_compact_lines_without_note_text(tmp_path):
    conn = make_db(tmp_path)
    q = "SENTINEL-QUOTE started antibiotics"
    conn.executescript(f"""
    INSERT INTO feeding_orders (patient_key, doc_id, at, cal_per_oz, milk, route, volume_ml)
      VALUES ('a','d1','2026-12-08T18:00:00Z',24,'mother','tube',30);
    INSERT INTO intakes (patient_key, doc_id, at, total_ml, ml_per_kg, quote)
      VALUES ('a','d1','2026-12-08T18:00:00Z',300,150,'RAWQUOTE');
    INSERT INTO resp_support (patient_key, doc_id, at, mode, quote)
      VALUES ('a','d1','2026-12-07T18:00:00Z','cpap','RAWQUOTE'),
             ('a','d2','2026-12-08T18:00:00Z','cpap','RAWQUOTE'),
             ('a','d3','2026-12-09T18:00:00Z','room_air','RAWQUOTE');
    INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote)
      VALUES ('a','d1','2026-12-08T18:00:00Z','antibiotics',1,'{q}'),
             ('a','d2','2026-12-09T18:00:00Z','antibiotics',1,'{q}');
    INSERT INTO labs (patient_key, resource_id, code, name, value, unit, flag, at)
      VALUES ('a','lab1','c','Bilirubin',11.2,'mg/dL','H','2026-12-09T18:00:00Z'),
             ('a','lab2','c','Sodium',139,'mmol/L','','2026-12-09T18:00:00Z');
    """)
    items = {i.ref: i for i in build_timeline(conn, "a", TZ, NOW)}
    assert "order:2026-12-08" in items and "intake:2026-12-08" in items
    assert [r for r in items if r.startswith("resp:")] == ["resp:2026-12-07", "resp:2026-12-09"]
    assert len([r for r in items if r.startswith("event:")]) == 1  # copy-forward is one event
    assert "lab:lab1" in items and "lab:lab2" in items  # flagged, and the latest of each test
    assert "RAWQUOTE" not in "".join(i.text for i in items.values())
    ev = next(i for i in items.values() if i.kind == "event")
    assert "SENTINEL-QUOTE" in ev.text and ev.day.isoformat() == "2026-12-08"
    assert all("\n" not in i.text for i in items.values())


def test_labs_have_latest_value_and_earlier_flagged_one(tmp_path):
    conn = make_db(tmp_path)
    conn.executescript("""
    INSERT INTO labs (patient_key, resource_id, code, name, value, unit, flag, at) VALUES
      ('a','h1','hgb','Hemoglobin',8.9,'g/dL','L','2026-12-05T18:00:00Z'),
      ('a','h2','hgb','Hemoglobin',10.5,'g/dL','','2026-12-07T18:00:00Z'),
      ('a','h3','hgb','Hemoglobin',13.1,'g/dL','','2026-12-09T18:00:00Z'),
      ('a','n1','na','Sodium',139,'mmol/L','','2026-12-10T18:00:00Z'),
      ('b','x1','hgb','Hemoglobin',5.0,'g/dL','L','2026-12-09T18:00:00Z');
    """)
    labs = {i.ref: i for i in build_timeline(conn, "a", TZ, NOW) if i.kind == "lab"}
    assert set(labs) == {"lab:h1", "lab:h3", "lab:n1"}  # h2 is neither flagged nor latest
    assert "8.9" in labs["lab:h1"].text and "flag L" in labs["lab:h1"].text
    assert "13.1" in labs["lab:h3"].text and "latest" in labs["lab:h3"].text
    assert labs["lab:h3"].day.isoformat() == "2026-12-09"
    assert "5" not in labs["lab:n1"].text.replace("139", "")
