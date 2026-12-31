# ruff: noqa: F811
"""Task 12: logs carry no private text; every template escapes; no stray |safe."""

import dataclasses
import logging
import re
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nicu.config import UserConfig, WebConfig
from nicu.derive import followups
from nicu.web import app as app_mod
from nicu.web.app import create_app
from nicu.web.views import build_detail
from tests.web.test_overview_page import FAMILY, NOW, PARENT, _open, db  # noqa: F401
from tests.web.test_task11 import full_facts, save

KEY = "twin_a"
TEMPLATES = Path(app_mod.__file__).parent / "templates"
SAFE_ALLOWED = {"sparkline", "day_marks", "line_chart", "share_strip", "share_bars", "intake_strip", "bar_strip", "idfs_strip", "paired_line_chart", "glucose_chart"}
NOTE_SENTINEL = "SENTINELNOTETEXT-7731"
QUOTE_SENTINEL = "SENTINELQUOTE-5519 repeat the head scan"
NAME_SENTINEL = "Sentinelname Zzyzx"
EMAIL_SENTINEL = "sentinel.person@example.com"
HOSTILE = "<script>alert(1)</script> </note> \"quoted\" 'single' & <b>bold</b>"


def sentinel_cfg(cfg):
    users = {
        "p@example.com": UserConfig(NAME_SENTINEL, "parent"),
        "f@example.com": UserConfig("Family Sentinel Qqq", "family"),
    }
    return dataclasses.replace(cfg, web=WebConfig(users=users, access=cfg.web.access, public_host=cfg.web.public_host))


def seed(conn):
    """A note follow-up with a quote and a stored summary, so those templates have text."""
    doc = conn.execute("SELECT doc_id FROM notes WHERE patient_key=?", (KEY,)).fetchone()[0]
    at = (NOW - timedelta(days=1)).isoformat()
    conn.execute(
        "INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote)"
        " VALUES (?,?,?,?,1,?)", (KEY, doc, at, "test_planned", QUOTE_SENTINEL))
    conn.commit()
    save(conn, full_facts(conn))


def seeded_client(conn, cfg):
    seed(conn)
    conn.execute("UPDATE notes SET text = text || ? WHERE patient_key=?", (NOTE_SENTINEL, KEY))
    conn.commit()
    cfg = sentinel_cfg(cfg)
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    app = create_app(
        cfg, conn_factory=lambda: _open(path), clock=lambda: NOW, deployed=True,
        refresh_run=lambda: 0, summary_run=lambda k: 0, allow_headerless_posts=True,
    )
    return TestClient(app), cfg


def tour(client, conn, cfg, headers):
    doc = conn.execute("SELECT doc_id FROM notes WHERE patient_key=?", (KEY,)).fetchone()[0]
    items = followups.visible(followups.compute(conn, KEY, cfg.timezone, NOW), NOW)
    client.get("/", headers=headers)
    client.get(f"/patient/{KEY}", headers=headers)
    client.get(f"/patient/{KEY}/note/{doc}", headers=headers)
    client.get(f"/patient/{KEY}/summary/status", headers=headers)
    client.get("/refresh/status", headers=headers)
    client.get("/static/app.css", headers=headers)
    client.get("/nope", headers=headers)
    client.post("/refresh", headers=headers)
    client.post(f"/patient/{KEY}/summary", headers=headers)
    client.post(f"/patient/{KEY}/followup/{items[0].dedupe_key}/review", headers=headers)


def test_logs_hold_no_private_text(db, caplog, capfd):
    conn, cfg = db
    client, cfg = seeded_client(conn, cfg)
    quotes = [
        f.quote_text for f in build_detail(conn, cfg, KEY, NOW).followups if f.quote_text
    ]
    assert any("SENTINELQUOTE" in q for q in quotes), "the seeded quote must be on the page"
    quotes.append(QUOTE_SENTINEL)
    assert QUOTE_SENTINEL[:30] in client.get(f"/patient/{KEY}", headers=PARENT).text
    note_text = conn.execute(
        "SELECT text FROM notes WHERE patient_key=? LIMIT 1", (KEY,)
    ).fetchone()[0]
    caplog.set_level(logging.DEBUG)
    for headers in (PARENT, FAMILY, {"Cf-Access-Authenticated-User-Email": EMAIL_SENTINEL}, {}):
        tour(client, conn, cfg, headers)
    out, err = capfd.readouterr()
    everything = f"{caplog.text}\n{out}\n{err}"
    private = [
        NOTE_SENTINEL, NAME_SENTINEL, "Family Sentinel Qqq", EMAIL_SENTINEL,
        "p@example.com", "f@example.com", note_text[:40], *quotes,
    ]
    for value in private:
        assert value not in everything


