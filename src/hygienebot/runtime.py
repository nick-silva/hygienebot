"""Everything one running bot needs, opened in the right order."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from hygienebot.clock import Clock, SystemClock
from hygienebot.config import Settings, check_data_dir
from hygienebot.connectors.base import Connector
from hygienebot.connectors.factory import Saved, build_connectors
from hygienebot.connectors.registry import ConnectorRegistry, default_registry
from hygienebot.datahome.db import create_db_engine, create_session_factory
from hygienebot.datahome.migrate import MigrationResult, upgrade
from hygienebot.datahome.paths import DataHome
from hygienebot.datahome.secrets import SecretStore, load_or_create_key
from hygienebot.services.activity import ActivityService
from hygienebot.services.capture import CaptureService
from hygienebot.services.connections import ConnectionService
from hygienebot.services.messages import MessageService
from hygienebot.services.mutes import MuteService
from hygienebot.services.proposals import ProposalService
from hygienebot.services.team import TeamService

if TYPE_CHECKING:
    from hygienebot.demo import DemoState


@dataclass
class Runtime:
    settings: Settings
    home: DataHome
    engine: Engine
    sessions: sessionmaker[Session]
    clock: Clock
    secrets: SecretStore
    key_source: str
    registry: ConnectorRegistry
    connections: ConnectionService
    messages: MessageService
    proposals: ProposalService
    mutes: MuteService
    activity: ActivityService
    capture: CaptureService
    team: TeamService
    migration: MigrationResult
    connectors: dict[str, Connector] = field(default_factory=dict)
    demo: DemoState | None = None

    def close(self) -> None:
        """Release the database file. Needed before a temporary data directory is removed."""
        self.engine.dispose()


def open_runtime(
    settings: Settings,
    *,
    clock: Clock | None = None,
    connectors: Mapping[str, Connector] | None = None,
    registry: ConnectorRegistry | None = None,
    env: Mapping[str, str] | None = None,
) -> Runtime:
    """Create the data home if needed, migrate it, and wire the services together.

    Pass `connectors` to supply them directly, as demo mode does with its
    stand-ins. Otherwise they are built from what `hygienebot connect` saved,
    with the environment's settings and secrets on top.
    """
    check_data_dir(settings.data_dir)
    clock = clock or SystemClock()
    registry = registry or default_registry()
    live: dict[str, Connector] = {} if connectors is None else dict(connectors)

    home = DataHome(settings.data_dir)
    home.ensure()
    engine = create_db_engine(home.db_path)
    try:
        migration = upgrade(home, engine, clock)
        cipher, key_source = load_or_create_key(home, settings.secret_key)
        sessions = create_session_factory(engine)
        secrets = SecretStore(sessions, cipher, clock)
        connections = ConnectionService(sessions, registry, live.get, clock)
        connections.ensure_rows()
        messages = MessageService(sessions, clock)
        proposals = ProposalService(sessions, clock)
        mutes = MuteService(sessions, clock)
        capture = CaptureService(sessions, clock)
        team = TeamService(sessions, clock)
        if connectors is None:
            saved = Saved(settings=connections.settings, secret=secrets.get)
            live.update(build_connectors(registry, os.environ if env is None else env, saved))
    except BaseException:
        engine.dispose()
        raise

    return Runtime(
        settings=settings,
        home=home,
        engine=engine,
        sessions=sessions,
        clock=clock,
        secrets=secrets,
        key_source=key_source,
        registry=registry,
        connections=connections,
        messages=messages,
        proposals=proposals,
        mutes=mutes,
        activity=ActivityService(sessions),
        capture=capture,
        team=team,
        migration=migration,
        connectors=live,
    )
