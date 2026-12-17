"""FastAPI app skeleton: identity middleware and stub routes."""

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from nicu.config import Config
from nicu.derive import brady, followups
from nicu.web.auth import Identity, require_parent, resolve_identity
from nicu.web.charts import bar_strip, line_chart, sparkline
from nicu.web.views import (
    NEVER,
    OverviewVM,
    build_detail,
    build_note,
    build_overview,
)

OPEN_PATHS = frozenset({"/healthz"})
FORBIDDEN_BODY = "Not allowed."  # generic: no email, name or config value


WEB_DIR = Path(__file__).parent


def intake_strip(series) -> str:
    """Per-day intake bars (last 7 days with a total) as an SVG string."""
    days = [(d.strftime("%a"), round(ml), f"{ml:g} mL") for d, ml in series[-7:]]
    return bar_strip(days)


def utcnow() -> datetime:
    return datetime.now(UTC)


def create_app(
    cfg: Config,
    *,
    conn_factory: Callable[[], sqlite3.Connection],
    clock: Callable[[], datetime] = utcnow,
    deployed: bool = False,
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg = cfg
    app.state.conn_factory = conn_factory
    app.state.clock = clock
    templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))  # autoescape on
    templates.env.globals.update(
        sparkline=sparkline,
        bar_strip=bar_strip,
        line_chart=line_chart,
        intake_strip=intake_strip,
    )
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    @app.middleware("http")
    async def identity_middleware(request: Request, call_next):
        identity = resolve_identity(request.headers, cfg.web, deployed)
        request.state.identity = identity
        if identity is None and request.url.path not in OPEN_PATHS:
            return PlainTextResponse(FORBIDDEN_BODY, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        return PlainTextResponse("Server error.", status_code=500)  # never echo details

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
            "user_name": who.name,
            "role": who.role,
            "is_parent": who.role == "parent",
            "brady_source": brady.SOURCE_NOTE,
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

    @app.get("/patient/{key}/note/{doc_id}", response_class=HTMLResponse)
    def note_page(request: Request, key: str, doc_id: str):
        _known(key)
        conn = conn_factory()
        try:
            note = build_note(conn, key, doc_id, cfg.timezone)
        finally:
            conn.close()
        if note is None:
            raise HTTPException(status_code=404, detail="Not found")
        return templates.TemplateResponse(
            request,
            "_note.html",
            {"note": note, "key": key, "user_name": request.state.identity.name},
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
        finally:
            conn.close()
        return templates.TemplateResponse(request, "_followups.html", ctx)

    @app.post("/refresh")
    def refresh(request: Request):
        require_parent(request.state.identity)
        return JSONResponse({"status": "stub"})

    return app
