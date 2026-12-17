from nicu.normalize.notes import notes_from_raw
from nicu.store.raw import content_hash

from .conftest import binary, docref, put


def test_note_text_from_html_binary(conn):
    d = docref("d1", role=("363LN0000X", "Neonatal Nurse"))
    put(conn, "twin_a", d)
    put(conn, "twin_a", binary("b1", "<p>Fed  well</p><p>no\n events</p>"))
    [n] = notes_from_raw(conn, "twin_a")
    assert n["doc_id"] == "d1"
    assert n["text"] == "Fed well\nno events"
    assert n["status"] == "ok"
    assert n["doc_version"] == content_hash(d)
    assert n["written_at"] == "2026-01-02T04:00:00Z"
    assert n["type_label"] == "Progress Notes"
    assert (n["api_role_code"], n["api_role_label"]) == ("363LN0000X", "Neonatal Nurse")
    assert len(n["text_hash"]) == 64 and n["first_seen"]


def test_note_without_binary_is_no_content(conn):
    put(conn, "twin_a", docref("d1"))
    [n] = notes_from_raw(conn, "twin_a")
    assert n["status"] == "no_content" and n["text"] == ""
    assert n["api_role_code"] is None


def test_rtf_binary_ignored(conn):
    put(conn, "twin_a", docref("d1", ctype="text/rtf"))
    put(conn, "twin_a", binary("b1", "{\\rtf1 hello}"))
    [n] = notes_from_raw(conn, "twin_a")
    assert n["status"] == "no_content" and n["text"] == ""


def test_html_chosen_when_both_rtf_and_html(conn):
    d = docref("d1", ctype="text/rtf", binary="rtf")
    d["content"].append({"attachment": {"contentType": "text/html", "url": "Binary/h"}})
    put(conn, "twin_a", d)
    put(conn, "twin_a", binary("rtf", "{\\rtf1 x}"))
    put(conn, "twin_a", binary("h", "<div>real</div>"))
    assert notes_from_raw(conn, "twin_a")[0]["text"] == "real"
