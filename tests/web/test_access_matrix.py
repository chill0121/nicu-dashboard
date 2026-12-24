# ruff: noqa: F811
"""Task 12: every route, every identity; same-origin rule for POSTs; response headers."""

import dataclasses

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

from nicu.derive import followups
from nicu.web.access import TOKEN_HEADER
from nicu.web.app import MARKER_HEADER, create_app, same_origin_ok
from nicu.web.auth import HEADER
from tests.web.access_keys import as_user, sign, tampered
from tests.web.test_overview_page import FAMILY, NOW, PARENT, _open, db  # noqa: F401

UNKNOWN = as_user("nobody@example.com")  # validly signed, but not in the config
NONE: dict[str, str] = {}
SAME = {"Origin": "http://testserver"}
HX = {"HX-Request": "true"}
KEY = "twin_a"
IDENTITIES = ("none", "unknown", "family", "parent")
HEADERS = {"none": NONE, "unknown": UNKNOWN, "family": FAMILY, "parent": PARENT}

# (method, route path) -> expected status per identity: none, unknown, family, parent.
# Only /healthz is open. A route that is not listed here fails test_every_route_is_listed.
DENIED = 403
TABLE = {
    ("GET", "/healthz"): (200, 200, 200, 200),
    ("GET", "/"): (DENIED, DENIED, 200, 200),
    ("GET", "/patient/{key}"): (DENIED, DENIED, 200, 200),
    ("POST", "/patient/{key}/summary"): (DENIED, DENIED, DENIED, 200),
    ("GET", "/patient/{key}/summary/status"): (DENIED, DENIED, 200, 200),
    ("GET", "/patient/{key}/note/{doc_id}"): (DENIED, DENIED, 200, 200),
    ("POST", "/patient/{key}/followup/{dedupe_key}/review"): (DENIED, DENIED, DENIED, 200),
    ("POST", "/refresh"): (DENIED, DENIED, DENIED, 200),
    ("GET", "/refresh/status"): (DENIED, DENIED, 200, 200),
    ("GET", "/context"): (DENIED, DENIED, 204, 204),  # no context config here: 204, no fetch
    ("GET", "/photos"): (DENIED, DENIED, 404, 404),  # no photo folder here; test_photos_web has one
    ("GET", "/photos/another"): (DENIED, DENIED, 404, 404),
    ("GET", "/photos/file/{pid}"): (DENIED, DENIED, 404, 404),
    ("GET", "/static/{path:path}"): (DENIED, DENIED, 200, 200),  # the static mount
}
CALLS = []  # what the app was asked to run: nothing may run for a denied request


def make(conn, cfg, *, headerless=False, deployed=True, cfg_override=None):
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    app = create_app(
        cfg_override or cfg,
        conn_factory=lambda: _open(path),
        clock=lambda: NOW,
        deployed=deployed,
        refresh_run=lambda: CALLS.append("refresh") or 0,
        summary_run=lambda k: CALLS.append(("summary", k)) or 0,
        allow_headerless_posts=headerless,
    )
    local = {} if deployed else {"base_url": "http://127.0.0.1:8000"}  # loopback only
    return TestClient(app, **local), app


@pytest.fixture(autouse=True)
def _clear_calls():
    CALLS.clear()


def route_table(app):
    found = set()
    for r in app.routes:
        if isinstance(r, Mount):
            found.add(("GET", r.path + "/{path:path}"))
            continue
        for m in r.methods - {"HEAD", "OPTIONS"}:
            found.add((m, r.path))
    return found


def concrete(conn, cfg, path):
    doc = conn.execute("SELECT doc_id FROM notes WHERE patient_key=?", (KEY,)).fetchone()[0]
    items = followups.visible(followups.compute(conn, KEY, cfg.timezone, NOW), NOW)
    return (
        path.replace("{key}", KEY)
        .replace("{doc_id}", doc)
        .replace("{dedupe_key}", items[0].dedupe_key)
        .replace("{path:path}", "app.css")
    )


def test_every_route_is_listed(db):
    conn, cfg = db
    _, app = make(conn, cfg)
    assert route_table(app) == set(TABLE)  # new route without an entry fails here


def test_only_healthz_is_open():
    assert [k for k, v in TABLE.items() if v[0] != DENIED] == [("GET", "/healthz")]


@pytest.mark.parametrize("ident", IDENTITIES)
@pytest.mark.parametrize("route", sorted(TABLE))
def test_access_matrix(db, route, ident):
    conn, cfg = db
    client, _ = make(conn, cfg)
    method, pattern = route
    headers = {**HEADERS[ident], **HX}
    if method == "POST":
        headers.update(SAME)
    r = client.request(
        method, concrete(conn, cfg, pattern), headers=headers, follow_redirects=False
    )
    assert r.status_code == TABLE[route][IDENTITIES.index(ident)]
    if r.status_code == 403:
        assert r.text in ("Not allowed.", '{"detail":"Not allowed"}')  # generic body
    # every response that reached the app carries the marker, its 403s included, so
    # check-deploy can tell "Access stopped it" from "the app answered"
    assert r.headers[MARKER_HEADER] == "1"


