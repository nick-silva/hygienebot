"""The web shell.

Pages are rendered on the server. Every response carries strict security
headers, the Host header is checked against an allow-list, and a form post from
another origin is refused.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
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
from hygienebot.services.activity import MOST_ROWS, Activity, Step
from hygienebot.services.proposals import ProposalState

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


# What each state is called on the Activity page, and the colour of its label.
OUTCOMES: dict[ProposalState, tuple[str, str]] = {
    ProposalState.PENDING: ("Not sent yet", "not_configured"),
    ProposalState.SENT: ("Waiting for an answer", "not_configured"),
    ProposalState.ACCEPTED: ("Accepted, being applied", "not_configured"),
    ProposalState.APPLIED: ("Applied", "ok"),
    ProposalState.REJECTED: ("Rejected", "failing"),
    ProposalState.RESOLVED: ("Resolved by itself", "ok"),
    ProposalState.FAILED: ("Failed", "failing"),
    ProposalState.EXPIRED: ("No answer", "not_configured"),
    ProposalState.MUTED: ("Muted", "not_configured"),
    ProposalState.UNSENT: ("Could not be sent", "failing"),
    ProposalState.SHADOW: ("Shadow mode: nobody was asked", "not_configured"),
}
STEPS: dict[ProposalState, str] = {
    ProposalState.PENDING: "Found",
    ProposalState.SENT: "Asked by direct message",
    ProposalState.ACCEPTED: "Accepted",
    ProposalState.APPLIED: "Changed in the tracker",
    ProposalState.REJECTED: "Rejected",
    ProposalState.RESOLVED: "Found already changed in the tracker, so nothing was done",
    ProposalState.FAILED: "The tracker refused the change",
    ProposalState.EXPIRED: "Closed for want of an answer",
    ProposalState.MUTED: "Muted",
    ProposalState.UNSENT: "Given up, because it could not be sent",
}
WAITING = frozenset({ProposalState.PENDING, ProposalState.SENT, ProposalState.ACCEPTED})
THE_BOT = frozenset({"bot", "detector"})


@dataclass(frozen=True)
class StepView:
    at: datetime
    what: str
    who: str


@dataclass(frozen=True)
class ActivityView:
    """One proposal as the Activity page shows it."""

    id: int
    found_at: datetime
    issue: str
    summary: str
    from_value: str
    to_value: str
    asked: str
    outcome: str
    tone: str
    answered_after: str
    said_by: str
    source: str
    evidence: str
    note: str
    note_label: str
    steps: tuple[StepView, ...]


def format_when(value: datetime | None) -> str:
    return "never" if value is None else value.strftime("%Y-%m-%d %H:%M UTC")


def format_wait(length: timedelta | None) -> str:
    """How long a question waited, in the largest unit that fits."""
    if length is None:
        return ""
    seconds = int(length.total_seconds())
    if seconds < 60:
        return "under a minute"
    # Rounded down, so days are used only from two days on: 47 hours is not "1 day".
    if seconds >= 2 * 86400:
        return f"{seconds // 86400} days"
    size, unit = (3600, "hour") if seconds >= 3600 else (60, "minute")
    count = seconds // size
    return f"{count} {unit}{'' if count == 1 else 's'}"


def activity_view(activity: Activity, name_of: Callable[[str], str | None]) -> ActivityView:
    """A proposal and its history in the words the page uses, with people by name."""

    def person(chat_id: str) -> str:
        return name_of(chat_id) or chat_id

    def step(move: Step) -> StepView:
        what = STEPS[move.to]
        if move.before is ProposalState.MUTED:
            what = "Unmuted"
        return StepView(move.at, what, "" if move.actor in THE_BOT else person(move.actor))

    stored = activity.stored
    p = stored.proposal
    outcome, tone = OUTCOMES[stored.state]
    source = ""
    if p.follows:
        source = "From the note they wrote when they rejected an earlier suggestion."
    elif p.noted_by:
        taker = name_of(p.noted_by)
        source = f"From standup notes sent by {taker}." if taker else "From standup notes."
    return ActivityView(
        id=stored.id,
        found_at=activity.found_at,
        issue=p.issue,
        summary=stored.summary or "",
        from_value=p.from_value,
        to_value=p.to_value,
        asked=person(p.to),
        outcome=outcome,
        tone=tone,
        answered_after=format_wait(activity.answered_after),
        said_by=person(p.speaker or p.to),
        source=source,
        evidence=p.evidence,
        note=stored.note or "",
        note_label="Their note" if stored.state is ProposalState.REJECTED else "Note",
        steps=tuple(step(move) for move in activity.steps),
    )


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

    @app.get("/activity", response_class=HTMLResponse)
    async def activity(request: Request) -> Response:
        team = runtime.team.get()
        state = runtime.demo
        names = {member.id: member.name for member in state.scenario.team.members} if state else {}

        def name_of(chat_id: str) -> str | None:
            return (team.name_of(chat_id) if team else None) or names.get(chat_id)

        found = runtime.activity.recent()
        rows = [activity_view(one, name_of) for one in found]
        states = [one.stored.state for one in found]
        applied = states.count(ProposalState.APPLIED)
        rejected = states.count(ProposalState.REJECTED)
        waiting = sum(1 for state_ in states if state_ in WAITING)
        counts = {
            "applied": applied,
            "rejected": rejected,
            "open": waiting,
            "other": len(states) - applied - rejected - waiting,
        }
        return templates.TemplateResponse(
            request,
            "activity.html",
            context("activity", rows=rows, counts=counts, capped=len(rows) >= MOST_ROWS),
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