def test_server_error_is_not_logged_with_detail(db, caplog, capfd):
    _conn, cfg = db

    def boom():
        raise RuntimeError(NOTE_SENTINEL)

    client = TestClient(
        create_app(cfg, conn_factory=boom, clock=lambda: NOW, deployed=True),
        raise_server_exceptions=False,
    )
    caplog.set_level(logging.DEBUG)
    r = client.get(f"/patient/{KEY}", headers=PARENT)
    out, err = capfd.readouterr()
    assert r.status_code == 500 and NOTE_SENTINEL not in r.text
    assert NOTE_SENTINEL not in caplog.text + out + err


# --- templates ---------------------------------------------------------------------------


def hostile(obj, path=""):
    """Copy of a view model with every string replaced by hostile text."""
    if isinstance(obj, str):
        return HOSTILE
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.replace(
            obj, **{f.name: hostile(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
        )
    if isinstance(obj, list):
        return [hostile(x) for x in obj]
    if isinstance(obj, tuple):
        return tuple(hostile(x) for x in obj)
    if isinstance(obj, dict):
        return {k: hostile(v) for k, v in obj.items()}
    return obj


def assert_escaped(html: str, where: str, shown: bool = True):
    assert "<script>alert(1)" not in html, where
    assert "</note>" not in html, where
    assert "<b>bold</b>" not in html, where
    if shown:  # _status.html only prints its text for an "ok" run state, which this is not
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html, where
    assert not re.search(r"\"[^\">]*\"quoted\"", html), where  # quote broke out of an attribute


@pytest.fixture
def hostile_client(db, monkeypatch):
    conn, cfg = db
    seed(conn)
    for name in ("build_overview", "build_detail", "build_status", "build_note"):
        real = getattr(app_mod, name)
        monkeypatch.setattr(
            app_mod, name, lambda *a, _r=real, **k: hostile(_r(*a, **k))
        )
    cfg = dataclasses.replace(
        cfg,
        patients=tuple(dataclasses.replace(p, label=HOSTILE) for p in cfg.patients),
        web=WebConfig(
            users={"p@example.com": UserConfig(HOSTILE, "parent")},
            access=cfg.web.access,
            public_host=cfg.web.public_host,
        ),
    )
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    app = create_app(
        cfg, conn_factory=lambda: _open(path), clock=lambda: NOW, deployed=True,
        refresh_run=lambda: 0, summary_run=lambda k: 0,
    )
    return TestClient(app), conn, cfg


def test_every_template_escapes_hostile_text(hostile_client):
    client, conn, _cfg = hostile_client
    doc = conn.execute("SELECT doc_id FROM notes WHERE patient_key=?", (KEY,)).fetchone()[0]
    pages = {
        "overview.html + _card.html": "/",
        "detail.html + _followups/_summary/_idfs_explain": f"/patient/{KEY}",
        "_note.html": f"/patient/{KEY}/note/{doc}",
        "_summary.html": f"/patient/{KEY}/summary/status",
        "_status.html": "/refresh/status",
    }
    for where, path in pages.items():
        r = client.get(path, headers=PARENT)
        assert r.status_code == 200, (where, r.status_code)
        assert_escaped(r.text, where, shown=path != '/refresh/status')


def test_no_template_uses_safe_except_chart_helpers():
    seen = 0
    for f in sorted(TEMPLATES.glob("*.html")):
        text = f.read_text()
        assert "{% autoescape false" not in text and "|raw" not in text, f.name
        for m in re.finditer(r"\{\{(.*?)\}\}", text, re.DOTALL):
            if re.search(r"\|\s*safe\b", m.group(1)):
                seen += 1
                call = re.match(r"\s*(\w+)\(", m.group(1))
                assert call and call.group(1) in SAFE_ALLOWED, (f.name, m.group(0))
        assert not re.search(r"\{%[^%]*\|\s*safe", text), f.name
        assert "Markup(" not in text
    assert seen >= 5  # the grep is looking at the real chart call sites


def test_chart_helpers_escape_text():
    from nicu.web import charts

    out = charts.day_marks([(HOSTILE, 5, HOSTILE, HOSTILE)])
    assert "<script>alert" not in out and "</note>" not in out
