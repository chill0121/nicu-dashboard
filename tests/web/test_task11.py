# ruff: noqa: F811
"""Task 11: the daily summary block on the detail page and parent-only regenerate."""

import json
import re
import threading
from datetime import timedelta
from html.parser import HTMLParser
from types import SimpleNamespace

from fastapi.testclient import TestClient

from nicu.summary import store
from nicu.summary.store import SummaryRow
from nicu.web import refresh as refresh_mod
from nicu.web.app import create_app
from nicu.web.views import build_detail, friendly_dates
from tests.web.test_overview_page import FAMILY, NOW, PARENT, _open, db  # noqa: F401

KEY = "twin_a"


class Ids(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids: set[str] = set()
        self.links: list[str] = []
        self.in_summary = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.add(a["id"])
        if tag == "a" and a.get("href", "").startswith("#"):
            self.links.append(a["href"])


def text_of(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def summary_block(html: str) -> str:
    start = html.index('id="summary"')
    return html[html.rindex("<", 0, start):html.index('id="growth"')]


class Fake:
    def __init__(self, code=0, gate=None):
        self.code, self.gate, self.keys = code, gate, []

    def __call__(self, key):
        self.keys.append(key)
        if self.gate is not None:
            self.gate.wait(5)
        return self.code


def make(conn, cfg, run=None, clock=None):
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    app = create_app(cfg, conn_factory=lambda: _open(path), clock=clock or (lambda: NOW),
                     deployed=True, refresh_run=lambda: 0, allow_headerless_posts=True,
                     summary_run=run or Fake())
    return TestClient(app), app


def doc_ids(conn):
    return [r[0] for r in conn.execute(
        "SELECT doc_id FROM notes WHERE patient_key=? ORDER BY written_at", (KEY,))]


def save(conn, facts, created=None, through=None, status="ok", key=KEY, date=None):
    created = created or (NOW - timedelta(hours=2))
    day = date or created.astimezone().date().isoformat()
    facts = facts if isinstance(facts, str) else json.dumps(facts)
    store.save(conn, SummaryRow(
        patient_key=key, local_date=day, model="m", prompt_version="v", status=status,
        summary_json=facts if status == "ok" else None,
        through_note_at=through or (NOW - timedelta(hours=5)).isoformat(),
        input_tokens=1, output_tokens=1, usd=0.0, created_at=created.isoformat(), attempts=1))


def item(text, *refs):
    return {"text": text, "refs": list(refs)}


def full_facts(conn):
    n = doc_ids(conn)[0]
    return {
        "progress": [item("Weight is steady since 2026-12-14.", f"note:{n}", "wt:2026-12-14")],
        "concerns": [item("Labs were flagged.", "lab:abc", "brady:2026-12-14")],
        "goals": [item("Feeds by mouth.", "order:2026-12-14", "intake:2026-12-14",
                       "idfs:2026-12-14", "len:2026-12-14", "head:2026-12-14")],
        "questions_for_team": [item("You could ask about breathing support.",
                                    "resp:2026-12-14", "event:other:deadbeef0000",
                                    "event:x:y")],
    }


def get(conn, cfg, headers=PARENT, **kw):
    client, app = make(conn, cfg, **kw)
    return client.get(f"/patient/{KEY}", headers=headers), client, app


def test_none_yet_is_neutral(db):
    conn, cfg = db
    r, *_ = get(conn, cfg)
    block = summary_block(r.text)
    assert "No summary yet. The first one appears after the next daily run." in text_of(block)
    assert "error" not in block.lower() and "failed" not in block.lower()
    assert "Summary of the stay so far" in block


def test_all_four_sections_and_every_href_resolves(db):
    conn, cfg = db
    save(conn, full_facts(conn))
    r, *_ = get(conn, cfg)
    block = summary_block(r.text)
    for title in ("Progress", "Concerns", "Goals", "Questions to ask the care team"):
        assert title in block
    assert "AI summary, checked against the notes" in block
    assert "Not medical advice. Ask the care team." in block
    assert "Covers notes through " in block
    p = Ids()
    p.feed(r.text)
    in_block = re.findall(r'href="(#[^"]+)"', block)
    assert len(in_block) >= 8
    for href in in_block:
        assert href[1:] in p.ids, href
    assert f"#note-{doc_ids(conn)[0]}" in in_block
    assert "#growth" in in_block and "#feeds" in in_block and "#brady" in in_block
    assert "#tests" in in_block and "#notes" in in_block
    for raw in ("wt:", "note:", "lab:", "event:"):
        assert raw not in text_of(block)


def test_link_text_is_plain(db):
    conn, cfg = db
    save(conn, full_facts(conn))
    r, *_ = get(conn, cfg)
    labels = re.findall(r"<a [^>]*href=\"#[^\"]+\"[^>]*>([^<]+)</a>", summary_block(r.text))
    assert any(re.fullmatch(r"[a-z ]+note, [A-Z][a-z]{2} \d+", x.strip()) for x in labels)
    assert "weights" in labels and "labs" in labels


def test_note_ref_for_unknown_doc_falls_back(db):
    conn, cfg = db
    save(conn, {"progress": [item("Fine.", "note:nope")], "concerns": [], "goals": [],
                "questions_for_team": []})
    r, *_ = get(conn, cfg)
    assert 'href="#notes"' in summary_block(r.text)
    assert "note-nope" not in r.text


def test_empty_section_skipped(db):
    conn, cfg = db
    save(conn, {"progress": [item("Fine.", "wt:2026-12-14")], "concerns": [], "goals": [],
                "questions_for_team": []})
    r, *_ = get(conn, cfg)
    block = summary_block(r.text)
    assert "Progress" in block and "Concerns" not in block and "Goals" not in block
    assert "Questions to ask" not in block


def test_stale_label(db):
    conn, cfg = db
    save(conn, full_facts(conn), created=NOW - timedelta(hours=40))
    r, *_ = get(conn, cfg)
    t = text_of(summary_block(r.text))
    assert "A newer one appears after the next daily run." in t
    assert "This summary may be out of date." in t
    assert 'class="notice"' in summary_block(r.text)
    save(conn, full_facts(conn), created=NOW - timedelta(hours=35))
    t = text_of(summary_block(get(conn, cfg)[0].text))
    assert "A newer one appears" not in t


def test_html_in_summary_is_escaped(db):
    conn, cfg = db
    save(conn, {"progress": [item("<script>alert(1)</script> <b>x</b>", "wt:2026-12-14")],
                "concerns": [], "goals": [], "questions_for_team": []})
    r, *_ = get(conn, cfg)
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;" in summary_block(r.text) and "<b>x</b>" not in r.text


def test_iso_dates_shown_friendly(db):
    conn, cfg = db
    save(conn, {"progress": [item("Steady since 2026-12-14, was 2026-13-45 and 22026-12-141.",
                                  "wt:2026-12-14")],
                "concerns": [], "goals": [], "questions_for_team": []})
    block = text_of(summary_block(get(conn, cfg)[0].text))
    assert "Steady since Dec 14," in block
    assert "2026-12-14," not in block
    assert "2026-13-45" in block  # not a real date: left alone
    assert friendly_dates("on 2026-01-05.") == "on Jan 5."
    # stored text unchanged
    assert "2026-12-14" in conn.execute("SELECT summary_json FROM summaries").fetchone()[0]


def test_failed_last_attempt_note(db):
    conn, cfg = db
    save(conn, full_facts(conn), created=NOW - timedelta(days=1, hours=1),
         date="2000-01-01")
    today = NOW.astimezone().date().isoformat()
    save(conn, "", status="api_error", date="2099-01-01")  # future row: not today
    t = text_of(summary_block(get(conn, cfg)[0].text))
    assert "did not produce a summary" not in t
    vm_day = build_detail(conn, cfg, KEY, NOW).summary
    assert vm_day.last_attempt_failed is False
    from nicu.web.views import local_date_for
    save(conn, "", status="api_error", date=local_date_for(cfg, NOW),
         created=NOW - timedelta(minutes=5))
    t = text_of(summary_block(get(conn, cfg)[0].text))
    assert "The latest attempt did not produce a summary; showing the last good one." in t
    assert "Progress" in t
    assert today


def test_not_medical_advice_whenever_shown(db):
    conn, cfg = db
    save(conn, full_facts(conn), created=NOW - timedelta(hours=60))
    assert "Not medical advice. Ask the care team." in text_of(summary_block(get(conn, cfg)[0].text))


# ---- regenerate ----

def test_parent_starts_exactly_one_run(db):
    conn, cfg = db
    gate = threading.Event()
    fake = Fake(gate=gate)
    client, app = make(conn, cfg, run=fake)
    hx = {**PARENT, "HX-Request": "true"}
    page = client.get(f"/patient/{KEY}", headers=PARENT).text
    assert "Regenerate now" in summary_block(page)
    r1 = client.post(f"/patient/{KEY}/summary", headers=hx)
    r2 = client.post(f"/patient/{KEY}/summary", headers=hx)
    assert r1.status_code == 200 and r2.status_code == 200
    t = text_of(r1.text)
    assert "Writing the summary... this can take a minute" in t
    assert "Regenerate now" not in r1.text and "Regenerate now" not in r2.text
    assert 'hx-trigger="every 3s"' in r1.text
    gate.set()
    app.state.summary_runners[KEY].join(5)
    assert fake.keys == [KEY]
    done = client.get(f"/patient/{KEY}/summary/status", headers=hx)
    assert 'every 3s' not in done.text and "Regenerate now" in done.text


def test_cooldown_text(db):
    conn, cfg = db
    fake = Fake()
    client, app = make(conn, cfg, run=fake)
    hx = {**PARENT, "HX-Request": "true"}
    client.post(f"/patient/{KEY}/summary", headers=hx)
    app.state.summary_runners[KEY].join(5)
    r = client.post(f"/patient/{KEY}/summary", headers=hx)
    assert "Try again at" in text_of(r.text)
    assert fake.keys == [KEY]


def test_family_403_no_button_no_run(db):
    conn, cfg = db
    fake = Fake()
    client, _ = make(conn, cfg, run=fake)
    r = client.post(f"/patient/{KEY}/summary", headers=FAMILY)
    assert r.status_code == 403
    page = client.get(f"/patient/{KEY}", headers=FAMILY).text
    assert "Regenerate" not in page
    assert fake.keys == []


def test_twin_isolation(db):
    conn, cfg = db
    fake = Fake()
    client, app = make(conn, cfg, run=fake)
    hx = {**PARENT, "HX-Request": "true"}
    client.post("/patient/twin_a/summary", headers=hx)
    app.state.summary_runners["twin_a"].join(5)
    r = client.post("/patient/twin_b/summary", headers=hx)
    assert "Try again at" not in text_of(r.text)
    app.state.summary_runners["twin_b"].join(5)
    assert fake.keys == ["twin_a", "twin_b"]


def test_unknown_patient_404(db):
    conn, cfg = db
    client, _ = make(conn, cfg)
    assert client.post("/patient/nobody/summary", headers=PARENT).status_code == 404


def test_failed_run_keeps_old_summary_and_hides_details(db):
    conn, cfg = db
    save(conn, full_facts(conn))

    def boom(key):
        raise RuntimeError("secret detail 123")

    client, app = make(conn, cfg, run=boom)
    hx = {**PARENT, "HX-Request": "true"}
    client.post(f"/patient/{KEY}/summary", headers=hx)
    app.state.summary_runners[KEY].join(5)
    r = client.get(f"/patient/{KEY}/summary/status", headers=hx)
    t = text_of(r.text)
    assert "Progress" in t and "Weight is steady" in t
    assert "secret detail" not in r.text and "RuntimeError" not in r.text
    assert "could not be updated" in t
    assert "Regenerate now" in r.text


def test_locked_message(db):
    conn, cfg = db
    client, app = make(conn, cfg, run=Fake(code=refresh_mod.EXIT_LOCKED))
    hx = {**PARENT, "HX-Request": "true"}
    client.post(f"/patient/{KEY}/summary", headers=hx)
    app.state.summary_runners[KEY].join(5)
    t = text_of(client.get(f"/patient/{KEY}/summary/status", headers=hx).text)
    assert "an update is running" in t.lower()


def test_non_htmx_post_redirects(db):
    conn, cfg = db
    client, _ = make(conn, cfg)
    r = client.post(f"/patient/{KEY}/summary", headers=PARENT, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/patient/{KEY}#summary"


# ---- the default run (fake client only) ----

def _cfg_dir(cfg, tmp_path):
    from dataclasses import replace
    return replace(cfg, data_dir=tmp_path / "d")


def test_default_run_refuses_debug_logging(db, tmp_path, monkeypatch):
    _, cfg = db
    monkeypatch.setenv("ANTHROPIC_LOG", "debug")
    built = []
    run = refresh_mod.default_summary_run(_cfg_dir(cfg, tmp_path), lambda: built.append(1),
                                          clock=lambda: NOW)
    assert run(KEY) == 2 and built == []


def test_default_run_exits_3_when_locked(db, tmp_path, monkeypatch):
    from nicu.locking import file_lock
    from nicu.pipeline import LOCK_NAME
    _, cfg = db
    monkeypatch.delenv("ANTHROPIC_LOG", raising=False)
    cfg = _cfg_dir(cfg, tmp_path)
    cfg.data_dir.mkdir()
    built = []
    run = refresh_mod.default_summary_run(cfg, lambda: built.append(1), clock=lambda: NOW)
    with file_lock(cfg.data_dir / LOCK_NAME):
        assert run(KEY) == refresh_mod.EXIT_LOCKED
    assert built == []


def test_default_run_with_fake_client(db, tmp_path, monkeypatch):
    from nicu.store.db import connect
    monkeypatch.delenv("ANTHROPIC_LOG", raising=False)
    _, cfg = db
    cfg = _cfg_dir(cfg, tmp_path)
    c = connect(cfg.data_dir)
    c.execute("INSERT INTO notes (patient_key, doc_id, doc_version, written_at, type_label,"
              " status, text, text_hash) VALUES (?,?,?,?,?,?,?,?)",
              (KEY, "n1", "1", (NOW - timedelta(hours=3)).isoformat(), "Progress Notes",
               "ok", "Synthetic note text.", "h"))
    c.execute("INSERT INTO measurements (patient_key, kind, value, unit, at, source)"
              " VALUES (?,?,?,?,?,?)", (KEY, "weight_g", 1250, "g",
                                        (NOW - timedelta(hours=3)).isoformat(), "api"))
    c.commit()
    day = NOW.astimezone(__import__("zoneinfo").ZoneInfo(cfg.timezone)).date().isoformat()
    body = json.dumps({"progress": [{"text": "Weight 1,250 g.", "refs": [f"wt:{day}"]}],
                       "concerns": [], "goals": [], "questions_for_team": []})
    calls = []

    class Client:
        messages = SimpleNamespace(create=lambda **kw: calls.append(kw) or SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=body)],
            usage=SimpleNamespace(input_tokens=10, output_tokens=10)))

    run = refresh_mod.default_summary_run(cfg, lambda: Client(), clock=lambda: NOW)
    code = run(KEY)
    assert len(calls) == 1
    assert code == 0
    assert store.latest(connect(cfg.data_dir), KEY) is not None


def test_refresh_default_run_uses_the_real_pipeline_parser(db, tmp_path, monkeypatch):
    """C1: the Refresh button must keep working as `nicu pipeline` grows flags."""
    from nicu import cli
    from nicu.tools import notes
    _, cfg = db
    monkeypatch.delenv("ANTHROPIC_LOG", raising=False)
    monkeypatch.setattr(notes, "resolve_api_key", lambda: "sk-ant-FAKE-KEY-0000")
    cfg = _cfg_dir(cfg, tmp_path)
    cfg.data_dir.mkdir()
    seen = {}

    def fake_pipeline(*a, **kw):
        seen.update(kw)
        return SimpleNamespace(
            sync_run_id=None, patients={}, pending=0, to_send=0, estimate_usd=0.0,
            extraction=None, extraction_error=None, derived_counts={}, normalized={},
        )

    monkeypatch.setattr(cli, "run_pipeline", fake_pipeline)
    assert refresh_mod.default_run(cfg)() == 0
    assert seen["skip_sync"] is False and seen["skip_extract"] is False
