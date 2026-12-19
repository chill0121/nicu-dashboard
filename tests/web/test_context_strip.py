# ruff: noqa: F811
"""Task 6 (Plan 4): the "Getting there" strip. Fake transports only; no real network."""

import re
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
from fastapi.testclient import TestClient

from nicu.config import ContextConfig
from nicu.locking import file_lock
from nicu.secrets import GoogleKey
from nicu.web.app import create_app
from nicu.web.auth import HEADER
from tests.web.test_overview_page import FAMILY, PARENT, cfg_for, db  # noqa: F401

HOME = "sentinel-home-addr"
HOSP = "sentinel-hospital-addr"
LAT, LON = 12.3456, -65.4321
SECRETS = (HOME, HOSP, "12.3456", "65.4321", "fake-key-value")
FORECAST = "https://api.weather.gov/gridpoints/AAA/1,2/forecast/hourly"
T0 = datetime(2030, 1, 5, 15, 15, tzinfo=UTC)  # 7:15 AM in America/Los_Angeles
KEY = GoogleKey("fake-key-value")
GENERIC = "Drive time and weather are not available right now."


def periods(start: datetime, n=8):
    out = []
    for i in range(n):
        at = (start + timedelta(hours=i)).astimezone(UTC) - timedelta(hours=8)
        out.append(
            {
                "startTime": at.strftime("%Y-%m-%dT%H:%M:%S") + "-08:00",
                "temperature": 40 + i,
                "temperatureUnit": "F",
                "shortForecast": f"Cloudy {i}",
                "probabilityOfPrecipitation": {"value": 10 * i},
            }
        )
    return out


class Net:
    """A fake network: drive 22/18 out and 25/20 back; weather from T0. `fail` breaks it."""

    def __init__(self):
        self.fail = False
        self.gate: threading.Event | None = None
        self.calls = 0

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.gate is not None:
            self.gate.wait(10)
        if self.fail:
            return httpx.Response(500)
        if req.url.host == "routes.googleapis.com":
            first = req.content.index(b"sentinel-home-addr") < req.content.index(b"sentinel-hospital-addr")
            now_s, free_s = ("1320s", "1080s") if first else ("1500s", "1200s")
            return httpx.Response(200, json={"routes": [{"duration": now_s, "staticDuration": free_s}]})
        if "/points/" in req.url.path:
            return httpx.Response(200, json={"properties": {"forecastHourly": FORECAST}})
        return httpx.Response(200, json={"properties": {"periods": periods(T0)}})


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


def build(db, net=None, clock=None, context=True, budget=4.0, key=KEY):
    conn, cfg = db
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    if context:
        cfg = replace(cfg, context=ContextConfig(HOME, HOSP, LAT, LON, 15))
    net = net or Net()
    clock = clock or Clock()

    def opener():
        c = sqlite3.connect(path)
        c.row_factory = sqlite3.Row
        return c

    app = create_app(
        cfg,
        conn_factory=opener,
        clock=clock,
        deployed=True,
        allow_headerless_posts=True,
        context_http=httpx.Client(transport=httpx.MockTransport(net.handler)),
        context_key=key,
        context_budget_s=budget,
    )
    return TestClient(app), net, clock, cfg


def text_of(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).replace("&#39;", "'")


def test_fragment_shows_both_directions_and_hours(db):
    client, _, _, _ = build(db)
    r = client.get("/context", headers=PARENT)
    assert r.status_code == 200
    t = text_of(r.text)
    assert "22 min now, 18 min with no traffic" in t
    assert "25 min now, 20 min with no traffic" in t
    assert "Getting there" in t
    assert r.text.count('class="hour"') == 6
    assert "40°F" in t and "Cloudy 0" in t
    assert "8 AM" in t and "1 PM" in t  # next six hours, in the configured time zone
    assert "as of" not in t
    assert GENERIC not in t


def test_page_renders_placeholder_without_fetching(db):
    client, net, _, _ = build(db)
    r = client.get("/", headers=PARENT)
    assert 'hx-get="/context"' in r.text and 'hx-trigger="load"' in r.text
    assert net.calls == 0
    assert "min now" not in r.text
    assert 'id="context"' not in client.get("/patient/twin_a", headers=PARENT).text  # overview only


def test_no_context_config_means_no_strip_and_204(db):
    client, net, _, _ = build(db, context=False)
    assert 'hx-get="/context"' not in client.get("/", headers=PARENT).text
    assert 'hx-get="/context"' not in client.get("/patient/twin_a", headers=PARENT).text
    r = client.get("/context", headers=PARENT)
    assert r.status_code == 204 and r.content == b""
    assert net.calls == 0


def test_failed_fetch_keeps_last_good_with_as_of(db):
    client, net, clock, _ = build(db)
    client.get("/context", headers=PARENT)
    net.fail = True
    clock.now = T0 + timedelta(minutes=30)
    t = text_of(client.get("/context", headers=PARENT).text)
    assert "22 min now, 18 min with no traffic" in t
    assert "as of 7:15 AM" in t
    assert GENERIC not in t


def test_stale_value_from_another_day_names_the_day(db):
    client, net, clock, _ = build(db)
    client.get("/context", headers=PARENT)
    net.fail = True
    clock.now = T0 + timedelta(days=1, hours=1)
    t = text_of(client.get("/context", headers=PARENT).text)
    assert "as of Sat 7:15 AM" in t


