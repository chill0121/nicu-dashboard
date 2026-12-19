# ruff: noqa: F811
import re
from dataclasses import replace
from datetime import date

import pytest

from nicu.config import PatientConfig
from nicu.derive import brady
from nicu.web.views import build_detail
from tests.web.test_overview_page import NOW, PARENT, cfg_for, db, make_client  # noqa: F401

SECTIONS = ["header", "followups", "summary", "growth", "brady", "feeds", "tests", "notes"]


@pytest.fixture
def detail(db):
    conn, cfg = db
    return make_client(conn, cfg).get(f"/patient/{cfg.patients[0].key}", headers=PARENT)


def test_sections_present_in_order(detail):
    assert detail.status_code == 200
    pos = [detail.text.index(f'id="{s}"') for s in SECTIONS]
    assert pos == sorted(pos)


def test_headers_and_charts(detail):
    assert detail.headers["cache-control"] == "no-store"
    assert "Twin A" in detail.text
    assert detail.text.count("<svg") >= 4
    assert "Latest" in detail.text and re.search(r" g \(\d+ (lb \d+ )?oz\) on ", detail.text)
    assert "from note" in detail.text or "measured" in detail.text
    assert detail.text.count(brady.SOURCE_NOTE) <= 2  # only for a partial none


def test_notes_newest_first_with_anchors_and_links(db, detail):
    conn, cfg = db
    key = cfg.patients[0].key
    ids = [n.doc_id for n in build_detail(conn, cfg, key, NOW).notes]
    assert ids
    assert f'id="note-{ids[0]}"' in detail.text
    assert f'href="/patient/{key}/note/{ids[0]}"' in detail.text
    assert detail.text.index(f'id="note-{ids[0]}"') < detail.text.index(f'id="note-{ids[-1]}"')


def test_new_results_marked_with_text(detail):
    # new results (if any) carry words, not colour alone
    assert "Test results" in detail.text
    if 'class="tag new"' in detail.text:
        assert "new result" in detail.text


def test_unknown_key_404(db):
    conn, cfg = db
    assert make_client(conn, cfg).get("/patient/nope", headers=PARENT).status_code == 404


def test_unknown_email_403(db):
    conn, cfg = db
    c = make_client(conn, cfg)
    bad = {PARENT and next(iter(PARENT)): "x@example.com"}
    assert c.get("/patient/twin_a", headers=bad).status_code == 403


def test_sparse_twin_no_500(db):
    conn, cfg = db
    cfg = replace(cfg, patients=(*cfg.patients, PatientConfig("twin_z", "Twin Z", date(2031, 1, 1), 30, 0)))
    r = make_client(conn, cfg).get("/patient/twin_z", headers=PARENT)
    assert r.status_code == 200
    assert "not stated" in r.text
    assert "No notes yet" in r.text
    for s in ("header", "summary", "followups", "growth", "nodata", "notes"):  # empty ones fold
        assert f'id="{s}"' in r.text
