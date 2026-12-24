import re
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from nicu.derive import brady
from nicu.store import runs
from nicu.store.db import connect
from nicu.synthetic.generator import FAKE_END_DATE, generate_stay
from nicu.synthetic.load import load_synthetic
from nicu.web import app as app_mod
from nicu.web.app import create_app
from nicu.web.views import FollowUpVM, build_overview
from tests.web.access_keys import as_user
from tests.web.test_app_skeleton import make_cfg as make_web_cfg

NOW = datetime(
    FAKE_END_DATE.year, FAKE_END_DATE.month, FAKE_END_DATE.day, 23, 0, tzinfo=UTC
)
PARENT = as_user("p@example.com")  # signed Access token plus the email header
FAMILY = as_user("f@example.com")


def cfg_for(patients):
    return replace(make_web_cfg(), patients=tuple(patients), timezone="America/Los_Angeles")


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path)
    stay = generate_stay()
    load_synthetic(conn, stay, NOW)
    yield conn, cfg_for(stay.patients)
    conn.close()


def make_client(conn, cfg):
    """The app opens (and closes) its own connection per request, like production."""
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    app = create_app(
        cfg,
        conn_factory=lambda: _open(path),
        clock=lambda: NOW,
        deployed=True,
        allow_headerless_posts=True,
    )
    return TestClient(app)


def _open(path):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    return c


@pytest.fixture
def page(db):
    conn, cfg = db
    return make_client(conn, cfg).get("/", headers=PARENT)


def test_both_twin_labels_and_links(page):
    assert page.status_code == 200
    assert "Twin A" in page.text and "Twin B" in page.text
    assert 'href="/patient/twin_a"' in page.text
    assert 'href="/patient/twin_b"' in page.text
    assert page.text.index("Twin A") < page.text.index("Twin B")


def test_tags_and_brady_wording(db, page):
    conn, cfg = db
    assert "from note" in page.text
    # the qualifier shows only where a none covers part of the day, never as a blanket tag
    assert page.text.count(brady.SOURCE_NOTE) <= 2 * 2
    vm = build_overview(conn, cfg, NOW)
    flat = " ".join(re.sub(r"<[^>]+>", " ", page.text.replace("&#39;", "'")).split())
    for c in vm.cards:
        assert " ".join(c.brady_text.split()) in flat
    # the "last recorded N days ago" text is shown unchanged where the tracker gives it
    if any("last recorded" in c.brady_text for c in vm.cards):
        assert "last recorded" in page.text


def test_empty_twin_shows_not_stated_in_each_field(tmp_path):
    conn = connect(tmp_path)
    cfg = cfg_for(generate_stay().patients)
    r = make_client(conn, cfg).get("/", headers=PARENT)
    assert r.status_code == 200
    assert "Twin A" in r.text and "Twin B" in r.text
    vm = build_overview(conn, cfg, NOW)
    for c in vm.cards:
        for f in ("weight_text", "stay_text", "feeding_text", "resp_text", "notable_text"):
            assert getattr(c, f) == "not stated"
    assert r.text.count("not stated") >= 2 * 5
    assert "never" in r.text


def test_followup_label_html_is_escaped(db, monkeypatch):
    conn, cfg = db
    real = app_mod.build_detail
    evil = "<script>alert(1)</script></note>"

    def patched(c, cf, key, now):
        vm = real(c, cf, key, now)
        item = FollowUpVM("k1", evil, "other", "From note", False, "", True)
        return replace(vm, followups=[item])

    monkeypatch.setattr(app_mod, "build_detail", patched)
    r = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT)
    assert "<script>alert(1)" not in r.text
    assert "</note>" not in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text