@pytest.mark.parametrize("ident", ("none", "unknown"))
@pytest.mark.parametrize(
    "path", ["/nope", "/static/nope.css", "/docs", "/openapi.json", "/redoc", "/patient/x/y/z"]
)
@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "PATCH", "DELETE"])
def test_unknown_identity_403_on_any_path(db, path, ident, method):
    conn, cfg = db
    client, _ = make(conn, cfg)
    r = client.request(method, path, headers={**HEADERS[ident], **SAME})
    assert r.status_code == 403 and r.text == "Not allowed."


@pytest.mark.parametrize("path", ["/docs", "/openapi.json", "/redoc", "/nope"])
def test_known_identity_gets_404_not_docs(db, path):
    conn, cfg = db
    client, _ = make(conn, cfg)
    assert client.get(path, headers=PARENT).status_code == 404


def test_family_cannot_post_and_nothing_runs(db):
    conn, cfg = db
    client, _ = make(conn, cfg)
    for method, pattern in TABLE:
        if method == "POST":
            r = client.post(concrete(conn, cfg, pattern), headers={**FAMILY, **HX, **SAME})
            assert r.status_code == 403
    assert CALLS == []


def test_deployed_without_access_header_403_on_every_page(db):
    conn, cfg = db
    open_cfg = dataclasses.replace(cfg, web=dataclasses.replace(cfg.web, dev_user="p@example.com"))
    client, _ = make(conn, cfg, deployed=True, cfg_override=open_cfg)
    for (method, pattern) in TABLE:
        if pattern == "/healthz":
            continue
        r = client.request(method, concrete(conn, cfg, pattern), headers=SAME)
        assert r.status_code == 403, pattern
    local, _ = make(conn, cfg, deployed=False, cfg_override=open_cfg)
    assert local.get("/").status_code == 200  # the dev user only counts when not deployed


# --- same-origin rule for POSTs -------------------------------------------------------

POSTS = [p for m, p in TABLE if m == "POST"]


@pytest.mark.parametrize(
    "extra",
    [
        {"Origin": "https://evil.example.com"},
        {"Origin": "null"},
        {"Origin": "http://testserver.evil.example.com"},
        {"Referer": "https://evil.example.com/page"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "same-origin", "Origin": "https://evil.example.com"},
        {"Origin": "http://testserver", "Referer": "https://evil.example.com/"},
    ],
)
@pytest.mark.parametrize("pattern", POSTS)
def test_cross_site_post_denied_and_nothing_runs(db, pattern, extra):
    conn, cfg = db
    client, _ = make(conn, cfg, headerless=True)  # even where headerless posts are allowed
    before = conn.execute("SELECT COUNT(*) FROM followup_review").fetchone()[0]
    r = client.post(concrete(conn, cfg, pattern), headers={**PARENT, **HX, **extra})
    assert r.status_code == 403 and r.text == "Not allowed."
    assert CALLS == []
    assert conn.execute("SELECT COUNT(*) FROM followup_review").fetchone()[0] == before


@pytest.mark.parametrize(
    "extra",
    [
        {"Origin": "http://testserver"},
        {"Referer": "http://testserver/patient/twin_a"},
        {"Sec-Fetch-Site": "same-origin"},
        {"Sec-Fetch-Site": "none"},
        {"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"},
    ],
)
def test_same_origin_post_passes_even_when_headerless_not_allowed(db, extra):
    conn, cfg = db
    client, _ = make(conn, cfg, headerless=False)
    r = client.post("/refresh", headers={**PARENT, **HX, **extra})
    assert r.status_code == 200


def test_headerless_post_denied_by_default(db):
    conn, cfg = db
    client, _ = make(conn, cfg)  # allow_headerless_posts defaults to False
    assert client.post("/refresh", headers=PARENT).status_code == 403
    assert CALLS == []


def test_headerless_post_allowed_only_with_flag(db):
    conn, cfg = db
    client, _ = make(conn, cfg, headerless=True)
    assert client.post("/refresh", headers=PARENT).status_code == 200


def test_default_is_false():
    import inspect

    p = inspect.signature(create_app).parameters["allow_headerless_posts"]
    assert p.default is False


def test_gets_never_need_origin(db):
    conn, cfg = db
    client, _ = make(conn, cfg)
    assert client.get("/", headers=PARENT).status_code == 200
    assert client.get("/", headers={**PARENT, "Origin": "https://evil.example.com"}).status_code == 200


