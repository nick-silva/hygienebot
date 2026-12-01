"""The web shell.

Pages are rendered on the server. Every response carries strict security
headers, the Host header is checked against an allow-list, and a form post from
another origin is refused.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from hygienebot import __version__
from hygienebot.connectors.base import HealthStatus
from hygienebot.connectors.registry import UnknownConnectorError
from hygienebot.runtime import Runtime

WEB_DIR = Path(__file__).resolve().parent

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}

STATUS_LABELS = {
    HealthStatus.OK: "Working",
    HealthStatus.FAILING: "Needs attention",
    HealthStatus.NOT_CONFIGURED: "Not connected",
}


def format_when(value: datetime | None) -> str:
    return "never" if value is None else value.strftime("%Y-%m-%d %H:%M UTC")


def _require_same_origin(request: Request) -> None:
    """Refuse a form post that another site sent on the visitor's behalf."""
    origin = request.headers.get("origin")
    if origin is None:
        return
    if urlsplit(origin).netloc != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail="This form was sent from another site.")


def create_app(runtime: Runtime, *, allowed_hosts: Sequence[str] | None = None) -> FastAPI:
    app = FastAPI(title="Hygiene Bot", docs_url=None, redoc_url=None, openapi_url=None)
    hosts = (
        list(allowed_hosts)
        if allowed_hosts is not None
        else sorted({"127.0.0.1", "localhost", runtime.settings.host})
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    templates = Jinja2Templates(directory=WEB_DIR / "templates")
    templates.env.filters["when"] = format_when

    @app.middleware("http")
    async def add_security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if not request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    def context(page: str, **extra: object) -> dict[str, object]:
        return {"page": page, "demo": runtime.demo is not None, "version": __version__, **extra}

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        healthy = runtime.connections.all_required_ok()
        return JSONResponse(
            {
                "status": "ok" if healthy else "degraded",
                "version": __version__,
                "demo": runtime.demo is not None,
            }
        )

    @app.get("/")
    async def home() -> RedirectResponse:
        return RedirectResponse("/connections", status_code=303)

    @app.get("/connections", response_class=HTMLResponse)
    async def connections(request: Request) -> Response:
        views = runtime.connections.views()
        required = [view for view in views if view.required]
        working = [view for view in required if view.status is HealthStatus.OK]
        return templates.TemplateResponse(
            request,
            "connections.html",
            context(
                "connections",
                connections=views,
                labels=STATUS_LABELS,
                required_total=len(required),
                required_working=len(working),
            ),
        )

    @app.post("/connections/{kind}/test")
    async def test_connection(kind: str, request: Request) -> RedirectResponse:
        _require_same_origin(request)
        try:
            await runtime.connections.check(kind, actor="web")
        except UnknownConnectorError:
            raise HTTPException(status_code=404, detail="No such connection.") from None
        return RedirectResponse("/connections", status_code=303)

    @app.get("/demo", response_class=HTMLResponse)
    async def demo(request: Request) -> Response:
        state = runtime.demo
        if state is None:
            raise HTTPException(status_code=404, detail="Demo mode is not running.")
        scenario = state.scenario
        names = {member.id: member.name for member in scenario.team.members}
        return templates.TemplateResponse(
            request,
            "demo.html",
            context(
                "demo",
                scenario=scenario,
                names=names,
                issues=sorted(state.tracker.issues.values(), key=lambda issue: issue.key),
                messages=state.chat.channel_messages,
                outbox=state.chat.outbox,
            ),
        )

    return app
