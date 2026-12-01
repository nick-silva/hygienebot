"""Connections: what is configured, and whether each one works right now."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hygienebot.clock import Clock
from hygienebot.connectors.base import Connector, ConnectorSpec, Health, HealthStatus
from hygienebot.connectors.registry import ConnectorRegistry
from hygienebot.datahome.db import transaction
from hygienebot.datahome.models import ConnectionRow, EventRow

logger = logging.getLogger(__name__)

ConnectorLookup = Callable[[str], Connector | None]
"""Returns the live connector for a kind, or None when it is not set up."""

NOT_CONNECTED = "Not connected yet."
SAVED_NOT_CHECKED = "Saved, and not checked yet."


@dataclass(frozen=True)
class ConnectionView:
    """One row of the Connections page."""

    kind: str
    title: str
    required: bool
    status: HealthStatus
    summary: str
    fix: str | None
    unlocks: str
    last_checked_at: datetime | None
    last_ok_at: datetime | None


class ConnectionService:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        registry: ConnectorRegistry,
        connectors: ConnectorLookup,
        clock: Clock,
    ) -> None:
        self._sessions = sessions
        self._registry = registry
        self._connectors = connectors
        self._clock = clock

    def ensure_rows(self) -> None:
        """Make sure every known connector has a row, so the page can show what is missing."""
        now = self._clock.now()
        with transaction(self._sessions) as session:
            existing = set(session.scalars(select(ConnectionRow.kind)))
            for spec in self._registry.specs():
                if spec.kind not in existing:
                    session.add(
                        ConnectionRow(
                            kind=spec.kind,
                            title=spec.title,
                            required=spec.required,
                            config={},
                            status=HealthStatus.NOT_CONFIGURED.value,
                            summary=NOT_CONNECTED,
                            fix=None,
                            created_at=now,
                            updated_at=now,
                        )
                    )

    def views(self) -> list[ConnectionView]:
        with self._sessions() as session:
            rows = {row.kind: row for row in session.scalars(select(ConnectionRow))}
            return [
                self._view(spec, rows[spec.kind])
                for spec in self._registry.specs()
                if spec.kind in rows
            ]

    def get(self, kind: str) -> ConnectionView:
        spec = self._registry.get(kind)
        with self._sessions() as session:
            row = session.scalars(select(ConnectionRow).where(ConnectionRow.kind == kind)).one()
            return self._view(spec, row)

    def settings(self, kind: str) -> dict[str, Any]:
        """The settings saved for one connection. Secrets are not among them."""
        self._registry.get(kind)
        with self._sessions() as session:
            row = session.scalars(select(ConnectionRow).where(ConnectionRow.kind == kind)).one()
            return dict(row.config)

    def save_settings(
        self,
        kind: str,
        settings: Mapping[str, Any],
        secret_names: Sequence[str],
        *,
        actor: str,
    ) -> None:
        """Save one connection's settings. The history records names, never values."""
        self._registry.get(kind)
        now = self._clock.now()
        with transaction(self._sessions) as session:
            row = session.scalars(select(ConnectionRow).where(ConnectionRow.kind == kind)).one()
            row.config = dict(settings)
            row.status = HealthStatus.NOT_CONFIGURED.value
            row.summary = SAVED_NOT_CHECKED
            row.fix = None
            row.updated_at = now
            session.add(
                EventRow(
                    at=now,
                    actor=actor,
                    kind="connection.saved",
                    subject=kind,
                    data={"settings": sorted(settings), "secrets": sorted(secret_names)},
                )
            )

    def forget(self, kind: str, *, actor: str) -> None:
        """Remove one connection's saved settings."""
        self._registry.get(kind)
        now = self._clock.now()
        with transaction(self._sessions) as session:
            row = session.scalars(select(ConnectionRow).where(ConnectionRow.kind == kind)).one()
            row.config = {}
            row.status = HealthStatus.NOT_CONFIGURED.value
            row.summary = NOT_CONNECTED
            row.fix = None
            row.updated_at = now
            session.add(
                EventRow(at=now, actor=actor, kind="connection.removed", subject=kind, data={})
            )

    async def check(self, kind: str, *, actor: str = "system") -> ConnectionView:
        """Run one health check, record the result, and return the updated row."""
        spec = self._registry.get(kind)
        health = await self._run_check(spec)
        now = self._clock.now()
        with transaction(self._sessions) as session:
            row = session.scalars(select(ConnectionRow).where(ConnectionRow.kind == kind)).one()
            row.status = health.status.value
            row.summary = health.summary
            row.fix = health.fix
            row.last_checked_at = now
            row.updated_at = now
            if health.status is HealthStatus.OK:
                row.last_ok_at = now
            session.add(
                EventRow(
                    at=now,
                    actor=actor,
                    kind="connection.checked",
                    subject=kind,
                    data={"status": health.status.value, "summary": health.summary},
                )
            )
            session.flush()
            return self._view(spec, row)

    async def check_all(self, *, actor: str = "system") -> list[ConnectionView]:
        return [await self.check(spec.kind, actor=actor) for spec in self._registry.specs()]

    def all_required_ok(self) -> bool:
        return all(view.status is HealthStatus.OK for view in self.views() if view.required)

    async def _run_check(self, spec: ConnectorSpec) -> Health:
        connector = self._connectors(spec.kind)
        if connector is None:
            return Health.not_configured(
                NOT_CONNECTED, f"Connect {spec.title} to unlock: {spec.unlocks}"
            )
        try:
            return await connector.check()
        except Exception as error:
            # A health check must never take the bot down. Log the detail (redacted
            # by the log formatter) and show a plain summary without the message,
            # which could quote something sensitive from the remote system.
            logger.exception("Health check for %s raised an error", spec.kind)
            return Health.failing(
                f"The {spec.title} check stopped with an unexpected error "
                f"({type(error).__name__}).",
                "Run `hygienebot doctor` and look at the log for the full error.",
            )

    @staticmethod
    def _view(spec: ConnectorSpec, row: ConnectionRow) -> ConnectionView:
        return ConnectionView(
            kind=row.kind,
            title=row.title,
            required=row.required,
            status=HealthStatus(row.status),
            summary=row.summary or "",
            fix=row.fix,
            unlocks=spec.unlocks,
            last_checked_at=row.last_checked_at,
            last_ok_at=row.last_ok_at,
        )
