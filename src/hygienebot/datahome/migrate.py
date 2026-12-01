"""Bring the database to the current schema.

Migrations run automatically at start-up. When an existing database needs a
migration, a snapshot is taken first, so an upgrade can always be undone.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine

from hygienebot.clock import Clock
from hygienebot.datahome.paths import DataHome
from hygienebot.datahome.snapshots import snapshot

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


@dataclass(frozen=True)
class MigrationResult:
    previous: str | None
    current: str
    snapshot_path: Path | None

    @property
    def changed(self) -> bool:
        return self.previous != self.current


def _config(connection: Connection | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", MIGRATIONS_DIR.as_posix().replace("%", "%%"))
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def head_revision() -> str:
    head = ScriptDirectory.from_config(_config()).get_current_head()
    if head is None:
        raise RuntimeError("No migrations found.")
    return head


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def upgrade(home: DataHome, engine: Engine, clock: Clock) -> MigrationResult:
    """Migrate to the newest schema, snapshotting an existing database first."""
    previous = current_revision(engine)
    head = head_revision()
    snapshot_path: Path | None = None
    if previous is not None and previous != head:
        snapshot_path = snapshot(home.db_path, home.snapshots_dir, f"before-{head}", clock.now())
    if previous != head:
        with engine.begin() as connection:
            command.upgrade(_config(connection), "head")
    return MigrationResult(previous=previous, current=head, snapshot_path=snapshot_path)
