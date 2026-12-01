from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import StatementError

from hygienebot.clock import FixedClock
from hygienebot.datahome import DataHome, migrate
from hygienebot.datahome.db import create_db_engine, create_session_factory, transaction
from hygienebot.datahome.models import Base, EventRow
from hygienebot.datahome.snapshots import snapshot


@pytest.fixture
def home(tmp_path: Path) -> DataHome:
    home = DataHome(tmp_path / "data")
    home.ensure()
    return home


def test_data_home_layout(home: DataHome) -> None:
    assert home.db_path.parent == home.root
    assert home.key_path.parent == home.root
    assert home.snapshots_dir.is_dir()


def test_engine_uses_write_ahead_logging_and_foreign_keys(home: DataHome) -> None:
    engine = create_db_engine(home.db_path)
    try:
        with engine.connect() as connection:
            assert connection.execute(text("PRAGMA journal_mode")).scalar() == "wal"
            assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1
    finally:
        engine.dispose()


def test_first_run_creates_every_table_without_a_snapshot(
    home: DataHome, clock: FixedClock
) -> None:
    engine = create_db_engine(home.db_path)
    try:
        result = migrate.upgrade(home, engine, clock)

        assert result.previous is None
        assert result.current == migrate.head_revision()
        assert result.changed
        assert result.snapshot_path is None
        assert {"meta", "connections", "secrets", "events"} <= set(
            inspect(engine).get_table_names()
        )
    finally:
        engine.dispose()


def test_a_second_run_changes_nothing(home: DataHome, clock: FixedClock) -> None:
    engine = create_db_engine(home.db_path)
    try:
        migrate.upgrade(home, engine, clock)
        again = migrate.upgrade(home, engine, clock)

        assert not again.changed
        assert again.snapshot_path is None
        assert list(home.snapshots_dir.iterdir()) == []
    finally:
        engine.dispose()


def test_an_existing_database_is_snapshotted_before_it_is_migrated(
    home: DataHome, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_db_engine(home.db_path)
    try:
        migrate.upgrade(home, engine, clock)
        sessions = create_session_factory(engine)
        with transaction(sessions) as session:
            session.add(
                EventRow(at=clock.now(), actor="test", kind="marker", subject=None, data={})
            )

        # Pretend a newer release ships one more revision.
        current = migrate.head_revision()
        monkeypatch.setattr(migrate, "head_revision", lambda: "9999")
        result = migrate.upgrade(home, engine, clock)

        assert result.previous == current
        assert result.snapshot_path is not None
        assert result.snapshot_path.parent == home.snapshots_dir
        assert "before-9999" in result.snapshot_path.name
        with closing(sqlite3.connect(result.snapshot_path)) as copy:
            assert copy.execute("SELECT kind FROM events").fetchall() == [("marker",)]
    finally:
        engine.dispose()


def test_migrations_match_the_models(home: DataHome, clock: FixedClock) -> None:
    """A model change without a migration would break upgrades. Catch it here."""
    engine = create_db_engine(home.db_path)
    try:
        migrate.upgrade(home, engine, clock)
        with engine.connect() as connection:
            differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)
        assert differences == []
    finally:
        engine.dispose()


def test_datetimes_come_back_in_utc_and_naive_ones_are_refused(
    home: DataHome, clock: FixedClock
) -> None:
    engine = create_db_engine(home.db_path)
    try:
        migrate.upgrade(home, engine, clock)
        sessions = create_session_factory(engine)
        plus_two = datetime(2026, 3, 1, 12, 0, tzinfo=timezone(timedelta(hours=2)))
        with transaction(sessions) as session:
            session.add(EventRow(at=plus_two, actor="test", kind="tz", subject=None, data={}))
        with sessions() as session:
            stored = session.scalars(select(EventRow.at)).one()
        assert stored == datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
        assert stored.tzinfo is UTC

        naive = datetime(2026, 3, 1, 12, 0)  # noqa: DTZ001 - the naive value is the point
        with (
            pytest.raises(StatementError, match="naive datetime"),
            transaction(sessions) as session,
        ):
            session.add(EventRow(at=naive, actor="test", kind="tz", subject=None, data={}))
    finally:
        engine.dispose()


def test_snapshot_is_a_complete_copy(home: DataHome, clock: FixedClock) -> None:
    engine = create_db_engine(home.db_path)
    try:
        migrate.upgrade(home, engine, clock)
        copy_path = snapshot(home.db_path, home.snapshots_dir, "Manual Check!", clock.now())
    finally:
        engine.dispose()

    assert copy_path.name == "hygienebot-20260105T090000Z-manual-check.sqlite3"
    with closing(sqlite3.connect(copy_path)) as copy:
        tables = {row[0] for row in copy.execute("SELECT name FROM sqlite_master")}
    assert {"meta", "connections", "secrets", "events"} <= tables
