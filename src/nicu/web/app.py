"""FastAPI app skeleton: identity middleware and stub routes."""

import asyncio
import contextlib
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from nicu.config import Config
from nicu.context.refresh import refresh_context
from nicu.derive import brady, followups
from nicu.derive.timeutil import today as local_today
from nicu.photos import PhotoLibrary
from nicu.secrets import resolve_google_key
from nicu.web import access as access_mod
from nicu.web.auth import Identity, header_values, require_parent, resolve_identity
from nicu.web.charts import (
    bar_strip,
    day_marks,
    fmt_num,
    glucose_chart,
    idfs_strip,
    line_chart,
    paired_line_chart,
    paired_rows,
    share_bars,
    share_strip,
    sparkline,
)
from nicu.web.refresh import (
    EXIT_LOCKED,
    RefreshRunner,
    default_run,
    default_summary_run,
)
from nicu.web.units import fmt_lb_oz, fmt_lb_oz_words
from nicu.web.views import (
    CONTEXT_UNAVAILABLE,
    DRIVE_UNAVAILABLE,
    NEVER,
    WEATHER_UNAVAILABLE,
    OverviewVM,
    build_context,
    build_detail,
    build_note,
    build_overview,
    build_status,
    nav_twins,
    photo_vms,
    twin_slot,
)

RESOLVE_KEY = object()  # context_key default: look the key up (environment, then Keychain)
CONTEXT_BUDGET_S = 4.0  # how long /context waits for a due fetch before showing the cache
CONTEXT_HTTP_TIMEOUT_S = 3.0
CONTEXT_MAX_POLLS = 5  # a loading strip re-asks every 3 s this many times, then shows the calm line
OPEN_PATHS = frozenset({"/healthz"})
FORBIDDEN_BODY = "Not allowed."  # generic: no email, name or config value
# On every response the app serves, its 403s included (set in `_harden`): check-deploy fails
# any public (unauthenticated) probe that sees it, because that means Access did not gate the
# request. Cloudflare adds cf-ray to the app's own denial too, so cf-ray alone proves nothing.
MARKER_HEADER = "X-NICU-App"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})  # loopback names, any port
CF_HEADER_PREFIX = "cf-"  # every header Cloudflare adds (Cf-Ray, Cf-Connecting-Ip, Cf-Access-*)


WEB_DIR = Path(__file__).parent

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    # No inline script or style anywhere: HTMX is told not to inject its indicator
    # <style> or use eval (see the htmx-config meta in base.html).
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
}


def _host_of(value: str) -> str | None:
    """Host[:port] of an Origin or Referer value; None when absent or unparseable."""
    try:
        return urlsplit(value).netloc.lower() or None
    except ValueError:
        return None


def same_origin_ok(headers, allow_headerless: bool) -> bool:
    """Same-origin rule for state-changing requests (CSRF; users carry an Access cookie).

    Deny when any of Sec-Fetch-Site, Origin or Referer says cross-site (Sec-Fetch-Site
    must be same-origin or none; Origin/Referer host must equal the Host header). When
    none of the three is present (a non-browser client) allow only if allow_headerless.
    """
    site = headers.get("sec-fetch-site")
    origin = headers.get("origin")
    referer = headers.get("referer")
    if site is None and origin is None and referer is None:
        return allow_headerless
    if site is not None and site.lower() not in ("same-origin", "none"):
        return False
    host = (headers.get("host") or "").lower()
    for value in (origin, referer):
        if value is not None and (not host or _host_of(value) != host):
            return False
    return True


def _single_host(headers) -> str | None:
    values = header_values(headers, "host")
    return values[0].strip().lower() if len(values) == 1 else None


def is_loopback_host(host: str) -> bool:
    """127.0.0.1, localhost or [::1], each with an optional non-empty ASCII-digit port."""
    if host.startswith("[::1]"):
        name, rest = "[::1]", host[len("[::1]"):]
    else:
        name, sep, port = host.partition(":")
        rest = sep + port
    if name not in LOCAL_HOSTS:
        return False
    if rest == "":
        return True
    port = rest[1:]
    return rest[0] == ":" and port != "" and port.isascii() and port.isdigit()


