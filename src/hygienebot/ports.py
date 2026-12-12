"""The interfaces the bot's logic depends on.

Detection, routing and proposals talk to these ports, never to Slack or Jira
directly. Real connectors and the in-memory fakes both implement them, which is
what lets the same scenarios drive tests, the demo and the live sandbox.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel

from hygienebot.chatkinds import ChatKind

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


class PromptTooLongError(PortError):
    """The prompt would not fit in the model's context with room left for the reply.

    It was not sent. Asking again with the same prompt would fail the same way.
    """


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
    """One message a person wrote in a channel. `ts` names it within that channel."""

    channel: str
    author_id: str
    text: str
    ts: str
    at: datetime
    """When it was written. Timezone-aware UTC."""
    changed_at: datetime | None = None
    """When its author last edited it, if they did and the chat system says when."""


@dataclass(frozen=True)
class ChannelEvent:
    """Something that happened to a message a person wrote in a channel.

    An edit carries the message as it reads now. For a deletion only the
    channel and the `ts` of the message carry meaning.
    """

    kind: Literal["posted", "edited", "deleted"]
    message: ChannelMessage
    direct: bool = False
    """It happened in a person's direct messages with the bot, not in a channel."""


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


@dataclass(frozen=True)
class MessagePart:
    """One piece of a message, with the buttons that belong to it."""

    text: str
    actions: tuple[ChatAction, ...] = ()


@dataclass(frozen=True)
class ChatForm:
    """A small form shown over a conversation, with one box to write in.

    `id` and `value` come back with what the person wrote, when they send it.
    """

    id: str
    value: str
    title: str
    text: str
    """What the form is about, above the box."""
    label: str
    """The question the box answers."""
    submit: str
    """The words on the button that sends it."""
    hint: str = ""
    longest: int = 500
    """How many characters the box takes."""


class ChatPort(Protocol):
    @property
    def kind(self) -> ChatKind:
        """Which chat system this is: its name, its member IDs and its markup."""
        ...

    async def identity(self) -> ChatIdentity: ...

    async def post_in_channel(self, channel: str, text: str) -> None:
        """Write one message in a channel the bot is in. The caller chooses the channel."""
        ...

    async def send_direct_message(
        self, user_id: str, text: str, *, parts: Sequence[MessagePart] = ()
    ) -> SentMessage:
        """Send a person a message of their own.

        The message shows `parts` one after another, each with its buttons, or
        `text` alone when there are no parts. `text` also stands for the whole
        message wherever parts cannot be shown, such as in a notification.
        """
        ...

    async def update_message(
        self, channel: str, ts: str, text: str, *, parts: Sequence[MessagePart] = ()
    ) -> None:
        """Replace a message the bot sent, buttons included. `text` and `parts` as for sending."""
        ...

    async def open_form(self, trigger: str, form: ChatForm) -> None:
        """Show a form to the person who just pressed a button.

        `trigger` came with the press and is good for a few seconds only.
        The box may be left empty. PortError when the form could not be shown.
        """
        ...

    async def channel_history(self, channel: str, since: datetime) -> list[ChannelMessage]:
        """What people wrote in a channel after `since`, oldest first, replies included.

        Each message reads as it does now, so one that was edited comes back
        with its new words. All of it, or PortError: never a part.
        """
        ...


class Listening(Protocol):
    """An open connection that passes on what happens in chat."""

    def close(self) -> None: ...


class ChatListener(Protocol):
    def listen(
        self,
        on_action: Callable[[str, str, str, str], None],
        on_event: Callable[[ChannelEvent], None] | None = None,
        on_form: Callable[[str, str, str, str], None] | None = None,
    ) -> Listening:
        """Hold a connection to the chat system open and pass on what arrives over it.

        `on_action` gets a pressed button's id, its value, the member who
        pressed it, and the trigger a form can be shown on. `on_event` gets
        each thing that happens to a message a person wrote. `on_form` gets a
        sent form's id, its value, the member who sent it and what they wrote.
        Each call may come on a thread of its own, and may take as long as the
        work behind it takes. The connection is made outward, so the chat
        system never has to reach the bot.
        """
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
        exclude_done: bool = False,
    ) -> list[TrackerIssue]:
        """Issues that match every filter given, which must include a project, status or assignee.

        `exclude_done` leaves out finished issues: those whose status is in the
        tracker's Done category, whatever the workflow calls it.
        """
        ...

    async def transitions(self, key: str) -> list[str]:
        """Statuses this issue may move to from where it is now."""
        ...

    async def move_issue(self, key: str, to_status: str) -> None:
        """Move an issue to an allowed status, or raise PortError."""
        ...

    async def add_comment(self, key: str, text: str) -> None:
        """Add a comment to an issue. The text is shown as written, never as formatting."""
        ...


# --- model ------------------------------------------------------------------


class ModelPort(Protocol):
    async def complete(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        """Return output validated against `schema`, or raise ModelOutputError."""
        ...
