"""Context cache, weather and drive time. Fakes only; no real network."""

import json
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from nicu.config import ContextConfig
from nicu.context import cache, drive, weather
from nicu.context.refresh import refresh_context
from nicu.secrets import GoogleKey
from nicu.store.db import connect

NOW = datetime(2030, 1, 5, 15, 0, tzinfo=UTC)
HOME = "home-placeholder"
HOSP = "hospital-placeholder"
LAT, LON = 12.3456, -65.4321
KEY = "fake-google-key-value"
FORECAST_URL = "https://api.weather.gov/gridpoints/AAA/1,2/forecast/hourly"
SECRETS = (HOME, HOSP, KEY, "12.3456", "65.4321")


class Cfg:
    def __init__(self, minutes=15):
        self.context = ContextConfig(HOME, HOSP, LAT, LON, minutes)


def _periods(n=8):
    out = []
    for i in range(n):
        start = NOW + timedelta(hours=i - 0)  # first period starts at NOW
        pop = {"value": 20 + i} if i % 2 == 0 else {"value": None}
        p = {
            "startTime": start.astimezone(UTC).isoformat(),
            "endTime": (start + timedelta(hours=1)).isoformat(),
            "temperature": 30 + i,
            "temperatureUnit": "F",
            "shortForecast": f"Cloudy {i}",
        }
        if i != 3:
            p["probabilityOfPrecipitation"] = pop
        out.append(p)
    return out


def nws_handler(calls, hourly_status=200, hourly_body=None):
    def handler(req: httpx.Request):
        calls.append(str(req.url))
        assert req.headers["user-agent"] == "nicu-dashboard"
        assert req.headers["accept"] == "application/geo+json"
        if "/points/" in req.url.path:
            return httpx.Response(200, json={"properties": {"forecastHourly": FORECAST_URL}})
        if hourly_status != 200:
            return httpx.Response(hourly_status)
        if hourly_body is not None:
            return httpx.Response(200, content=hourly_body)
        return httpx.Response(200, json={"properties": {"periods": _periods()}})

    return handler


def routes_handler(seen, durations=("1200s", "900s")):
    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(
            200, json={"routes": [{"duration": durations[0], "staticDuration": durations[1]}]}
        )

    return handler


def combined(calls, seen, **kw):
    nws = nws_handler(calls, **kw)
    routes = routes_handler(seen)

    def handler(req):
        return routes(req) if req.url.host == "routes.googleapis.com" else nws(req)

    return handler


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


# --- drive ----------------------------------------------------------------------
def test_drive_request_and_parsing():
    seen = []
    r = drive.fetch(client(routes_handler(seen)), GoogleKey(KEY), HOME, HOSP, NOW)
    assert (r.minutes_now, r.minutes_free) == (20, 15)
    req = seen[0]
    assert req.method == "POST"
    assert str(req.url) == "https://routes.googleapis.com/directions/v2:computeRoutes"
    assert req.headers["x-goog-api-key"] == KEY
    assert req.headers["x-goog-fieldmask"] == "routes.duration,routes.staticDuration"
    assert KEY not in str(req.url)
    body = json.loads(req.content)
    assert body["origin"] == {"address": HOME}
    assert body["destination"] == {"address": HOSP}
    assert body["travelMode"] == "DRIVE"
    assert body["routingPreference"] == "TRAFFIC_AWARE"
    dep = datetime.fromisoformat(body["departureTime"])
    assert dep >= NOW + timedelta(minutes=5)


def test_drive_rounds_to_minutes():
    r = drive.fetch(client(routes_handler([], ("1234s", "61s"))), GoogleKey(KEY), "a", "b", NOW)
    assert (r.minutes_now, r.minutes_free) == (21, 1)


@pytest.mark.parametrize("bad", [b"not json", b'{"routes": []}', b'{"routes":[{"duration":"x"}]}'])
def test_drive_malformed_raises_clean(bad):
    c = client(lambda req: httpx.Response(200, content=bad))
    with pytest.raises(drive.ContextFetchError) as e:
        drive.fetch(c, GoogleKey(KEY), HOME, HOSP, NOW)
    assert not any(s in str(e.value) for s in SECRETS)


# --- weather --------------------------------------------------------------------
def test_weather_two_step_and_hours():
    calls = []
    r = weather.fetch(client(nws_handler(calls)), LAT, LON, NOW)
    assert len(calls) == 2
    assert "/points/12.3456,-65.4321" in calls[0]
    assert calls[1] == FORECAST_URL
    assert r.now.temp_f == 30 and r.now.short == "Cloudy 0" and r.now.precip_pct == 20
    assert r.next[0].temp_f == 31 and r.next[0].precip_pct is None
    assert r.next[1].precip_pct == 22 and r.next[3].temp_f == 34
    assert r.point == FORECAST_URL