def host_allowed(headers, public_host: str) -> bool:
    """Deployed Host check (DNS rebinding): exactly one Host header, equal to the public
    host (no port) or a loopback name with an optional numeric port."""
    host = _single_host(headers)
    if host is None:
        return False
    return host == public_host.strip().lower() or is_loopback_host(host)


def local_request_ok(headers) -> bool:
    """Local (non-deployed) mode answers only direct loopback requests.

    A request with any Cloudflare header, or a Host that is not loopback, came through the
    tunnel (or a rebound browser): it must never become the dev user.
    """
    if any(k.lower().startswith(CF_HEADER_PREFIX) for k in headers):
        return False
    host = _single_host(headers)
    return host is not None and is_loopback_host(host)


def public_host_ok(value: str | None) -> bool:
    """A usable public host: non-empty, no whitespace anywhere (no padding, no blanks)."""
    return bool(value) and not any(c.isspace() for c in value)


def _deny():
    """The one denial: fixed body, no detail (the marker header is added by `_harden`)."""
    return _harden(PlainTextResponse(FORBIDDEN_BODY, status_code=403))


# Photos may stay in the reader's own browser for an hour, so the slider moves without loading each
# one again. "private" keeps them out of Cloudflare's cache.
PHOTO_CACHE = "private, max-age=3600"


def _harden(response):
    photo = response.headers.get("cache-control") == PHOTO_CACHE
    for k, v in SECURITY_HEADERS.items():
        if photo and k == "Cache-Control":
            continue
        response.headers[k] = v
    response.headers[MARKER_HEADER] = "1"
    return response


def intake_strip(marks) -> str:
    """Labelled per-day intake marks (label, mL, "count", title) as an SVG string."""
    return day_marks(list(marks))


BRADY_SCALE = 8  # both twins' strips share this top; a larger count is drawn at full height
BRADY_LEGEND = (
    "Last 7 days, oldest first. Bar: count. 1+: events noted without an exact count. Hollow 0: none reported. "
    "?: unclear. \u2013: not in the notes. help: an event needed touch, oxygen or another intervention."
)


def _refresh_info(st) -> dict:
    """What the status partial needs from the in-memory runner."""
    return {
        "state": st.state,
        "locked": st.state == "idle" and st.exit_code == EXIT_LOCKED,
    }


def utcnow() -> datetime:
    return datetime.now(UTC)


