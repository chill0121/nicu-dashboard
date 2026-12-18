"""Task 7 step 5: same-origin rule behind the tunnel (cloudflared forwards Host unchanged)."""

import dataclasses
import sqlite3

import pytest
from fastapi.testclient import TestClient

from nicu.web.app import create_app, same_origin_ok
from tests.web.access_keys import FakeCerts, as_user
from tests.web.test_app_skeleton import NOW, make_cfg

PUBLIC_HOST = "dashboard.example.com"
TUNNEL = {"host": PUBLIC_HOST}  # what httpHostHeader makes the origin see


def test_forwarded_host_and_matching_origin_pass():
    assert same_origin_ok({**TUNNEL, "origin": f"https://{PUBLIC_HOST}"}, False) is True
    assert same_origin_ok(
        {**TUNNEL, "origin": f"https://{PUBLIC_HOST}", "sec-fetch-site": "same-origin"}, False
    ) is True
    assert same_origin_ok({**TUNNEL, "referer": f"https://{PUBLIC_HOST}/patient/x"}, False) is True


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example.com",
        f"https://{PUBLIC_HOST}.evil.example.com",
        f"https://www.{PUBLIC_HOST}",
        "null",
    ],
)
def test_foreign_origin_fails(origin):
    assert same_origin_ok({**TUNNEL, "origin": origin}, True) is False


def test_cross_site_fetch_metadata_fails():
    assert same_origin_ok(
        {**TUNNEL, "origin": f"https://{PUBLIC_HOST}", "sec-fetch-site": "cross-site"}, True
    ) is False


def test_tunnel_like_request_through_the_app():
    cfg = make_cfg()
    cfg = dataclasses.replace(cfg, web=dataclasses.replace(cfg.web, public_host=PUBLIC_HOST))
    app = create_app(
        cfg,
        conn_factory=lambda: sqlite3.connect(":memory:"),
        clock=lambda: NOW,
        deployed=True,
        refresh_run=lambda: 0,
        access_certs=FakeCerts(),
    )
    c = TestClient(app, base_url=f"https://{PUBLIC_HOST}")
    who = as_user("p@example.com")
    ok = c.post("/refresh", headers={**who, "Origin": f"https://{PUBLIC_HOST}",
                                     "Sec-Fetch-Site": "same-origin"})
    assert ok.status_code == 200
    bad = c.post("/refresh", headers={**who, "Origin": "https://evil.example.com"})
    assert bad.status_code == 403
    cross = c.post("/refresh", headers={**who, "Origin": f"https://{PUBLIC_HOST}",
                                        "Sec-Fetch-Site": "cross-site"})
    assert cross.status_code == 403
