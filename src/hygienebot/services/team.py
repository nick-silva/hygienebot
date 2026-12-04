"""The team: its project, its standup channel, and who is who in chat and in the tracker."""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session, sessionmaker

from hygienebot.clock import Clock
from hygienebot.datahome.db import transaction
from hygienebot.datahome.models import EventRow, MetaRow

TEAM_KEY = "team"
DEFAULT_QUIET_SECONDS = 300
LONGEST_QUIET_SECONDS = 24 * 60 * 60


class Person(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    chat_id: str
    tracker_id: str


class Team(BaseModel):
    model_config = ConfigDict(frozen=True)

    project: str
    channel: str
    owner_chat_id: str | None = None
    people: tuple[Person, ...] = ()
    quiet_seconds: int = Field(default=DEFAULT_QUIET_SECONDS, ge=0, le=LONGEST_QUIET_SECONDS)
    """How long a person must have written nothing new before their update is read."""

    def knows(self, chat_id: str) -> bool:
        """Whether this person in chat is on the team list."""
        return any(p.chat_id == chat_id for p in self.people)

    def name_of(self, chat_id: str) -> str | None:
        """What this person is called, if they are on the team list."""
        return next((p.name for p in self.people if p.chat_id == chat_id), None)

    def tracker_id(self, chat_id: str) -> str:
        """The tracker account of a person in chat. Unknown people match nobody."""
        return next((p.tracker_id for p in self.people if p.chat_id == chat_id), f"?{chat_id}")

    def chat_id(self, tracker_id: str) -> str | None:
        return next((p.chat_id for p in self.people if p.tracker_id == tracker_id), None)


class TeamService:
    def __init__(self, sessions: sessionmaker[Session], clock: Clock) -> None:
        self._sessions = sessions
        self._clock = clock

    def get(self) -> Team | None:
        with self._sessions() as session:
            row = session.get(MetaRow, TEAM_KEY)
            return None if row is None else Team.model_validate(json.loads(row.value))

    def save(self, team: Team, *, actor: str) -> None:
        value = team.model_dump_json()
        with transaction(self._sessions) as session:
            row = session.get(MetaRow, TEAM_KEY)
            if row is None:
                session.add(MetaRow(key=TEAM_KEY, value=value))
            else:
                row.value = value
            session.add(
                EventRow(
                    at=self._clock.now(),
                    actor=actor,
                    kind="team.saved",
                    subject=team.project,
                    data={"people": len(team.people)},
                )
            )
