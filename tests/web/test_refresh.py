# ruff: noqa: F811
import threading
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from nicu.web.app import create_app
from nicu.web.auth import HEADER, Identity
from nicu.web.refresh import RefreshRunner
from tests.web.test_overview_page import FAMILY, NOW, PARENT, _open, db  # noqa: F401

UNKNOWN = {HEADER: "nobody@example.com"}
ME = Identity("p@example.com", "Parent 1", "parent")


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class Fake:
    def __init__(self, code=0, exc=None, gate=None):
        self.code, self.exc, self.gate = code, exc, gate
        self.calls = 0
        self.threads = set()

    def __call__(self):
        self.calls += 1
        self.threads.add(threading.get_ident())
        if self.gate is not None:
            self.gate.wait(5)
        if self.exc:
            raise self.exc
        return self.code


# ---- runner ----

def test_two_quick_starts_one_thread():
    gate = threading.Event()
    fake = Fake(gate=gate)
    r = RefreshRunner(fake, Clock(), 300)
    assert r.start(ME) == "started"
    assert r.start(ME) == "running"
    assert r.status().state == "running" and r.status().started_by_name == "Parent 1"
    gate.set()
    r.join(5)
    assert fake.calls == 1 and len(fake.threads) == 1
    assert threading.get_ident() not in fake.threads
    st = r.status()
    assert st.state == "idle" and st.exit_code == 0 and st.last_success_at == NOW


def test_cooldown_then_allowed():
    clock, fake = Clock(), Fake()
    r = RefreshRunner(fake, clock, 300)
    assert r.start(ME) == "started"
    r.join(5)
    clock.now = NOW + timedelta(seconds=299)
    assert r.start(ME) == "cooldown"
    clock.now = NOW + timedelta(seconds=300)
    assert r.start(ME) == "started"
    r.join(5)
    assert fake.calls == 2


def test_exit_1_failed_keeps_last_success():
    clock, codes = Clock(), iter([0, 1])
    r = RefreshRunner(lambda: next(codes), clock, 0)
    r.start(ME)
    r.join(5)
    ok_at = r.status().last_success_at
    clock.now = NOW + timedelta(hours=1)
    r.start(ME)
    r.join(5)
    st = r.status()
    assert st.state == "failed" and st.exit_code == 1 and st.last_success_at == ok_at


def test_exit_3_not_failure_not_success():
    r = RefreshRunner(lambda: 3, Clock(), 0)
    r.start(ME)
    r.join(5)
    st = r.status()
    assert st.state == "idle" and st.exit_code == 3 and st.last_success_at is None


def test_exception_clears_running_and_fails():
    r = RefreshRunner(Fake(exc=RuntimeError("SECRET-TEXT")), Clock(), 0)
    r.start(ME)
    r.join(5)
    assert r.status().state == "failed"
    assert "SECRET-TEXT" not in repr(r.status())


# ---- routes ----

def make(db, run, clock=None):
    conn, cfg = db
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    clock = clock or Clock()
    app = create_app(
        cfg, conn_factory=lambda: _open(path), clock=clock, deployed=True, refresh_run=run,
        allow_headerless_posts=True,
    )
    return TestClient(app), app.state.refresh


def test_family_post_403_nothing_runs(db):
    fake = Fake()
    c, runner = make(db, fake)
    assert c.post("/refresh", headers=FAMILY).status_code == 403
    runner.join(1)
    assert fake.calls == 0


def test_parent_post_starts_once_and_returns_partial(db):
    gate = threading.Event()
    fake = Fake(gate=gate)
    c, runner = make(db, fake)
    r = c.post("/refresh", headers=PARENT)
    assert r.status_code == 200
    assert 'id="status"' in r.text and 'aria-live="polite"' in r.text
    assert "Refreshing... this can take a few minutes" in r.text
    c.post("/refresh", headers=PARENT)
    gate.set()
    runner.join(5)
    assert fake.calls == 1


def test_polling_only_while_running(db):
    gate = threading.Event()
    c, runner = make(db, Fake(gate=gate))
    assert "every 3s" not in c.get("/", headers=PARENT).text
    assert "every 3s" in c.post("/refresh", headers=PARENT).text
    running = c.get("/refresh/status", headers=FAMILY)
    assert "every 3s" in running.text and "Refreshing..." in running.text
    assert "Refresh</button>" not in running.text  # family: text only
    gate.set()
    runner.join(5)
    done = c.get("/refresh/status", headers={**FAMILY, "HX-Request": "true"})
    assert "every 3s" not in done.text
    assert done.headers.get("HX-Refresh") == "true"


def test_family_sees_run_started_by_parent_without_button(db):
    gate = threading.Event()
    c, runner = make(db, Fake(gate=gate))
    c.post("/refresh", headers=PARENT)
    page = c.get("/", headers=FAMILY).text
    gate.set()
    runner.join(5)
    assert "Refreshing..." in page and "<form" not in page


def test_status_open_to_family_and_has_markup(db):
    c, _ = make(db, Fake())
    r = c.get("/refresh/status", headers=FAMILY)
    assert r.status_code == 200
    assert 'id="status"' in r.text and 'aria-live="polite"' in r.text


def test_failed_run_neutral_text_keeps_last_success(db):
    conn, _ = db
    conn.execute(
        "INSERT INTO sync_runs (trigger, started_at, finished_at, status) "
        "VALUES ('pipeline', ?, ?, 'ok')",
        ((NOW - timedelta(hours=2)).isoformat(), (NOW - timedelta(hours=2)).isoformat()),
    )
    conn.commit()
    c, runner = make(db, Fake(code=1))
    c.post("/refresh", headers=PARENT)
    runner.join(5)
    text = c.get("/refresh/status", headers=PARENT).text
    assert "Update failed." in text and "Last successful update: " in text
    assert "No successful update yet" not in text
    assert "Updated " not in text.replace("Last successful update", "")
    assert "Try Refresh" in text


def test_exit_3_text(db):
    c, runner = make(db, Fake(code=3))
    c.post("/refresh", headers=PARENT)
    runner.join(5)
    text = c.get("/refresh/status", headers=FAMILY).text
    assert "A scheduled update is running." in text and "Update failed" not in text


def test_exception_text_not_shown(db):
    c, runner = make(db, Fake(exc=RuntimeError("SECRET-TEXT")))
    c.post("/refresh", headers=PARENT)
    runner.join(5)
    for r in (c.get("/refresh/status", headers=PARENT), c.get("/", headers=PARENT)):
        assert "SECRET-TEXT" not in r.text and "RuntimeError" not in r.text
        assert "Update failed." in r.text
    assert runner.status().state == "failed"


def test_cooldown_message(db):
    fake = Fake()
    c, runner = make(db, fake)
    c.post("/refresh", headers=PARENT)
    runner.join(5)
    r = c.post("/refresh", headers=PARENT)
    assert "Refreshed a moment ago. Try again at " in r.text
    assert fake.calls == 1


def test_button_markup(db):
    c, _ = make(db, Fake())
    t = c.get("/", headers=PARENT).text
    assert 'hx-post="/refresh"' in t and 'hx-target="#status"' in t
    assert "hx-disabled-elt" in t


@pytest.mark.parametrize("method,path", [("get", "/refresh/status"), ("post", "/refresh")])
def test_unknown_email_403(db, method, path):
    fake = Fake()
    c, runner = make(db, fake)
    assert getattr(c, method)(path, headers=UNKNOWN).status_code == 403
    runner.join(1)
    assert fake.calls == 0
