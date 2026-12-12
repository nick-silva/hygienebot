"""The team: its project, its standup channel, and who is who in chat and in the tracker."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session, sessionmaker

from hygienebot.chatkinds import SLACK, ChatKind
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
    mode: Literal["shadow", "live"] = "live"
    """In shadow the bot reads and records what it would ask, and messages nobody."""

    @property
    def shadow(self) -> bool:
        return self.mode == "shadow"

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
                    data={"people": len(team.people), "mode": team.mode},
                )
            )


def go_live_announcement(model: str | None, kind: ChatKind = SLACK) -> str:
    """What the bot tells the team in the standup channel when it starts asking.

    `model` names the language model this install uses, as its connection
    describes itself. `kind` is the chat system the message is written for.
    """
    bold = kind.bold
    reads_with = (
        f"the language model this team connected ({kind.plain(model)})"
        if model
        else ("the language model this team connected")
    )
    return "\n".join(
        [
            "Hello. I am Hygiene Bot, and from now on I help keep Jira in step with standup.",
            f"- {bold('What I read.')} What people on the team list write in this channel, and "
            "standup notes a teammate sends me directly. I compare it with each person's own "
            "tickets.",
            f"- {bold('Where the words go.')} To {reads_with}, together with the titles and "
            "statuses of that person's tickets. Nowhere else.",
            f"- {bold('What I send.')} When someone's words and their ticket disagree, I ask that "
            "person in a direct message. Nothing changes in Jira until they press Accept.",
            f"- {bold('How to quiet me.')} Reject a suggestion and I will not repeat it. Mute a "
            "ticket and I stop asking about it until you unmute it.",
        ]
    )