def create_app(
    cfg: Config,
    *,
    conn_factory: Callable[[], sqlite3.Connection],
    clock: Callable[[], datetime] = utcnow,
    deployed: bool = False,
    refresh_run: Callable[[], int] | None = None,
    summary_run: Callable[[str], int] | None = None,
    allow_headerless_posts: bool = False,
    context_http: httpx.Client | None = None,
    context_key=RESOLVE_KEY,
    context_key_resolver: Callable[[], object] | None = None,
    context_budget_s: float = CONTEXT_BUDGET_S,
    access_certs: access_mod.CertSource | None = None,
    access_clock: Callable[[], datetime] = utcnow,
) -> FastAPI:
    access = cfg.web.access
    certs = None
    if deployed:
        if access is None:  # fail closed: never trust identity headers without a token check
            raise ValueError("deployed mode needs [web.access]")
        if not public_host_ok(cfg.web.public_host):  # the Host check needs a clean one
            raise ValueError("deployed mode needs web.public_host")
        certs = (
            access_certs
            if access_certs is not None
            else access_mod.default_cert_source(access.team_domain)
        )
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg = cfg
    app.state.conn_factory = conn_factory
    app.state.clock = clock
    runner = RefreshRunner(
        refresh_run if refresh_run is not None else default_run(cfg),
        clock,
        cfg.web.refresh_cooldown_s,
    )
    app.state.refresh = runner
    run_summary = summary_run if summary_run is not None else default_summary_run(cfg)
    summary_runners = {  # one runner per patient: its own cooldown and one-at-a-time
        p.key: RefreshRunner(
            lambda key=p.key: run_summary(key), clock, cfg.web.refresh_cooldown_s
        )
        for p in cfg.patients
    }
    app.state.summary_runners = summary_runners
    templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))  # autoescape on
    templates.env.globals.update(
        sparkline=sparkline,
        share_bars=share_bars,
        share_strip=share_strip,
        bar_strip=bar_strip,
        idfs_strip=idfs_strip,
        day_marks=lambda marks: day_marks(marks, top=BRADY_SCALE),
        line_chart=line_chart,
        glucose_chart=glucose_chart,
        paired_line_chart=paired_line_chart,
        paired_rows=paired_rows,
        intake_strip=intake_strip,
        fmt_num=fmt_num,
        lboz_text=fmt_lb_oz,
        lboz_words=fmt_lb_oz_words,
        nav_twins=lambda: nav_twins(cfg),
        twin_slot=lambda key: twin_slot(cfg, key),
        brady_legend=BRADY_LEGEND,
        context_enabled=cfg.context is not None,
        photos_enabled=cfg.photos_dir is not None,
        refresh_info=lambda: _refresh_info(runner.status()),
        summary_info=lambda key: _refresh_info(summary_runners[key].status()),
    )
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    async def _verified_email(headers) -> str | None:
        """The verified Access email claim, or None. Never logs or echoes anything."""
        tokens = header_values(headers, access_mod.TOKEN_HEADER)
        if len(tokens) != 1:
            return None
        try:
            return await asyncio.to_thread(
                access_mod.verify_access_jwt, tokens[0], access, certs, access_clock()
            )
        except Exception:  # noqa: BLE001 - AccessDenied or anything else: fail closed
            return None

    @app.middleware("http")
    async def identity_middleware(request: Request, call_next):
        if deployed:
            if not host_allowed(request.headers, cfg.web.public_host):
                return _deny()
        elif not local_request_ok(request.headers):
            return _deny()  # tunnel traffic never reaches the dev user
        is_open = request.url.path in OPEN_PATHS
        verified = None
        if deployed and not is_open:  # /healthz stays open: no token work, no cert fetch
            verified = await _verified_email(request.headers)
        identity = resolve_identity(request.headers, cfg.web, deployed, verified)
        request.state.identity = identity
        if identity is None and not is_open:
            return _deny()
        if request.method not in SAFE_METHODS and not same_origin_ok(
            request.headers, allow_headerless_posts
        ):
            return _deny()
        try:
            response = await call_next(request)
        except Exception:  # noqa: BLE001 - answer generically, never echo details
            response = PlainTextResponse("Server error.", status_code=500)  # no details
        return _harden(response)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        return _harden(PlainTextResponse("Server error.", status_code=500))

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    library = None
    if cfg.photos_dir is not None:
        born = min(p.birth_date for p in cfg.patients)
        library = PhotoLibrary(cfg.photos_dir, cfg.data_dir / "photo-cache", cfg.timezone, born)

    def _photo_of_the_day():
        """Today's photo for the overview; None when there is none or anything goes wrong."""
        if library is None:
            return None
        try:
            day = local_today(clock(), cfg.timezone)
            pick = library.of_the_day(library.scan(day).photos, day)
            return photo_vms([pick], cfg.patients)[0] if pick else None
        except Exception:  # noqa: BLE001 - a photo never takes the medical page down
            return None

    @app.get("/photos", response_class=HTMLResponse)
    def photos_page(request: Request, at: int | None = None):
        if library is None:
            raise HTTPException(404)
        found = library.scan(local_today(clock(), cfg.timezone))
        shown = photo_vms(found.photos, cfg.patients)
        last = len(shown) - 1
        return templates.TemplateResponse(
            request,
            "photos.html",
            {
                "photos": shown,
                "i": last if at is None else max(0, min(at, last)),
                "left_out": found.left_out,
                "user_name": request.state.identity.name,
                "nav_current": "photos",
            },
        )

    @app.get("/photos/another", response_class=HTMLResponse)
    def another_photo(request: Request, after: str = ""):
        found = library.scan(local_today(clock(), cfg.timezone)).photos if library else []
        pick = library.another(found, after) if found else None
        if pick is None:
            raise HTTPException(404)
        photo = photo_vms([pick], cfg.patients)[0]
        return templates.TemplateResponse(request, "_moment.html", {"photo": photo})

    @app.get("/photos/file/{pid}")
    def photo_file(pid: str):
        path = library.copy(pid) if library else None
        if path is None and library is not None:  # a page opened before the service restarted
            library.scan(local_today(clock(), cfg.timezone))
            path = library.copy(pid)
        if path is None:
            raise HTTPException(404)
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": PHOTO_CACHE})

    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request):
        who: Identity = request.state.identity
        conn = conn_factory()
        try:
            try:
                vm = build_overview(conn, cfg, clock())
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc):
                    raise
                vm = OverviewVM(NEVER, False, None, 0, [])  # database not created yet
        finally:
            conn.close()
        first = next((c for c in vm.cards if c.followups), None)
        return templates.TemplateResponse(
            request,
            "overview.html",
            {
                "vm": vm,
                "user_name": who.name,
                "role": who.role,
                "is_parent": who.role == "parent",
                "brady_source": brady.SOURCE_NOTE,
                "followup_target": first.key if first else None,
                "status": vm,
                "nav_current": "overview",
                "photo": _photo_of_the_day(),
            },
        )

    ctx_state: dict = {}
    ctx_lock = threading.Lock()

    def _context_deps():
        """(http client, key), built together under a lock. If resolving the key raises,
        nothing is stored, so the next request retries instead of caching a half state."""
        with ctx_lock:
            if "deps" not in ctx_state:
                key = (
                    (context_key_resolver or resolve_google_key)()
                    if context_key is RESOLVE_KEY
                    else context_key
                )
                http = context_http or httpx.Client(
                    timeout=CONTEXT_HTTP_TIMEOUT_S, follow_redirects=False
                )
                ctx_state["deps"] = (http, key)
            return ctx_state["deps"]

    def _context_refresh() -> None:
        """Runs in a worker thread with its own connection: fetch whatever is due."""
        http, key = _context_deps()
        conn = conn_factory()
        try:
            refresh_context(conn, cfg, http, key, clock())
        finally:
            conn.close()

    @app.get("/context", response_class=HTMLResponse)
    async def context(request: Request, poll: int = 0):
        # Identity is checked by the middleware. This route never takes the sync lock.
        if cfg.context is None:
            return Response(status_code=204)
        with contextlib.suppress(Exception):  # timeout or failure: show what the cache holds
            await asyncio.wait_for(asyncio.to_thread(_context_refresh), context_budget_s)
        conn = conn_factory()
        try:
            vm = build_context(conn, cfg, clock())
        finally:
            conn.close()
        poll = max(0, min(poll, CONTEXT_MAX_POLLS))
        loading = vm.loading and poll < CONTEXT_MAX_POLLS  # then fall back to the calm line
        return templates.TemplateResponse(
            request,
            "_context.html",
            {
                "ctx": vm,
                "loading": loading,
                "next_poll": poll + 1,
                "unavailable": CONTEXT_UNAVAILABLE,
                "drive_unavailable": DRIVE_UNAVAILABLE,
                "weather_unavailable": WEATHER_UNAVAILABLE,
            },
        )

    def _known(key: str) -> None:
        if not any(p.key == key for p in cfg.patients):
            raise HTTPException(status_code=404, detail="Not found")

    def _source_docs(conn, key: str) -> dict[str, str]:
        """dedupe_key -> doc id, for follow-ups that come from one note."""
        return {
            i.dedupe_key: i.source_ref
            for i in followups.compute(conn, key, cfg.timezone, clock())
            if i.source == "note"
        }

    def _detail_ctx(request: Request, conn, key: str) -> dict:
        who: Identity = request.state.identity
        return {
            "vm": build_detail(conn, cfg, key, clock()),
            "key": key,
            "source_docs": _source_docs(conn, key),
            "status": build_status(conn, cfg, clock()),
            "user_name": who.name,
            "role": who.role,
            "is_parent": who.role == "parent",
            "brady_source": brady.SOURCE_NOTE,
            "nav_current": key,
        }

    @app.get("/patient/{key}", response_class=HTMLResponse)
    def detail(request: Request, key: str):
        _known(key)
        conn = conn_factory()
        try:
            ctx = _detail_ctx(request, conn, key)
        finally:
            conn.close()
        return templates.TemplateResponse(request, "detail.html", ctx)

    def _summary_response(request: Request, key: str, notice: str = ""):
        conn = conn_factory()
        try:
            ctx = _detail_ctx(request, conn, key)
        finally:
            conn.close()
        ctx["summary_notice"] = notice
        return templates.TemplateResponse(request, "_summary.html", ctx)

    @app.post("/patient/{key}/summary", response_class=HTMLResponse)
    def regenerate_summary(request: Request, key: str):
        who: Identity = request.state.identity
        require_parent(who)
        _known(key)
        runner_k = summary_runners[key]
        result = runner_k.start(who)
        if request.headers.get("HX-Request") != "true":
            return RedirectResponse(f"/patient/{key}#summary", status_code=303)
        notice = ""
        if result == "cooldown":
            at = runner_k.status().next_allowed_at
            when = f"{at.astimezone(ZoneInfo(cfg.timezone)):%-I:%M %p}" if at else "soon"
            notice = f"A summary was just written. Try again at {when}."
        return _summary_response(request, key, notice)

    @app.get("/patient/{key}/summary/status", response_class=HTMLResponse)
    def summary_status(request: Request, key: str):
        _known(key)
        return _summary_response(request, key)

    @app.get("/patient/{key}/note/{doc_id}", response_class=HTMLResponse)
    def note_page(request: Request, key: str, doc_id: str):
        _known(key)
        conn = conn_factory()
        try:
            note = build_note(conn, key, doc_id, cfg.timezone)
            label = next(p.label for p in cfg.patients if p.key == key)
            status = build_status(conn, cfg, clock())
        finally:
            conn.close()
        if note is None:
            raise HTTPException(status_code=404, detail="Not found")
        return templates.TemplateResponse(
            request,
            "_note.html",
            {
                "note": note,
                "key": key,
                "patient_label": label,
                "user_name": request.state.identity.name,
                "is_parent": request.state.identity.role == "parent",
                "status": status,
                "nav_current": key,
                "nav_note": True,
            },
        )

    @app.post("/patient/{key}/followup/{dedupe_key}/review", response_class=HTMLResponse)
    def review(request: Request, key: str, dedupe_key: str):
        who: Identity = request.state.identity
        require_parent(who)
        _known(key)
        conn = conn_factory()
        try:
            now = clock()
            items = followups.visible(followups.compute(conn, key, cfg.timezone, now), now)
            if not any(i.dedupe_key == dedupe_key for i in items):
                raise HTTPException(status_code=404, detail="Not found")
            followups.mark_reviewed(conn, dedupe_key, key, who.name, now)
            if request.headers.get("HX-Request") != "true":
                return RedirectResponse(f"/patient/{key}#followups", status_code=303)
            ctx = _detail_ctx(request, conn, key)
            ctx["fu_open"] = True  # keep the list open after a review
        finally:
            conn.close()
        return templates.TemplateResponse(request, "_followups.html", ctx)

    def _status_response(request: Request, notice: str = ""):
        who: Identity = request.state.identity
        conn = conn_factory()
        try:
            status = build_status(conn, cfg, clock())
        finally:
            conn.close()
        return templates.TemplateResponse(
            request,
            "_status.html",
            {
                "status": status,
                "is_parent": who.role == "parent",
                "refresh_notice": notice,
            },
        )

    @app.post("/refresh", response_class=HTMLResponse)
    def refresh(request: Request):
        who: Identity = request.state.identity
        require_parent(who)
        result = runner.start(who)
        notice = ""
        if result == "cooldown":
            at = runner.status().next_allowed_at
            when = f"{at.astimezone(ZoneInfo(cfg.timezone)):%-I:%M %p}" if at else "soon"
            notice = f"Refreshed a moment ago. Try again at {when}."
        return _status_response(request, notice)

    @app.get("/refresh/status", response_class=HTMLResponse)
    def refresh_status(request: Request):
        response = _status_response(request)
        if request.headers.get("HX-Request") == "true" and runner.status().state != "running":
            response.headers["HX-Refresh"] = "true"  # polling ended: reload the cards
        return response

    return app