def test_weather_precip_key_absent():
    r = weather.fetch(client(nws_handler([])), LAT, LON, NOW)
    assert r.next[2].temp_f == 33 and r.next[2].precip_pct is None  # key absent entirely
    assert r.next[1].precip_pct == 22


def test_weather_uses_cached_point():
    calls = []
    weather.fetch(client(nws_handler(calls)), LAT, LON, NOW, point=FORECAST_URL)
    assert calls == [FORECAST_URL]


# --- cache ----------------------------------------------------------------------
def test_claim_once_when_stale_then_false_while_fresh(tmp_path):
    conn = connect(tmp_path)
    assert cache.get(conn, "weather") is None
    assert cache.claim(conn, "weather", NOW, 900) is True
    assert cache.claim(conn, "weather", NOW + timedelta(seconds=10), 900) is False
    assert cache.claim(conn, "weather", NOW + timedelta(seconds=900), 900) is True


def test_claim_true_for_exactly_one_thread(tmp_path):
    connect(tmp_path).close()
    results, barrier = [], threading.Barrier(8)

    def worker():
        c = connect(tmp_path)
        barrier.wait()
        results.append(cache.claim(c, "drive_out", NOW, 900))
        c.close()

    ts = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count(True) == 1 and len(results) == 8


def test_put_get_and_error_keeps_payload(tmp_path):
    conn = connect(tmp_path)
    cache.put(conn, "weather", NOW, "ok", {"a": 1})
    cache.put(conn, "weather", NOW, "error", None)
    row = cache.get(conn, "weather")
    assert row.status == "error" and row.payload == {"a": 1}


# --- refresh_context ------------------------------------------------------------
def test_refresh_all_ok_and_payload_clean(tmp_path):
    conn = connect(tmp_path)
    calls, seen = [], []
    refresh_context(conn, Cfg(), client(combined(calls, seen)), GoogleKey(KEY), NOW)
    assert cache.get(conn, "drive_out").payload == {
        "minutes_now": 20,
        "minutes_free": 15,
        "as_of": "2030-01-05T15:00:00+00:00",
    }
    assert cache.get(conn, "drive_back").status == "ok"
    w = cache.get(conn, "weather")
    assert w.status == "ok" and w.payload["now"]["temp_f"] == 30
    assert cache.get(conn, "nws_point").status == "ok"
    body0 = json.loads(seen[0].content)
    assert body0["origin"]["address"] == HOME
    body1 = json.loads(seen[1].content)
    assert body1["origin"]["address"] == HOSP
    dump = json.dumps([tuple(r) for r in conn.execute("SELECT * FROM context_cache")])
    assert not any(s in dump for s in SECRETS)


def test_not_refetched_while_fresh_and_point_cached_forever(tmp_path):
    conn = connect(tmp_path)
    calls, seen = [], []
    c = client(combined(calls, seen))
    refresh_context(conn, Cfg(), c, GoogleKey(KEY), NOW)
    n_calls, n_seen = len(calls), len(seen)
    refresh_context(conn, Cfg(), c, GoogleKey(KEY), NOW + timedelta(minutes=5))
    assert (len(calls), len(seen)) == (n_calls, n_seen)
    refresh_context(conn, Cfg(), c, GoogleKey(KEY), NOW + timedelta(minutes=20))
    assert len(seen) == n_seen + 2
    new = calls[n_calls:]
    assert new == [FORECAST_URL]  # no /points call again


@pytest.mark.parametrize("mode", ["500", "timeout", "malformed"])
def test_failure_keeps_previous_payload_and_marks_error(tmp_path, mode):
    conn = connect(tmp_path)
    calls, seen = [], []
    refresh_context(conn, Cfg(), client(combined(calls, seen)), GoogleKey(KEY), NOW)
    before_w = cache.get(conn, "weather").payload
    before_d = cache.get(conn, "drive_out").payload

    def bad(req):
        if mode == "timeout":
            raise httpx.ReadTimeout("slow", request=req)
        if mode == "500":
            return httpx.Response(500)
        return httpx.Response(200, content=b"{oops")

    refresh_context(conn, Cfg(), client(bad), GoogleKey(KEY), NOW + timedelta(minutes=30))
    for kind, before in (("weather", before_w), ("drive_out", before_d), ("drive_back", before_d)):
        row = cache.get(conn, kind)
        assert row.status == "error"
        if kind != "drive_back":
            assert row.payload == before
    # a non-JSON forecast body deliberately drops the cached point (re-resolved next time)
    assert (cache.get(conn, "nws_point") is None) == (mode == "malformed")


def _boom(req):
    raise httpx.ConnectError(f"boom {req.url} {HOME} {HOSP} {KEY} {LAT} {LON}", request=req)