@pytest.mark.parametrize(
    ("hdrs", "flag", "ok"),
    [
        ({}, False, False),
        ({}, True, True),
        ({"sec-fetch-site": "cross-site"}, True, False),
        ({"sec-fetch-site": "none"}, False, True),
        ({"origin": "http://h", "host": "h"}, False, True),
        ({"origin": "http://h", "host": "other"}, True, False),
        ({"origin": "http://h"}, True, False),  # no Host to compare with
        ({"referer": "http://h/x?y=1", "host": "h"}, False, True),
        ({"referer": "http://H:8000/x", "host": "h:8000"}, False, True),
    ],
)
def test_same_origin_ok_unit(hdrs, flag, ok):
    assert same_origin_ok(hdrs, flag) is ok


# --- response headers ------------------------------------------------------------------


def _doc(conn):
    return conn.execute("SELECT doc_id FROM notes WHERE patient_key=?", (KEY,)).fetchone()[0]


def check_headers(r):
    h = r.headers
    assert h["cache-control"] == "no-store"
    assert h["x-content-type-options"] == "nosniff"
    assert h["referrer-policy"] == "same-origin"
    assert h["x-frame-options"] == "DENY"
    csp = {d.split()[0]: d.split()[1:] for d in h["content-security-policy"].split(";") if d.strip()}
    assert csp["default-src"] == ["'self'"]
    assert csp["script-src"] == ["'self'"]
    assert csp["frame-ancestors"] == ["'none'"]
    assert "'unsafe-inline'" not in h["content-security-policy"]
    assert "'unsafe-eval'" not in h["content-security-policy"]


def test_security_headers_on_every_kind_of_response(db):
    conn, cfg = db
    client, _ = make(conn, cfg)
    pages = [
        client.get("/", headers=PARENT),
        client.get(f"/patient/{KEY}", headers=FAMILY),
        client.get(f"/patient/{KEY}/note/{_doc(conn)}", headers=PARENT),
        client.get("/", headers=UNKNOWN),  # 403
        client.get("/nope", headers=PARENT),  # 404
        client.get("/static/app.css", headers=PARENT),
        client.get("/static/app.css"),  # static, no identity: 403
        client.get("/healthz"),
        client.post("/refresh", headers=FAMILY),  # 403 by role
        client.post("/refresh", headers={**PARENT, "Origin": "https://evil.example.com"}),
    ]
    assert [p.status_code for p in pages] == [200, 200, 200, 403, 404, 200, 403, 200, 403, 403]
    for r in pages:
        check_headers(r)


def test_server_error_has_headers_and_no_detail(db):
    _conn, cfg = db

    def boom():
        raise RuntimeError("sentinel-secret-detail")

    app = create_app(cfg, conn_factory=boom, clock=lambda: NOW, deployed=True)
    client = TestClient(app, raise_server_exceptions=False)
    r = client.get(f"/patient/{KEY}", headers=PARENT)
    assert r.status_code == 500 and "sentinel" not in r.text
    check_headers(r)


def test_pages_have_no_inline_script_or_style(db):
    import re

    conn, cfg = db
    client, _ = make(conn, cfg)
    for path in ("/", f"/patient/{KEY}", f"/patient/{KEY}/note/{_doc(conn)}"):
        html = client.get(path, headers=PARENT).text
        assert not re.search(r"<script(?![^>]*\bsrc=)", html), path
        assert "<style" not in html and not re.search(r"\sstyle\s*=", html), path
        assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE), path  # onclick etc.
        assert "javascript:" not in html


def test_htmx_is_told_not_to_inject_style_or_eval(db):
    conn, cfg = db
    client, _ = make(conn, cfg)
    html = client.get("/", headers=PARENT).text
    assert 'name="htmx-config"' in html
    assert '"includeIndicatorStyles": false' in html and '"allowEval": false' in html


# --- forged Access identities (Task 7): every route but /healthz denies, nothing runs ------

FORGED = {
    "header_only": {HEADER: "p@example.com"},
    "token_only": {TOKEN_HEADER: sign("p@example.com")},
    "claim_mismatch": as_user("p@example.com", sign("f@example.com")),
    "tampered": as_user("p@example.com", tampered("f@example.com", "p@example.com")),
    "wrong_aud": as_user("p@example.com", sign("p@example.com", aud="other-aud")),
}


@pytest.mark.parametrize("forged", sorted(FORGED))
@pytest.mark.parametrize("route", sorted(TABLE))
def test_forged_identity_matrix(db, route, forged):
    conn, cfg = db
    client, _ = make(conn, cfg, headerless=True)
    method, pattern = route
    r = client.request(
        method,
        concrete(conn, cfg, pattern),
        headers={**FORGED[forged], **HX, **SAME},
        follow_redirects=False,
    )
    if pattern == "/healthz":
        assert r.status_code == 200
        return
    assert r.status_code == 403 and r.text == "Not allowed."
    assert r.headers[MARKER_HEADER] == "1"
    assert CALLS == []
