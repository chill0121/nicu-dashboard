# ruff: noqa: F811
import pytest

from nicu.derive import followups
from nicu.web.auth import HEADER
from tests.web.test_overview_page import FAMILY, NOW, PARENT, db, make_client  # noqa: F401

UNKNOWN = {HEADER: "nobody@example.com"}
EVIL = "<script>alert(1)</script> </note> & more"


def _items(conn, cfg, key):
    return followups.visible(followups.compute(conn, key, cfg.timezone, NOW), NOW)


@pytest.fixture
def setup(db):
    conn, cfg = db
    a, b = cfg.patients[0].key, cfg.patients[1].key
    items = _items(conn, cfg, a)
    assert items, "synthetic twin A should have a follow-up"
    return conn, cfg, a, b, items[0].dedupe_key, make_client(conn, cfg)


def _url(key, dk):
    return f"/patient/{key}/followup/{dk}/review"


def _reviewed(conn, cfg, key):
    return [(i.dedupe_key, i.reviewed_by) for i in _items(conn, cfg, key) if i.reviewed]


def test_parent_sees_button_family_does_not(setup):
    _, _, a, _, _, c = setup
    assert "Mark reviewed" in c.get(f"/patient/{a}", headers=PARENT).text
    assert "Mark reviewed" not in c.get(f"/patient/{a}", headers=FAMILY).text


def test_parent_review_records_name_and_fades(setup):
    conn, cfg, a, _, dk, c = setup
    r = c.post(_url(a, dk), headers={**PARENT, "HX-Request": "true"})
    assert r.status_code == 200
    assert 'id="followups"' in r.text and "<html" not in r.text
    assert "Reviewed by Parent 1" in r.text
    assert "followup-reviewed" in r.text
    assert (dk, "Parent 1") in _reviewed(conn, cfg, a)
    # family sees who reviewed, without a button for that item
    page = c.get(f"/patient/{a}", headers=FAMILY).text
    assert "Reviewed by Parent 1" in page and "Mark reviewed" not in page


def test_plain_post_redirects_back(setup):
    _, _, a, _, dk, c = setup
    r = c.post(_url(a, dk), headers=PARENT, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/patient/{a}#followups"


def test_family_post_403_no_change(setup):
    conn, cfg, a, _, dk, c = setup
    assert c.post(_url(a, dk), headers=FAMILY).status_code == 403
    assert _reviewed(conn, cfg, a) == []


def test_unknown_email_403_everywhere(setup):
    conn, cfg, a, _, dk, c = setup
    assert c.get(f"/patient/{a}", headers=UNKNOWN).status_code == 403
    assert c.get(f"/patient/{a}/note/x", headers=UNKNOWN).status_code == 403
    assert c.post(_url(a, dk), headers=UNKNOWN).status_code == 403
    assert _reviewed(conn, cfg, a) == []


def test_cross_twin_post_404_no_change(setup):
    conn, cfg, a, b, dk, c = setup
    assert c.post(_url(b, dk), headers=PARENT).status_code == 404
    assert c.post(_url(a, "nope:none"), headers=PARENT).status_code == 404
    assert c.post(_url("ghost", dk), headers=PARENT).status_code == 404
    assert _reviewed(conn, cfg, a) == [] and _reviewed(conn, cfg, b) == []


def test_source_note_link_for_note_followup(setup):
    conn, cfg, a, _, _, c = setup
    notes = [i for i in _items(conn, cfg, a) if i.source == "note"]
    if notes:
        page = c.get(f"/patient/{a}", headers=PARENT).text
        assert f'href="/patient/{a}/note/{notes[0].source_ref}"' in page


def test_full_note_page(setup):
    conn, _cfg, a, b, _, c = setup
    doc = conn.execute("SELECT doc_id FROM notes WHERE patient_key=?", (a,)).fetchone()[0]
    r = c.get(f"/patient/{a}/note/{doc}", headers=FAMILY)
    assert r.status_code == 200
    assert "<pre" in r.text and "style=" not in r.text  # pre-wrap lives in app.css
    assert f"/patient/{a}#note-{doc}" in r.text
    assert r.headers["cache-control"] == "no-store"
    assert c.get(f"/patient/{b}/note/{doc}", headers=PARENT).status_code == 404
    assert c.get(f"/patient/{a}/note/missing", headers=PARENT).status_code == 404


def test_note_text_escaped(setup):
    conn, _cfg, a, _, _, c = setup
    conn.execute(
        "INSERT INTO notes (patient_key, doc_id, written_at, type_label, text) "
        "VALUES (?,?,?,?,?)",
        (a, "evil-1", "2031-03-31T10:00:00+00:00", "Progress <b>Note</b>", EVIL),
    )
    conn.commit()
    r = c.get(f"/patient/{a}/note/evil-1", headers=PARENT)
    assert "<script>alert" not in r.text and "&lt;script&gt;" in r.text
    assert "&lt;/note&gt;" in r.text and "<b>Note</b>" not in r.text
    d = c.get(f"/patient/{a}", headers=PARENT).text
    assert "<script>alert" not in d and "&lt;script&gt;" in d
