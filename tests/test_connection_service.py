from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from hygienebot.clock import FixedClock
from hygienebot.connectors import Connector, Health, HealthStatus, default_registry
from hygienebot.datahome import DataHome, migrate
from hygienebot.datahome.db import create_db_engine, create_session_factory
from hygienebot.datahome.models import ConnectionRow, EventRow
from hygienebot.fakes import FakeChat, FakeModel, FakeTracker
from hygienebot.ports import ChatMember
from hygienebot.services.connections import NOT_CONNECTED, ConnectionService
from tests.samples import RANDOM_SECRET

pytestmark = pytest.mark.anyio


class Exploding:
    async def check(self) -> Health:
        raise RuntimeError(f"remote said: bad credentials {RANDOM_SECRET}")


class World:
    def __init__(self, tmp_path: Path, clock: FixedClock) -> None:
        self.clock = clock
        self.chat = FakeChat("Example Workspace", [ChatMember("you", "You")])
        self.connectors: dict[str, Connector] = {
            "slack": self.chat,
            "jira": FakeTracker(),
            "llm": FakeModel(),
        }
        home = DataHome(tmp_path / "data")
        home.ensure()
        self.engine = create_db_engine(home.db_path)
        migrate.upgrade(home, self.engine, clock)
        self.sessions = create_session_factory(self.engine)
        self.service = ConnectionService(
            self.sessions, default_registry(), lambda kind: self.connectors.get(kind), clock
        )
        self.service.ensure_rows()

    def count(self, model: type[ConnectionRow] | type[EventRow]) -> int:
        with self.sessions() as session:
            return session.scalar(select(func.count()).select_from(model)) or 0


@pytest.fixture
def world(tmp_path: Path, clock: FixedClock) -> Iterator[World]:
    world = World(tmp_path, clock)
    try:
        yield world
    finally:
        world.engine.dispose()


def test_every_known_connector_gets_a_row_once(world: World) -> None:
    world.service.ensure_rows()

    assert world.count(ConnectionRow) == 3
    views = world.service.views()
    assert [view.kind for view in views] == ["slack", "jira", "llm"]
    assert all(view.status is HealthStatus.NOT_CONFIGURED for view in views)
    assert all(view.summary == NOT_CONNECTED for view in views)
    assert all(view.last_checked_at is None for view in views)


async def test_a_check_records_its_result_and_an_event(world: World) -> None:
    view = await world.service.check("slack", actor="test")

    assert view.status is HealthStatus.OK
    assert view.last_checked_at == world.clock.now()
    assert view.last_ok_at == world.clock.now()
    assert world.service.get("slack") == view
    with world.sessions() as session:
        event = session.scalars(select(EventRow)).one()
    assert (event.actor, event.kind, event.subject) == ("test", "connection.checked", "slack")
    assert event.data["status"] == "ok"


async def test_last_success_survives_a_later_failure(world: World) -> None:
    first = await world.service.check("slack")
    world.clock.advance(timedelta(hours=1))
    world.chat.missing_scopes = ("im:write",)

    second = await world.service.check("slack")

    assert second.status is HealthStatus.FAILING
    assert second.fix is not None
    assert first.last_ok_at is not None
    assert second.last_ok_at == first.last_ok_at
    assert second.last_checked_at == first.last_ok_at + timedelta(hours=1)
    assert world.count(EventRow) == 2


async def test_a_missing_connection_says_what_it_would_unlock(world: World) -> None:
    del world.connectors["jira"]

    view = await world.service.check("jira")

    assert view.status is HealthStatus.NOT_CONFIGURED
    assert view.fix is not None
    assert "Connect Jira Cloud" in view.fix
    assert world.service.all_required_ok() is False


async def test_a_crashing_check_fails_safely_without_repeating_the_error(world: World) -> None:
    world.connectors["llm"] = Exploding()

    view = await world.service.check("llm")

    assert view.status is HealthStatus.FAILING
    assert "RuntimeError" in view.summary
    assert RANDOM_SECRET not in view.summary
    assert RANDOM_SECRET not in (view.fix or "")
    with world.sessions() as session:
        stored = session.scalars(select(EventRow)).one()
    assert RANDOM_SECRET not in str(stored.data)


async def test_all_required_ok_only_when_every_required_connection_works(world: World) -> None:
    assert world.service.all_required_ok() is False

    views = await world.service.check_all(actor="test")

    assert [view.status for view in views] == [HealthStatus.OK] * 3
    assert world.service.all_required_ok() is True
