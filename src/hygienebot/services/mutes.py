"""Mutes: a person can tell the bot to stop asking them about a ticket."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hygienebot.clock import Clock
from hygienebot.datahome.db import transaction
from hygienebot.datahome.models import EventRow, MuteRow


class MuteService:
    """A mute belongs to the person who set it, and only they take it back."""

    def __init__(self, sessions: sessionmaker[Session], clock: Clock) -> None:
        self._sessions = sessions
        self._clock = clock

    def has(self, person: str, issue: str) -> bool:
        """Whether this person asked not to hear about this ticket."""
        with self._sessions() as session:
            return self._row(session, person, issue) is not None

    def add(self, person: str, issue: str) -> bool:
        """Mute a ticket for a person. False when it was muted already."""
        now = self._clock.now()
        with transaction(self._sessions) as session:
            if self._row(session, person, issue) is not None:
                return False
            session.add(MuteRow(person=person, issue=issue, created_at=now))
            session.add(EventRow(at=now, actor=person, kind="mute.added", subject=issue, data={}))
            return True

    def remove(self, person: str, issue: str) -> bool:
        """Take a mute back. False when there was none."""
        now = self._clock.now()
        with transaction(self._sessions) as session:
            row = self._row(session, person, issue)
            if row is None:
                return False
            session.delete(row)
            session.add(EventRow(at=now, actor=person, kind="mute.removed", subject=issue, data={}))
            return True

    @staticmethod
    def _row(session: Session, person: str, issue: str) -> MuteRow | None:
        return session.scalars(
            select(MuteRow).where(MuteRow.person == person, MuteRow.issue == issue)
        ).first()