def _tb(exc):
    import traceback

    return "".join(traceback.format_exception(exc))


@pytest.mark.parametrize(
    "handler",
    [
        _boom,
        lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("slow " + str(req.url), request=req)),
        lambda req: httpx.Response(500),
        lambda req: httpx.Response(200, content=b"{oops"),
    ],
)
def test_direct_fetchers_raise_clean(handler):
    for call in (
        lambda: drive.fetch(client(handler), GoogleKey(KEY), HOME, HOSP, NOW),
        lambda: weather.fetch(client(handler), LAT, LON, NOW),
        lambda: weather.fetch(client(handler), LAT, LON, NOW, point=FORECAST_URL),
    ):
        with pytest.raises(drive.ContextFetchError) as e:
            call()
        text = str(e.value) + repr(e.value) + _tb(e.value)
        assert "12.3456" not in text and "65.4321" not in text
        assert not any(s in text for s in (HOME, HOSP, KEY))


def test_invalid_url_is_reduced():
    def bad(req):
        raise httpx.InvalidURL(f"bad {HOME} {LAT}")

    for call in (
        lambda: drive.fetch(client(bad), GoogleKey(KEY), HOME, HOSP, NOW),
        lambda: weather.fetch(client(bad), LAT, LON, NOW),
    ):
        with pytest.raises(drive.ContextFetchError) as e:
            call()
        assert HOME not in str(e.value) and "12.3456" not in str(e.value)


def test_results_repr_clean():
    r = drive.fetch(client(routes_handler([])), GoogleKey(KEY), HOME, HOSP, NOW)
    w = weather.fetch(client(nws_handler([])), LAT, LON, NOW)
    text = repr(r) + repr(w)
    assert not any(s in text for s in SECRETS)


@pytest.mark.parametrize(
    "url", ["http://api.weather.gov/x", "https://evil.example.com/x", "https://api.weather.gov.evil.example.com/x", "nonsense"]
)
def test_cached_point_must_be_https_nws(url):
    calls = []
    with pytest.raises(weather.StalePoint):
        weather.fetch(client(nws_handler(calls)), LAT, LON, NOW, point=url)
    assert calls == []


def test_returned_point_host_checked():
    def h(req):
        return httpx.Response(
            200, json={"properties": {"forecastHourly": "https://evil.example.com/f"}}
        )

    with pytest.raises(drive.ContextFetchError):
        weather.fetch(client(h), LAT, LON, NOW)


@pytest.mark.parametrize("mode", ["404", "403", "html"])
def test_stale_point_is_dropped_and_recovers(tmp_path, mode):
    conn = connect(tmp_path)
    calls, seen = [], []
    refresh_context(conn, Cfg(), client(combined(calls, seen)), GoogleKey(KEY), NOW)
    assert cache.get(conn, "nws_point") is not None

    def stale(req):
        if req.url.host == "routes.googleapis.com":
            return routes_handler([])(req)
        if mode == "html":
            return httpx.Response(200, content=b"<html>moved</html>")
        return httpx.Response(int(mode))

    later = NOW + timedelta(minutes=20)
    refresh_context(conn, Cfg(), client(stale), GoogleKey(KEY), later)
    assert cache.get(conn, "weather").status == "error"
    assert cache.get(conn, "nws_point") is None
    calls2 = []
    refresh_context(
        conn, Cfg(), client(combined(calls2, [])), GoogleKey(KEY), later + timedelta(minutes=20)
    )
    assert "/points/" in calls2[0]
    assert cache.get(conn, "weather").status == "ok"
    assert cache.get(conn, "nws_point").status == "ok"


def test_server_error_keeps_point(tmp_path):
    conn = connect(tmp_path)
    refresh_context(conn, Cfg(), client(combined([], [])), GoogleKey(KEY), NOW)
    refresh_context(
        conn, Cfg(), client(lambda r: httpx.Response(500)), GoogleKey(KEY), NOW + timedelta(minutes=20)
    )
    assert cache.get(conn, "nws_point").status == "ok"


def test_missing_key_skips_drive_weather_works(tmp_path):
    conn = connect(tmp_path)
    calls, seen = [], []
    refresh_context(conn, Cfg(), client(combined(calls, seen)), None, NOW)
    assert seen == []
    assert cache.get(conn, "drive_out").status == "no_key"
    assert cache.get(conn, "drive_back").status == "no_key"
    assert cache.get(conn, "weather").status == "ok"


def test_no_context_config_is_a_noop(tmp_path):
    conn = connect(tmp_path)

    class C:
        context = None

    refresh_context(conn, C(), client(lambda r: httpx.Response(500)), None, NOW)
    assert conn.execute("SELECT COUNT(*) FROM context_cache").fetchone()[0] == 0
