"""Alembic environment.

Migrations run through hygienebot.datahome.migrate, which passes in an open
connection. There is no ini file and no database address in this repository.
"""

from __future__ import annotations

from alembic import context

from hygienebot.datahome.models import Base

config = context.config
target_metadata = Base.metadata


def run_migrations() -> None:
    connection = config.attributes.get("connection")
    if connection is None:
        raise RuntimeError("Run migrations through hygienebot.datahome.migrate.upgrade().")
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


run_migrations()
