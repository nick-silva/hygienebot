"""The interfaces the bot's logic depends on.

Detection, routing and proposals talk to these ports, never to Slack or Jira
directly. Real connectors and the in-memory fakes both implement them, which is
what lets the same scenarios drive tests, the demo and the live sandbox.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, TypeVar

from pydantic import BaseModel

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class PortError(Exception):
    """An outside system refused a request. The message is safe to show.

    `fix` says what the person can do about it, when there is something specific.
    """

    def __init__(self, message: str, fix: str | None = None) -> None:
        super().__init__(message)
        self.fix = fix


class ModelOutputError(PortError):
    """The model did not return output that matches the requested schema."""


# --- chat -------------------------------------------------------------------


@dataclass(frozen=True)
class ChatIdentity:
    bot_user_id: str
    bot_name: str
    workspace: str


@dataclass(frozen=True)
class ChatMember:
    id: str
    name: str


@dataclass(frozen=True)
class ChannelMessage:
    channel: str
    author_id: str
    text: str
    ts: str


@dataclass(frozen=True)
class SentMessage:
    to_user_id: str
    text: str
    ts: str
    channel: str = ""


@dataclass(frozen=True)
class ChatAction:
    """A button under a message. `value` comes back when it is pressed."""

    id: str
    label: str
    value: str
    primary: bool = False


class ChatPort(Protocol):
    async def identity(self) -> ChatIdentity: ...

    async def send_direct_message(
        self, user_id: str, text: str, *, actions: Sequence[ChatAction] = ()
    ) -> SentMessage: ...

    async def update_message(self, channel: str, ts: str, text: str) -> None:
        """Replace a message the bot sent, buttons included."""
        ...


# --- tracker ----------------------------------------------------------------


@dataclass(frozen=True)
class TrackerUser:
    account_id: str
    display_name: str


@dataclass(frozen=True)
class TrackerProject:
    key: str
    name: str


@dataclass(frozen=True)
class TrackerIssue:
    key: str
    type: str
    summary: str
    status: str
    assignee_id: str | None


class TrackerPort(Protocol):
    async def myself(self) -> TrackerUser: ...

    async def list_projects(self) -> list[TrackerProject]: ...

    async def get_issue(self, key: str) -> TrackerIssue: ...

    async def search(
        self,
        *,
        project: str | None = None,
        status: str | None = None,
        assignee_id: str | None = None,
    ) -> list[TrackerIssue]: ...

    async def transitions(self, key: str) -> list[str]:
        """Statuses this issue may move to from where it is now."""
        ...

    async def move_issue(self, key: str, to_status: str) -> None:
        """Move an issue to an allowed status, or raise PortError."""
        ...


# --- model ------------------------------------------------------------------


class ModelPort(Protocol):
    async def complete(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        """Return output validated against `schema`, or raise ModelOutputError."""
        ...
