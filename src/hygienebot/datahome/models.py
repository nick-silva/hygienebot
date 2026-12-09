"""Tables for the first milestone.

Operational state is typed rows. History is append-only: `events` records every
change with who made it and when, which later gives undo, audit and insights.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class UtcDateTime(TypeDecorator[datetime]):
    """Stores UTC and always returns timezone-aware values.

    SQLite has no timezone type, so naive values would come back ambiguous.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Refusing to store a naive datetime; pass a timezone-aware one.")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    pass


class MetaRow(Base):
    """Small facts about the install itself."""

    __tablename__ = "meta"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


class ConnectionRow(Base):
    """One configured connection to an outside system, and its last health check."""

    __tablename__ = "connections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    required: Mapped[bool] = mapped_column(Boolean, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    fix: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    last_ok_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)


class SecretRow(Base):
    """An encrypted secret. The key that decrypts it is never in this file."""

    __tablename__ = "secrets"

    name: Mapped[str] = mapped_column(String(120), primary_key=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)


class EventRow(Base):
    """Append-only history: what happened, to what, by whom, and when."""

    __tablename__ = "events"
    __table_args__ = (Index("ix_events_at", "at"), Index("ix_events_kind", "kind"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    actor: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    subject: Mapped[str | None] = mapped_column(String(120), nullable=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class ProposalRow(Base):
    """One change put to one person, from the moment it is found to its outcome."""

    __tablename__ = "proposals"
    __table_args__ = (Index("ix_proposals_state", "state"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Ticket, kind of gap and suggested change. The same one is never asked twice.
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    issue: Mapped[str] = mapped_column(String(32), nullable=False)
    gap: Mapped[str] = mapped_column(String(32), nullable=False)
    recipient: Mapped[str] = mapped_column(String(120), nullable=False)
    field: Mapped[str] = mapped_column(String(64), nullable=False)
    from_value: Mapped[str] = mapped_column(String(120), nullable=False)
    to_value: Mapped[str] = mapped_column(String(120), nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    # Whose words the evidence is. Empty for proposals stored before this was kept.
    speaker: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # Who sent the notes the evidence comes from. Empty when the speaker wrote it themselves.
    noted_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # The proposal whose reject note is the evidence here. Empty for any other.
    follows: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The statuses the ticket could move to when this was found. Empty for older proposals.
    choices: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    confidence: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The message that asks about it, as "channel/ts". Several proposals can share one.
    message_ts: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # The ticket's title as that message showed it, so the message can be shown again.
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)


class MuteRow(Base):
    """One person's wish not to be asked about one ticket. It lasts until they take it back."""

    __tablename__ = "mutes"
    __table_args__ = (UniqueConstraint("person", "issue", name="uq_mutes_person_issue"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    person: Mapped[str] = mapped_column(String(120), nullable=False)
    issue: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)


class ChannelMessageRow(Base):
    """One message a person wrote in the standup channel.

    It waits here until its author has gone quiet, is read once, and is deleted
    when the raw text is no longer needed.
    """

    __tablename__ = "channel_messages"
    __table_args__ = (
        # The chat system's own name for a message. The same one is never stored twice.
        UniqueConstraint("channel", "ts", name="uq_channel_messages_channel_ts"),
        Index("ix_channel_messages_state", "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    ts: Mapped[str] = mapped_column(String(32), nullable=False)
    author: Mapped[str] = mapped_column(String(120), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    said_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    # Set when the author edits it before the bot has read it.
    changed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    settled_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
