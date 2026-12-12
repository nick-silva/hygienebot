"""A chat workspace held in memory."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta

from hygienebot.chatkinds import SLACK, ChatKind
from hygienebot.connectors.base import Health
from hygienebot.ports import (
    ChannelMessage,
    ChatAction,
    ChatForm,
    ChatIdentity,
    ChatMember,
    MessagePart,
    PortError,
    SentMessage,
)

# The moment the stand-in's message names count from, as a time.
FIRST_MESSAGE_AT = datetime.fromtimestamp(1_700_000_000, UTC)


class FakeChat:
    """Stands in for a chat system, Slack unless told otherwise. Records what the bot sends."""

    def __init__(
        self,
        workspace: str,
        members: Iterable[ChatMember] = (),
        *,
        bot_name: str = "Hygiene Bot",
        missing_scopes: Sequence[str] = (),
        kind: ChatKind = SLACK,
    ) -> None:
        self.kind = kind
        self.workspace = workspace
        self.bot_name = bot_name
        self.members: dict[str, ChatMember] = {member.id: member for member in members}
        self.missing_scopes = tuple(missing_scopes)
        self.channel_messages: list[ChannelMessage] = []
        self.outbox: list[SentMessage] = []
        self.posts: list[tuple[str, str]] = []
        """What the bot itself wrote in a channel, as (channel, text)."""
        # Each message the bot sent, by its `ts`, as it reads now: its parts, and
        # every button still under it, in order.
        self.parts: dict[str, tuple[MessagePart, ...]] = {}
        self.buttons: dict[str, tuple[ChatAction, ...]] = {}
        self.edits: list[tuple[str, str, str]] = []
        # Each form the bot showed, with the trigger it was shown on.
        self.forms: list[tuple[str, ChatForm]] = []
        self._tick = 0

    def _next_ts(self) -> str:
        self._tick += 1
        return f"1700000000.{self._tick:06d}"

    def post_as(
        self, member_id: str, channel: str, text: str, *, at: datetime | None = None
    ) -> ChannelMessage:
        """Put a message in a channel as one of the members, the way a teammate would.

        Without `at`, each message is written a moment after the one before it.
        """
        if member_id not in self.members:
            raise PortError(f"No member with id '{member_id}' in this workspace.")
        ts = self._next_ts()
        message = ChannelMessage(
            channel=channel,
            author_id=member_id,
            text=text,
            ts=ts,
            at=at or FIRST_MESSAGE_AT + timedelta(microseconds=self._tick),
        )
        self.channel_messages.append(message)
        return message

    async def channel_history(self, channel: str, since: datetime) -> list[ChannelMessage]:
        found = [m for m in self.channel_messages if m.channel == channel and m.at > since]
        return sorted(found, key=lambda message: message.at)

    async def identity(self) -> ChatIdentity:
        return ChatIdentity(bot_user_id="BOT", bot_name=self.bot_name, workspace=self.workspace)

    async def send_direct_message(
        self, user_id: str, text: str, *, parts: Sequence[MessagePart] = ()
    ) -> SentMessage:
        if user_id not in self.members:
            raise PortError(f"No member with id '{user_id}' in this workspace.")
        sent = SentMessage(
            to_user_id=user_id, text=text, ts=self._next_ts(), channel=f"dm-{user_id}"
        )
        self.outbox.append(sent)
        self._show(sent.ts, text, parts)
        return sent

    async def post_in_channel(self, channel: str, text: str) -> None:
        self.posts.append((channel, text))

    async def update_message(
        self, channel: str, ts: str, text: str, *, parts: Sequence[MessagePart] = ()
    ) -> None:
        self.edits.append((channel, ts, text))
        self._show(ts, text, parts)

    async def open_form(self, trigger: str, form: ChatForm) -> None:
        if not trigger:
            raise PortError("The press came too long ago to show a form for it.")
        self.forms.append((trigger, form))

    def _show(self, ts: str, text: str, parts: Sequence[MessagePart]) -> None:
        self.parts[ts] = tuple(parts) or (MessagePart(text),)
        buttons = tuple(action for part in self.parts[ts] for action in part.actions)
        if buttons:
            self.buttons[ts] = buttons
        else:
            self.buttons.pop(ts, None)

    async def check(self) -> Health:
        if self.missing_scopes:
            scopes = ", ".join(self.missing_scopes)
            return Health.failing(
                f"Slack accepted the token, but the app is missing a permission: {scopes}.",
                f"Add {scopes} on the app's OAuth & Permissions page, reinstall the app, "
                "then press Test.",
            )
        identity = await self.identity()
        return Health.ok(
            f"Connected to {identity.workspace} as {identity.bot_name}. "
            f"{len(self.members)} member(s) visible."
        )