def test_first_fetch_failing_shows_one_calm_line(db):
    net = Net()
    net.fail = True
    client, _, _, _ = build(db, net=net)
    r = client.get("/context", headers=PARENT)
    assert r.status_code == 200
    t = text_of(r.text)
    assert t.count(GENERIC) == 1
    assert "min now" not in t and "as of" not in t
    assert 'class="hour"' not in r.text


def test_no_key_drops_drive_but_keeps_weather(db):
    client, _, _, _ = build(db, key=None)
    t = text_of(client.get("/context", headers=PARENT).text)
    assert "Drive time is not available right now." in t
    assert "min now" not in t
    assert "40°F" in t


def test_never_leaks_addresses_or_coordinates(db):
    client, net, clock, _ = build(db)
    pages = [client.get(p, headers=PARENT).text for p in ("/", "/patient/twin_a", "/context")]
    net.fail = True
    clock.now = T0 + timedelta(minutes=30)
    pages.append(client.get("/context", headers=PARENT).text)
    net2 = Net()
    net2.fail = True
    c2, _, _, _ = build(db, net=net2)
    pages.append(c2.get("/context", headers=PARENT).text)
    for html in pages:
        for secret in SECRETS:
            assert secret not in html


def test_403_without_identity_and_unknown_user(db):
    client, net, _, _ = build(db)
    assert client.get("/context").status_code == 403
    assert client.get("/context", headers={HEADER: "stranger@example.com"}).status_code == 403
    assert net.calls == 0


def test_family_and_parent_both_see_it(db):
    client, _, _, _ = build(db)
    for who in (PARENT, FAMILY):
        assert "22 min now" in text_of(client.get("/context", headers=who).text)


def test_context_does_not_take_the_sync_lock(db, tmp_path):
    client, _, _, _ = build(db)
    with file_lock(tmp_path / "sync.lock"):
        r = client.get("/context", headers=PARENT)
    assert r.status_code == 200 and "22 min now" in text_of(r.text)


def test_slow_fetch_does_not_hold_the_request(db):
    net = Net()
    net.gate = threading.Event()
    client, _, _, _ = build(db, net=net, budget=0.2)
    try:
        with client:  # one portal for the whole block, so the slow worker is not awaited at exit
            started = time.monotonic()
            r = client.get("/context", headers=PARENT)
            took = time.monotonic() - started
            assert r.status_code == 200
            assert "Loading drive time and weather" in text_of(r.text)
            assert took < 5 and not net.gate.is_set()  # answered while the fetch was still waiting
            net.gate.set()
    finally:
        net.gate.set()


def test_cached_values_are_not_refetched_inside_cache_minutes(db):
    client, net, clock, _ = build(db)
    client.get("/context", headers=PARENT)
    n = net.calls
    clock.now = T0 + timedelta(minutes=5)
    client.get("/context", headers=PARENT)
    assert net.calls == n


def test_strip_is_an_open_section_with_a_subject_mark():
    from pathlib import Path

    css = (Path(__file__).parents[2] / "src/nicu/web/static/app.css").read_text()
    assert "--subject-context:" in css and ".subj-context" in css
    assert ".context-hours" in css


def test_key_resolution_failing_once_is_retried_not_cached(db):
    calls = []

    def resolver():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("keychain locked")
        return KEY

    conn, cfg = db
    _client, net, _, _ = build(db)
    from nicu.web.app import RESOLVE_KEY

    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    app = create_app(
        replace(cfg, context=ContextConfig(HOME, HOSP, LAT, LON, 15)),
        conn_factory=lambda: _opener(path),
        clock=Clock(),
        deployed=True,
        context_http=httpx.Client(transport=httpx.MockTransport(net.handler)),
        context_key=RESOLVE_KEY,
        context_key_resolver=resolver,
    )
    c = TestClient(app)
    first = text_of(c.get("/context", headers=PARENT).text)
    assert "min now" not in first and net.calls == 0
    second = text_of(c.get("/context", headers=PARENT).text)
    assert "22 min now" in second and len(calls) == 2
    c.get("/context", headers=PARENT)
    assert len(calls) == 2  # resolved once it worked


def _opener(path):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    return c


def test_second_viewer_sees_loading_not_the_failure_line(db):
    net = Net()
    net.gate = threading.Event()
    client, _, _, _ = build(db, net=net, budget=0.3)
    try:
        with client:
            a = client.get("/context", headers=PARENT)  # claims, then outlasts its budget
            b = client.get("/context", headers=PARENT)  # loses the claim
            for r in (a, b):
                t = text_of(r.text)
                assert "Loading drive time and weather" in t
                assert GENERIC not in t
                assert 'hx-get="/context?poll=1"' in r.text and "delay:3s" in r.text
            # after the polling limit the strip gives up and shows the calm line
            last = client.get("/context?poll=5", headers=PARENT)
            assert GENERIC in text_of(last.text) and "hx-get" not in last.text
            net.gate.set()
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                t = text_of(client.get("/context", headers=PARENT).text)
                if "22 min now" in t:
                    break
                time.sleep(0.1)
            assert "22 min now" in t and "hx-get" not in client.get("/context", headers=PARENT).text
    finally:
        net.gate.set()


def test_failed_fetch_is_retried_after_a_minute_not_the_cache_window(db):
    net = Net()
    net.fail = True
    client, _, clock, _ = build(db, net=net)
    client.get("/context", headers=PARENT)
    n = net.calls
    assert n > 0
    clock.now = T0 + timedelta(seconds=30)
    client.get("/context", headers=PARENT)
    assert net.calls == n  # too soon
    net.fail = False
    clock.now = T0 + timedelta(seconds=90)
    t = text_of(client.get("/context", headers=PARENT).text)
    assert net.calls > n and "22 min now" in t
