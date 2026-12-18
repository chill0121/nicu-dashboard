"""FastAPI app skeleton: identity middleware and stub routes."""

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from nicu.config import Config
from nicu.derive import brady, followups
from nicu.web.auth import Identity, require_parent, resolve_identity
from nicu.web.charts import (
    bar_strip,
    day_marks,
    fmt_num,
    idfs_strip,
    line_chart,
    paired_line_chart,
    paired_rows,
    paired_scale_start,
    sparkline,
)
from nicu.web.refresh import (
    EXIT_LOCKED,
    RefreshRunner,
    default_run,
    default_summary_run,
)
from nicu.web.views import (
    NEVER,
    SHOW_DRIVE_WEATHER,
    OverviewVM,
    build_detail,
    build_note,
    build_overview,
    build_status,
    nav_twins,
    twin_slot,
)

OPEN_PATHS = frozenset({"/healthz"})
FORBIDDEN_BODY = "Not allowed."  # generic: no email, name or config value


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


def _harden(response):
    for k, v in SECURITY_HEADERS.items():
        response.headers[k] = v
    return response


def intake_strip(marks) -> str:
    """Labelled per-day intake marks (label, mL, "count", title) as an SVG string."""
    return day_marks(list(marks))


BRADY_LEGEND = (
    "Last 7 days, oldest first. Bar: count. Hollow 0 is none reported. Dashed ? means the notes do not say."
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
) -> FastAPI:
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
        bar_strip=bar_strip,
        idfs_strip=idfs_strip,
        day_marks=day_marks,
        line_chart=line_chart,
        paired_line_chart=paired_line_chart,
        paired_rows=paired_rows,
        paired_scale_start=paired_scale_start,
        intake_strip=intake_strip,
        fmt_num=fmt_num,
        nav_twins=lambda: nav_twins(cfg),
        twin_slot=lambda key: twin_slot(cfg, key),
        brady_legend=BRADY_LEGEND,
        show_drive_weather=SHOW_DRIVE_WEATHER,
        refresh_info=lambda: _refresh_info(runner.status()),
        summary_info=lambda key: _refresh_info(summary_runners[key].status()),
    )
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    @app.middleware("http")
    async def identity_middleware(request: Request, call_next):
        identity = resolve_identity(request.headers, cfg.web, deployed)
        request.state.identity = identity
        if identity is None and request.url.path not in OPEN_PATHS:
            return _harden(PlainTextResponse(FORBIDDEN_BODY, status_code=403))
        if request.method not in SAFE_METHODS and not same_origin_ok(
            request.headers, allow_headerless_posts
        ):
            return _harden(PlainTextResponse(FORBIDDEN_BODY, status_code=403))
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
