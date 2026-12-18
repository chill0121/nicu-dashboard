# ruff: noqa: F811
"""Plan 4 task 3: the "sign in to MyChart again" notice, from the latest sync result."""

import re
from datetime import timedelta
from pathlib import Path

import pytest

from nicu.store.runs import PatientResult, finish_run, record_patient_result, start_run
from nicu.web.views import build_status
from tests.web.test_overview_page import FAMILY, NOW, PARENT, db, make_client  # noqa: F401

KEY = "twin_a"
NOTICE = "MyChart needs a new sign-in on the host computer. Data shown is from the last update."


def record(conn, at, **results):
    run_id = start_run(conn, "t", at)
    for key, status in results.items():
        record_patient_result(conn, run_id, key, PatientResult(status=status))
    finish_run(conn, run_id, at)


def text_of(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def notice(html: str) -> str:
    start = html.index('<section class="banner banner-alert login-notice"')
    return html[start : html.index("</section>", start)]


def doc_id(conn):
    return conn.execute(
        "SELECT doc_id FROM visits WHERE patient_key=? LIMIT 1", (KEY,)
    ).fetchone()[0]


def pages(conn):
    return ["/", f"/patient/{KEY}", f"/patient/{KEY}/note/{doc_id(conn)}"]


@pytest.fixture
def expired(db):
    conn, cfg = db
    record(conn, NOW + timedelta(minutes=1), twin_a="auth_expired", twin_b="ok")
    return conn, cfg


def test_not_shown_when_latest_results_ok(db):
    conn, cfg = db
    record(conn, NOW + timedelta(minutes=1), twin_a="ok", twin_b="ok")
    c = make_client(conn, cfg)
    for path in pages(conn):
        assert "nicu auth" not in c.get(path, headers=PARENT).text
        assert NOTICE not in text_of(c.get(path, headers=PARENT).text)
    assert build_status(conn, cfg, NOW).login_needed == ()


def test_shown_on_every_page_for_parent_and_family(expired):
    conn, cfg = expired
    c = make_client(conn, cfg)
    for path in pages(conn):
        for who in (PARENT, FAMILY):
            r = c.get(path, headers=who)
            assert r.status_code == 200, path
            assert 'class="banner banner-alert login-notice"' in r.text, path
            assert NOTICE in text_of(r.text), path
            assert "Twin A" in text_of(notice(r.text))


def test_only_parent_sees_the_command(expired):
    conn, cfg = expired
    c = make_client(conn, cfg)
    for path in pages(conn):
        assert "nicu auth twin_a" in text_of(c.get(path, headers=PARENT).text)
        fam = c.get(path, headers=FAMILY).text
        assert "nicu auth" not in fam
        assert "command" not in text_of(notice(fam)).lower()


def test_only_the_expired_patient_is_named(expired):
    conn, cfg = expired
    assert build_status(conn, cfg, NOW).login_needed == ("Twin A",)
    record(conn, NOW + timedelta(minutes=2), twin_a="auth_expired", twin_b="auth_expired")
    assert build_status(conn, cfg, NOW).login_needed == ("Twin A", "Twin B")


def test_disappears_after_a_newer_ok_result(expired):
    conn, cfg = expired
    record(conn, NOW + timedelta(minutes=5), twin_a="ok")
    c = make_client(conn, cfg)
    assert "login-notice" not in c.get("/", headers=PARENT).text
    assert build_status(conn, cfg, NOW).login_needed == ()


def test_error_result_clears_nothing_new_but_is_not_a_login_problem(db):
    conn, cfg = db
    record(conn, NOW + timedelta(minutes=1), twin_a="error", twin_b="ok")
    assert build_status(conn, cfg, NOW).login_needed == ()


def test_labels_come_from_config_and_are_escaped(expired):
    from dataclasses import replace

    conn, cfg = expired
    patients = tuple(
        replace(p, label="<b>Baby & Co</b>") if p.key == KEY else p for p in cfg.patients
    )
    cfg = replace(cfg, patients=patients)
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    block = notice(html)
    assert "<b>Baby" not in block
    assert "&lt;b&gt;Baby &amp; Co&lt;/b&gt;" in block


def test_uses_existing_attention_token_and_no_new_colour():
    css = Path("src/nicu/web/static/app.css").read_text()
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    assert re.search(r"\.banner-alert\s*{[^}]*var\(--color-alert\)", css)
    rules = re.findall(r"\.login-notice[^{]*{([^}]*)}", css)
    assert rules
    for body in rules:
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgb|hsl", body)
    tpl = Path("src/nicu/web/templates/_login_notice.html").read_text()
    assert "style=" not in tpl and not re.search(r"(?<!&)#[0-9a-fA-F]{3,8}\b", tpl)


def test_csp_unchanged_and_family_has_no_new_controls(expired):
    conn, cfg = expired
    c = make_client(conn, cfg)
    fam = c.get("/", headers=FAMILY)
    assert "<form" not in notice(fam.text)
    base = c.get("/", headers=PARENT).headers.get("content-security-policy")
    assert base == c.get("/", headers=FAMILY).headers.get("content-security-policy")


# --- the calm "notes not read" status note (scheduled run without a usable API key) -----------


def test_key_note_hidden_by_default(db):
    conn, cfg = db
    c = make_client(conn, cfg)
    assert not build_status(conn, cfg, NOW).key_missing
    assert "Anthropic key" not in text_of(c.get("/", headers=PARENT).text)
    assert "have not been read" not in text_of(c.get("/", headers=FAMILY).text)


def test_key_note_wording_differs_for_parent_and_family(db):
    from nicu.schedule import NOTICE_NO_KEY, set_notice

    conn, cfg = db
    set_notice(conn, NOTICE_NO_KEY, True, NOW)
    assert build_status(conn, cfg, NOW).key_missing
    c = make_client(conn, cfg)
    for path in pages(conn) + [f"/patient/{KEY}"]:
        parent = text_of(c.get(path, headers=PARENT).text)
        family = text_of(c.get(path, headers=FAMILY).text)
        assert "Anthropic key" in parent and "nicu" in parent, path
        assert "Newer notes have not been read yet." in family, path
        assert "Anthropic" not in family and "nicu" not in family, path
    set_notice(conn, NOTICE_NO_KEY, False, NOW)
    assert "Anthropic key" not in text_of(c.get("/", headers=PARENT).text)