def test_followup_banner_links_first_twin_with_items(db, monkeypatch):
    conn, cfg = db
    real = app_mod.build_overview

    def patched(c, cf, now):
        vm = real(c, cf, now)
        item = FollowUpVM("k1", "Eye exam", "other", "From note", False, "", True)
        cards = [replace(vm.cards[0], followups=[]), replace(vm.cards[1], followups=[item])]
        return replace(vm, cards=cards, followup_count=1)

    monkeypatch.setattr(app_mod, "build_overview", patched)
    r = make_client(conn, cfg).get("/", headers=PARENT)
    assert re.search(r'href="/patient/twin_b[^"]*"[^>]*>[^<]*Eye exam', r.text)


def test_no_external_urls(page):
    for url in re.findall(r"https?://[^\s\"'<>)]+", page.text):
        # only the SVG namespace is allowed
        assert url == "http://www.w3.org/2000/svg", url
    assert 'src="//' not in page.text
    assert "static/htmx.min.js" in page.text


def test_cache_control_no_store(page):
    assert page.headers["cache-control"] == "no-store"


def test_refresh_form_parent_only(db):
    conn, cfg = db
    c = make_client(conn, cfg)
    parent = c.get("/", headers=PARENT).text
    family = c.get("/", headers=FAMILY).text
    assert re.search(r'<form[^>]*action="/refresh"', parent)
    assert "Refresh" in parent
    assert "<form" not in family
    assert ">Refresh<" not in family
    assert "Updated" in family


def test_user_name_in_page(db):
    conn, cfg = db
    r = make_client(conn, cfg).get("/", headers=FAMILY)
    assert "Family 1" in r.text


def test_no_drive_time_text_without_context_config(page):
    assert "Drive time and weather" not in page.text


def test_failed_last_run_shows_failure_and_last_success(db):
    conn, cfg = db
    conn.execute("DELETE FROM sync_runs")
    conn.commit()
    ok = runs.start_run(conn, "pipeline", NOW - timedelta(hours=30))
    runs.record_patient_result(conn, ok, "twin_a", _result("ok"))
    runs.finish_run(conn, ok, NOW - timedelta(hours=30))
    bad = runs.start_run(conn, "pipeline", NOW - timedelta(hours=1))
    runs.record_patient_result(conn, bad, "twin_a", _result("error"))
    runs.finish_run(conn, bad, NOW - timedelta(hours=1))
    text = make_client(conn, cfg).get("/", headers=FAMILY).text
    vm = build_overview(conn, cfg, NOW)
    assert vm.last_run_ok is False and vm.last_success_text
    assert "Update failed" in text
    assert vm.updated_at_text in text  # Task 7b: relative plus absolute time
    assert "Updated " not in text.replace("Update failed", "")


def test_ok_run_shows_updated_time(db):
    conn, cfg = db
    conn.execute("DELETE FROM sync_runs")
    conn.commit()
    r = runs.start_run(conn, "pipeline", NOW - timedelta(hours=2))
    runs.record_patient_result(conn, r, "twin_a", _result("ok"))
    runs.finish_run(conn, r, NOW - timedelta(hours=2))
    vm = build_overview(conn, cfg, NOW)
    text = make_client(conn, cfg).get("/", headers=FAMILY).text
    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text))  # the time part sits in its own span
    assert f"Updated {vm.updated_at_text}" in plain
    assert "Update failed" not in text


def test_css_tokens_and_static_served(db):
    conn, cfg = db
    c = make_client(conn, cfg)
    css = c.get("/static/app.css", headers=PARENT)
    assert css.status_code == 200
    for tok in ("--color-bg", "--color-alert", "--font-size-md", "--space-4", "--radius-md"):
        assert tok in css.text
    assert "prefers-color-scheme: dark" in css.text and "min-width: 720px" in css.text
    assert "http" not in css.text
    assert c.get("/static/htmx.min.js", headers=PARENT).status_code == 200
    assert c.get("/static/app.css").status_code == 403  # identity still required


def test_templates_are_package_data():
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    cfg = tomllib.loads((root / "pyproject.toml").read_text())
    data = cfg["tool"]["setuptools"]["package-data"]["nicu.web"]
    assert any("templates" in p for p in data) and any("static" in p for p in data)


def _result(status):
    return runs.PatientResult(status=status)
