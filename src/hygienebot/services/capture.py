"""Capture: what people wrote in the standup channel, kept until it has been read.

A message is stored the moment it arrives, so nothing is lost if the bot stops
before reading it. It waits until its author has gone quiet, is read once as
part of that person's update, and is deleted when the raw text is no longer
needed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from hygienebot.clock import Clock
from hygienebot.datahome.db import transaction
from hygienebot.datahome.models import ChannelMessageRow, EventRow, MetaRow
from hygienebot.ports import ChannelMessage

POSITION_KEY = "capture.position:"


class MessageState(StrEnum):
    WAITING = "waiting"
    """Stored, and not yet read."""
    READ = "read"
    SKIPPED = "skipped"
    """Too old to act on by the time the bot could read it."""


@dataclass(frozen=True)
class Update:
    """Everything one person wrote before going quiet, as one update."""

    channel: str
    author_id: str
    text: str
    message_ids: tuple[int, ...]
    last_change: datetime
    """When the newest of these messages was written or edited."""


def _changed(row: ChannelMessageRow) -> datetime:
    return row.changed_at or row.said_at


class CaptureService:
    def __init__(self, sessions: sessionmaker[Session], clock: Clock) -> None:
        self._sessions = sessions
        self._clock = clock

    # --- taking messages in ---------------------------------------------------

    def take(self, message: ChannelMessage) -> Literal["stored", "changed"] | None:
        """Keep a message a person wrote, or the newer wording of one that still waits.

        The same message can arrive more than once and in any order: as it is
        posted, as an edit, and again from the channel's history. It is stored
        once. After that only an edit newer than what is held changes it, and
        only until it has been read. None means nothing changed.
        """
        for _attempt in range(2):
            try:
                return self._take(message)
            except IntegrityError:
                # Two copies arrived at the same moment and the other one was
                # stored first. Look again: this one may carry a newer edit.
                continue
        return None

    def _take(self, message: ChannelMessage) -> Literal["stored", "changed"] | None:
        with transaction(self._sessions) as session:
            row = self._find(session, message.channel, message.ts)
            if row is None:
                session.add(
                    ChannelMessageRow(
                        channel=message.channel,
                        ts=message.ts,
                        author=message.author_id,
                        text=message.text,
                        said_at=message.at,
                        changed_at=message.changed_at,
                        state=MessageState.WAITING.value,
                        created_at=self._clock.now(),
                    )
                )
                session.flush()
                return "stored"
            newer = message.changed_at is not None and message.changed_at > _changed(row)
            if row.state != MessageState.WAITING.value or not newer or row.text == message.text:
                return None
            # An edit restarts the wait, because its author is still writing.
            row.text = message.text
            row.changed_at = message.changed_at
            return "changed"

    def remove(self, channel: str, ts: str) -> bool:
        """Forget a message its author deleted before the bot read it."""
        with transaction(self._sessions) as session:
            row = self._find(session, channel, ts)
            if row is None or row.state != MessageState.WAITING.value:
                return False
            session.delete(row)
            return True

    # --- reading ----------------------------------------------------------------

    def due(self, channel: str, quiet: timedelta) -> list[Update]:
        """Each person's waiting messages as one update, once that person has gone quiet."""
        now = self._clock.now()
        with self._sessions() as session:
            rows = session.scalars(
                select(ChannelMessageRow)
                .where(
                    ChannelMessageRow.channel == channel,
                    ChannelMessageRow.state == MessageState.WAITING.value,
                )
                .order_by(ChannelMessageRow.said_at, ChannelMessageRow.id)
            ).all()
        by_author: dict[str, list[ChannelMessageRow]] = {}
        for row in rows:
            by_author.setdefault(row.author, []).append(row)
        updates = []
        for author, messages in by_author.items():
            last_change = max(_changed(row) for row in messages)
            if now - last_change < quiet:
                continue  # Still writing, as far as anyone can tell.
            updates.append(
                Update(
                    channel=channel,
                    author_id=author,
                    text="\n".join(row.text for row in messages),
                    message_ids=tuple(row.id for row in messages),
                    last_change=last_change,
                )
            )
        return sorted(updates, key=lambda found: found.last_change)

    def settle(self, read: Update, *, proposals: int) -> None:
        """Mark an update as read and add that to the history, without its words.

        A message its author edited while the bot was reading stays waiting, so
        the edit is read too.
        """
        now = self._clock.now()
        with transaction(self._sessions) as session:
            settled = 0
            for row in session.scalars(
                select(ChannelMessageRow).where(ChannelMessageRow.id.in_(read.message_ids))
            ):
                if row.state == MessageState.WAITING.value and _changed(row) <= read.last_change:
                    row.state = MessageState.READ.value
                    row.settled_at = now
                    settled += 1
            session.add(
                EventRow(
                    at=now,
                    actor="bot",
                    kind="standup.read",
                    subject=read.author_id,
                    data={"channel": read.channel, "messages": settled, "proposals": proposals},
                )
            )

    def skip_older_than(self, cutoff: datetime) -> int:
        """Give up on waiting messages written before `cutoff`. Returns how many."""
        now = self._clock.now()
        with transaction(self._sessions) as session:
            done = session.execute(
                update(ChannelMessageRow)
                .where(
                    ChannelMessageRow.state == MessageState.WAITING.value,
                    ChannelMessageRow.said_at < cutoff,
                )
                .values(state=MessageState.SKIPPED.value, settled_at=now)
            )
            count = int(getattr(done, "rowcount", 0) or 0)
            if count:
                session.add(
                    EventRow(
                        at=now,
                        actor="bot",
                        kind="standup.skipped",
                        subject=None,
                        data={"messages": count},
                    )
                )
            return count

    def waiting(self, channel: str) -> int:
        """How many messages in this channel have not been read yet."""
        with self._sessions() as session:
            count = session.scalar(
                select(func.count())
                .select_from(ChannelMessageRow)
                .where(
                    ChannelMessageRow.channel == channel,
                    ChannelMessageRow.state == MessageState.WAITING.value,
                )
            )
            return int(count or 0)

    def channels_waiting(self, prefix: str) -> list[str]:
        """The channels whose name starts this way that hold a message not yet read."""
        with self._sessions() as session:
            found = session.scalars(
                select(ChannelMessageRow.channel)
                .where(
                    ChannelMessageRow.channel.startswith(prefix, autoescape=True),
                    ChannelMessageRow.state == MessageState.WAITING.value,
                )
                .distinct()
                .order_by(ChannelMessageRow.channel)
            ).all()
            return list(found)

    # --- how far the channel's history has been taken in -------------------------

    def position(self, channel: str) -> datetime | None:
        """The moment up to which this channel's history has been taken in.

        None means the bot has never followed this channel. A message that
        arrives live does not move it: only a complete look at the history
        does, so a message that was missed on the way is still behind it.
        """
        with self._sessions() as session:
            row = session.get(MetaRow, POSITION_KEY + channel)
            return None if row is None else datetime.fromisoformat(row.value)

    def advance(self, channel: str, to: datetime) -> None:
        """Record that the channel's history has been taken in up to `to`. Never moves back."""
        with transaction(self._sessions) as session:
            row = session.get(MetaRow, POSITION_KEY + channel)
            if row is None:
                session.add(MetaRow(key=POSITION_KEY + channel, value=to.isoformat()))
            elif datetime.fromisoformat(row.value) < to:
                row.value = to.isoformat()

    def oldest_waiting(self, channel: str) -> datetime | None:
        """When the oldest message that still waits in this channel was written."""
        with self._sessions() as session:
            return session.scalar(
                select(func.min(ChannelMessageRow.said_at)).where(
                    ChannelMessageRow.channel == channel,
                    ChannelMessageRow.state == MessageState.WAITING.value,
                )
            )

    # --- keeping the raw text no longer than needed -----------------------------

    def purge(self, before: datetime) -> int:
        """Delete messages written before `before` that no longer wait to be read."""
        with transaction(self._sessions) as session:
            done = session.execute(
                delete(ChannelMessageRow).where(
                    ChannelMessageRow.state != MessageState.WAITING.value,
                    ChannelMessageRow.said_at < before,
                )
            )
            return int(getattr(done, "rowcount", 0) or 0)

    # --- internals --------------------------------------------------------------

    @staticmethod
    def _find(session: Session, channel: str, ts: str) -> ChannelMessageRow | None:
        return session.scalars(
            select(ChannelMessageRow).where(
                ChannelMessageRow.channel == channel, ChannelMessageRow.ts == ts
            )
        ).first()
