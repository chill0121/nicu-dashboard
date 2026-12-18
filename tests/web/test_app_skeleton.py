import sqlite3
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from nicu.config import AiConfig, Config, FhirConfig, UserConfig, WebConfig
from nicu.web.app import create_app
from nicu.web.auth import HEADER
from tests.web.access_keys import ACCESS, as_user

NOW = datetime(2026, 2, 1, 12, tzinfo=UTC)


def make_cfg(dev_user=None):
    return Config(
        fhir=FhirConfig("https://f.test/", "c", "http://127.0.0.1:1/cb", "openid"),
        patients=(),
        data_dir=__import__("pathlib").Path("/nonexistent-synthetic"),
        keychain_service="svc-synthetic",
        ai=AiConfig(),
        web=WebConfig(
            users={
                "p@example.com": UserConfig("Parent 1", "parent"),
                "f@example.com": UserConfig("Family 1", "family"),
            },
            dev_user=dev_user,
            access=ACCESS,  # synthetic team and audience; tokens signed in tests
            public_host="testserver",  # TestClient's default Host (deployed needs one)
        ),
    )


def client(deployed=True, dev_user=None):
    app = create_app(
        make_cfg(dev_user),
        conn_factory=lambda: sqlite3.connect(":memory:"),
        clock=lambda: NOW,
        deployed=deployed,
        allow_headerless_posts=True,
        refresh_run=lambda: 0,  # never the real pipeline
    )
    # Local mode answers loopback requests only.
    return TestClient(app) if deployed else TestClient(app, base_url="http://127.0.0.1:8000")


def test_healthz_open():
    r = client().get("/healthz")
    assert r.status_code == 200


@pytest.mark.parametrize("path", ["/"])
def test_pages_403_without_identity(path):
    assert client().get(path).status_code == 403


@pytest.mark.parametrize("path", ["/"])
def test_pages_200_with_identity(path):
    assert client().get(path, headers=as_user("f@example.com")).status_code == 200


def test_unknown_email_403_generic_body():
    r = client().get("/", headers={HEADER: "stranger@example.com"})
    assert r.status_code == 403
    assert "stranger" not in r.text and "x.test" not in r.text
    assert "Parent 1" not in r.text


def test_unknown_route_also_403_without_identity():
    assert client().get("/nope").status_code == 403
    assert client().post("/refresh").status_code == 403


def test_refresh_parent_ok_family_403():
    c = client()
    assert c.post("/refresh", headers=as_user("p@example.com")).status_code == 200
    assert c.post("/refresh", headers=as_user("f@example.com")).status_code == 403


def test_dev_user_locally():
    c = client(deployed=False, dev_user="p@example.com")
    assert c.get("/").status_code == 200


def test_identity_resolved_once_on_state():
    c = client()
    r = c.get("/", headers=as_user("p@example.com"))
    assert "Parent 1" in r.text
