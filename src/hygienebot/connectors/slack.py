"""Slack, through its Web API and Socket Mode.

The bot token speaks for the bot. The app-level token opens Socket Mode, the
connection the bot makes outward so that Slack never has to reach it. Calls go
through Slack's own Python library, which is synchronous here, so each one
runs on a worker thread.
"""

from __future__ import annotations

import asyncio
import calendar
import re
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, TypeVar

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.socket_mode import SocketModeClient
from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.socket_mode.response import SocketModeResponse
from slack_sdk.web import SlackResponse

from hygienebot.connectors.base import Health
from hygienebot.connectors.slack_manifest import BOT_SCOPES, NOTES_SCOPE
from hygienebot.ports import (
    ChannelEvent,
    ChannelMessage,
    ChatAction,
    ChatForm,
    ChatIdentity,
    MessagePart,
    PortError,
    SentMessage,
)

BOT_TOKEN_PREFIX = "xoxb-"  # noqa: S105 - how a bot token starts, not a token
APP_TOKEN_PREFIX = "xapp-"  # noqa: S105 - how an app-level token starts, not a token
SLACK_API = "https://slack.com/api/"
REQUEST_SECONDS = 15
GREETING_SECONDS = 15.0
PAGE_SIZE = 200
MAX_PAGES = 50
# A thread can begin before the moment history is wanted from and still have
# newer replies. This is how far back the bot looks for where threads begin.
THREAD_LOOKBACK = timedelta(days=3)
# Kinds of message a person writes. Every other kind is Slack or an app speaking.
PERSON_SUBTYPES = frozenset({"thread_broadcast", "file_share", "me_message"})
# Slack writes a mention, a channel, a link or a date between angle brackets,
# and escapes these three characters wherever they stand for themselves.
MARKUP = re.compile(r"<([^<>]*)>")
ESCAPED = re.compile(r"&(amp|lt|gt);")
UNESCAPED = {"amp": "&", "lt": "<", "gt": ">"}
EVERYONE = {"here": "@here", "channel": "@channel", "everyone": "@everyone"}
SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:(//)?", re.IGNORECASE)

FIX_COPY_AGAIN = (
    "Copy the Bot User OAuth Token again from the app's OAuth & Permissions page, then test again."
)
REINSTALL = "Reinstall the app to the workspace, then use the new bot token."
UPDATE_MANIFEST = (
    "Run `hygienebot slack manifest`, paste the result into the app's App Manifest page, "
    "reinstall the app to the workspace, then test again."
)
NO_NOTES = (
    "The app cannot yet read standup notes sent to it by direct message. To switch that on, "
    "run `hygienebot slack manifest`, paste the result into the app's App Manifest page, "
    "and reinstall the app."
)
FIX_SOCKET_MODE = (
    "On the app's Basic Information page, create an app-level token with the "
    "connections:write scope, and check that Socket Mode is switched on."
)
MEMBER_ID_HELP = (
    "Copy the member ID from the person's Slack profile: the three dots, then Copy member ID."
)
INVITE_THE_BOT = "In that channel, type /invite and choose the bot."

# What Slack's error codes mean for the person setting the bot up.
BOT_TOKEN_ERRORS: dict[str, tuple[str, str]] = {
    "invalid_auth": ("Slack did not accept the bot token.", FIX_COPY_AGAIN),
    "not_authed": ("Slack did not accept the bot token.", FIX_COPY_AGAIN),
    "account_inactive": ("The Slack app was removed from the workspace.", REINSTALL),
    "token_revoked": ("The bot token was revoked.", REINSTALL),
    "token_expired": (
        "The bot token has expired.",
        "Switch token rotation off in the app's settings, reinstall the app, "
        "then use the new bot token.",
    ),
    "not_allowed_token_type": (
        "Slack does not accept this kind of token here.",
        f"The bot token starts with {BOT_TOKEN_PREFIX} and the app-level token with "
        f"{APP_TOKEN_PREFIX}. Check that they are not swapped.",
    ),
    "ratelimited": ("Slack asked the bot to slow down.", "Wait a minute, then try again."),
}
MESSAGE_ERRORS: dict[str, tuple[str, str]] = {
    "user_not_found": ("Slack has no member with that ID in this workspace.", MEMBER_ID_HELP),
    "users_not_found": ("Slack has no member with that ID in this workspace.", MEMBER_ID_HELP),
    "user_disabled": ("That member's account is deactivated.", "Choose an active member."),
    "cannot_dm_bot": ("A bot cannot receive a direct message.", "Choose a person."),
    "channel_not_found": ("Slack could not open a conversation with that member.", MEMBER_ID_HELP),
}

FORM_ERRORS: dict[str, tuple[str, str]] = {
    "expired_trigger_id": ("The press came too long ago to show a form for it.", "Press again."),
    "invalid_trigger_id": ("The press came too long ago to show a form for it.", "Press again."),
}

HISTORY_ERRORS: dict[str, tuple[str, str]] = {
    "not_in_channel": ("The bot is not in the standup channel.", INVITE_THE_BOT),
    "channel_not_found": (
        "Slack has no channel with that ID that the bot can see.",
        "Check the channel ID given to `hygienebot team set`. If the channel is private, "
        "add the bot to it first: in the channel, type /invite and choose the bot.",
    ),
}

T = TypeVar("T")


class SlackRefused(PortError):
    """Slack answered, and the answer was no. `code` is Slack's own name for the reason."""

    def __init__(self, message: str, fix: str | None = None, *, code: str = "") -> None:
        super().__init__(message, fix)
        self.code = code


def _field(response: SlackResponse, name: str) -> str:
    value = response.get(name)
    return value if isinstance(value, str) else ""


def _buttons(actions: Sequence[ChatAction]) -> dict[str, Any]:
    buttons = []
    for action in actions:
        button: dict[str, Any] = {
            "type": "button",
            "action_id": action.id,
            "value": action.value,
            "text": {"type": "plain_text", "text": action.label},
        }
        if action.primary:
            button["style"] = "primary"
        buttons.append(button)
    return {"type": "actions", "elements": buttons}


def message_blocks(text: str, parts: Sequence[MessagePart] = ()) -> list[dict[str, Any]]:
    """A message as Slack's blocks: each part's text and its buttons, with a line between parts.

    Without parts, the text alone.
    """
    blocks: list[dict[str, Any]] = []
    for part in parts or (MessagePart(text),):
        if blocks:
            blocks.append({"type": "divider"})
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": part.text}})
        if part.actions:
            blocks.append(_buttons(part.actions))
    return blocks


NOTE_BLOCK = "note"
NOTE_BOX = "written"


def form_view(form: ChatForm) -> dict[str, Any]:
    """A form as one of Slack's modal views. What is written in its box may be left empty."""
    box: dict[str, Any] = {
        "type": "input",
        "block_id": NOTE_BLOCK,
        "optional": True,
        "label": {"type": "plain_text", "text": form.label},
        "element": {
            "type": "plain_text_input",
            "action_id": NOTE_BOX,
            "multiline": True,
            "max_length": form.longest,
        },
    }
    if form.hint:
        box["hint"] = {"type": "plain_text", "text": form.hint}
    return {
        "type": "modal",
        "callback_id": form.id,
        "private_metadata": form.value,
        "title": {"type": "plain_text", "text": form.title},
        "submit": {"type": "plain_text", "text": form.submit},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": form.text}}, box],
    }


def form_sent(payload: dict[str, Any]) -> tuple[str, str, str, str] | None:
    """A sent form's id, its value, who sent it and what they wrote. None for anything else."""
    view, user = payload.get("view"), payload.get("user")
    if not (isinstance(view, dict) and isinstance(user, dict)):
        return None
    form_id, value, user_id = view.get("callback_id"), view.get("private_metadata"), user.get("id")
    if not (isinstance(form_id, str) and isinstance(value, str) and isinstance(user_id, str)):
        return None
    state = view.get("state")
    blocks = state.get("values") if isinstance(state, dict) else None
    block = blocks.get(NOTE_BLOCK) if isinstance(blocks, dict) else None
    box = block.get(NOTE_BOX) if isinstance(block, dict) else None
    words = box.get("value") if isinstance(box, dict) else None
    return form_id, value, user_id, words if isinstance(words, str) else ""


def ts_time(ts: object) -> datetime | None:
    """The moment one of Slack's message names stands for, or None when it is not one."""
    if not isinstance(ts, str):
        return None
    seconds, _, fraction = ts.partition(".")
    if not (seconds.isascii() and seconds.isdigit()):
        return None
    if fraction and not (fraction.isascii() and fraction.isdigit()):
        return None
    try:
        whole = datetime.fromtimestamp(int(seconds), UTC)
    except (OverflowError, OSError, ValueError):
        return None
    return whole + timedelta(microseconds=int(fraction.ljust(6, "0")[:6] or 0))


def time_ts(moment: datetime) -> str:
    """A moment the way Slack names messages, exact to the microsecond."""
    whole = moment.astimezone(UTC)
    return f"{calendar.timegm(whole.utctimetuple())}.{whole.microsecond:06d}"


def _readable(markup: re.Match[str]) -> str:
    target, _, label = markup.group(1).partition("|")
    if target.startswith("@"):  # A person.
        return "@" + (label or target[1:])
    if target.startswith("#"):  # A channel.
        return "#" + (label or target[1:])
    if target.startswith("!"):  # @here and its kin, a user group, a date.
        command = target[1:]
        word = command.split("^", 1)[0]
        if word in EVERYONE:
            return EVERYONE[word]
        return label or "@" + command.rsplit("^", 1)[-1]
    # A link. When its text is the address, as Slack writes a link it found, show it once.
    bare = SCHEME.sub("", target)
    if not label:
        return bare if target.lower().startswith("mailto:") else target
    if label in (target, bare):
        return label
    return f"{label} ({target})"


def plain(text: str) -> str:
    """A message's words as its author sees them, from the way Slack stores them.

    A mention becomes @ and the member's ID, a channel its name, a link its
    text and address, and an escaped character the character itself.
    """
    readable = MARKUP.sub(_readable, text)
    return ESCAPED.sub(lambda escaped: UNESCAPED[escaped.group(1)], readable)


def written(channel: str, raw: object) -> ChannelMessage | None:
    """A message a person wrote, from Slack's description of it. None for anything else."""
    if not isinstance(raw, dict):
        return None
    subtype = raw.get("subtype")
    if (subtype and subtype not in PERSON_SUBTYPES) or raw.get("bot_id"):
        return None
    user, text, ts = raw.get("user"), raw.get("text"), raw.get("ts")
    at = ts_time(ts)
    if not (isinstance(user, str) and isinstance(text, str) and isinstance(ts, str)):
        return None
    if at is None:
        return None
    words = plain(text)
    if not words.strip():
        return None
    edited = raw.get("edited")
    return ChannelMessage(
        channel=channel,
        author_id=user,
        text=words,
        ts=ts,
        at=at,
        changed_at=ts_time(edited.get("ts")) if isinstance(edited, dict) else None,
    )


def channel_event(event: object) -> ChannelEvent | None:
    """What one of Slack's message events says happened to a person's message.

    None for everything else: joins, topic changes, and anything a bot posted,
    this bot included.
    """
    if not isinstance(event, dict) or event.get("type") != "message":
        return None
    channel = event.get("channel")
    if not isinstance(channel, str):
        return None
    direct = event.get("channel_type") == "im"
    subtype = event.get("subtype")
    if subtype == "message_deleted":
        ts = event.get("deleted_ts")
        at = ts_time(ts)
        if not isinstance(ts, str) or at is None:
            return None
        gone = ChannelMessage(channel=channel, author_id="", text="", ts=ts, at=at)
        return ChannelEvent("deleted", gone, direct)
    if subtype == "message_changed":
        message = written(channel, event.get("message"))
        # Slack also reports a change when it adds a link preview or counts a
        # reply. Only a change with an edit time is the author's own.
        if message is None or message.changed_at is None:
            return None
        return ChannelEvent("edited", message, direct)
    message = written(channel, event)
    return None if message is None else ChannelEvent("posted", message, direct)


def granted_scopes(response: SlackResponse) -> set[str] | None:
    """The permissions Slack says the token has, or None when it did not say."""
    for name, value in response.headers.items():
        if name.lower() == "x-oauth-scopes":
            return {scope.strip() for scope in str(value).split(",") if scope.strip()}
    return None


class SocketNotGreeted(Exception):
    """Slack accepted the connection but never sent its greeting."""


def open_socket_once(
    app_token: str, client: WebClient, wait_seconds: float = GREETING_SECONDS
) -> None:
    """Open a Socket Mode connection, wait for Slack's greeting, and close it again.

    This is the whole path an event will later travel: the app-level token buys
    an address, the bot connects out to it, and Slack says hello over it.
    """
    greeted = threading.Event()

    def on_message(message: str) -> None:
        if '"type":"hello"' in message.replace(" ", ""):
            greeted.set()

    socket = SocketModeClient(
        app_token=app_token,
        web_client=client,
        auto_reconnect_enabled=False,
        on_message_listeners=[on_message],
    )
    try:
        socket.connect()
        if not greeted.wait(wait_seconds):
            raise SocketNotGreeted
    finally:
        socket.close()


class SlackChat:
    def __init__(
        self,
        bot_token: str,
        app_token: str,
        *,
        base_url: str | None = None,
        open_socket: Callable[[str, WebClient], None] | None = None,
    ) -> None:
        self._client = WebClient(
            token=bot_token, base_url=base_url or SLACK_API, timeout=REQUEST_SECONDS
        )
        self._app_token = app_token
        self._open_socket = open_socket or open_socket_once

    # --- the port --------------------------------------------------------------

    async def identity(self) -> ChatIdentity:
        response = await self._ask(self._client.auth_test, BOT_TOKEN_ERRORS)
        return ChatIdentity(
            bot_user_id=_field(response, "user_id"),
            bot_name=_field(response, "user"),
            workspace=_field(response, "team"),
        )

    async def send_direct_message(
        self, user_id: str, text: str, *, parts: Sequence[MessagePart] = ()
    ) -> SentMessage:
        errors = BOT_TOKEN_ERRORS | MESSAGE_ERRORS
        opened = await self._ask(lambda: self._client.conversations_open(users=user_id), errors)
        channel: Any = opened.get("channel")
        channel_id = channel.get("id") if isinstance(channel, dict) else None
        if not isinstance(channel_id, str):
            raise PortError("Slack opened the conversation but did not say where it is.")
        blocks = message_blocks(text, parts)
        posted = await self._ask(
            lambda: self._client.chat_postMessage(channel=channel_id, text=text, blocks=blocks),
            errors,
        )
        return SentMessage(
            to_user_id=user_id, text=text, ts=_field(posted, "ts"), channel=channel_id
        )

    async def post_in_channel(self, channel: str, text: str) -> None:
        await self._ask(
            lambda: self._client.chat_postMessage(channel=channel, text=text),
            BOT_TOKEN_ERRORS | MESSAGE_ERRORS,
        )

    async def update_message(
        self, channel: str, ts: str, text: str, *, parts: Sequence[MessagePart] = ()
    ) -> None:
        blocks = message_blocks(text, parts)
        await self._ask(
            lambda: self._client.chat_update(channel=channel, ts=ts, text=text, blocks=blocks),
            BOT_TOKEN_ERRORS | MESSAGE_ERRORS,
        )

    async def open_form(self, trigger: str, form: ChatForm) -> None:
        view = form_view(form)
        await self._ask(
            lambda: self._client.views_open(trigger_id=trigger, view=view),
            BOT_TOKEN_ERRORS | FORM_ERRORS,
        )

    async def channel_history(self, channel: str, since: datetime) -> list[ChannelMessage]:
        errors = BOT_TOKEN_ERRORS | HISTORY_ERRORS
        found: dict[str, ChannelMessage] = {}
        threads: dict[str, None] = {}

        def keep(raw: object) -> None:
            message = written(channel, raw)
            if message is not None and message.at > since:
                found.setdefault(message.ts, message)

        for raw in await self._pages(
            self._client.conversations_history,
            errors,
            channel=channel,
            oldest=time_ts(since - THREAD_LOOKBACK),
            limit=PAGE_SIZE,
        ):
            keep(raw)
            if not isinstance(raw, dict):
                continue
            # Replies are not in this listing. The message they hang under says
            # when the newest one was written.
            latest, ts = ts_time(raw.get("latest_reply")), raw.get("ts")
            if latest is not None and latest > since and isinstance(ts, str):
                threads[ts] = None

        for thread in threads:
            try:
                replies = await self._pages(
                    self._client.conversations_replies,
                    errors,
                    channel=channel,
                    ts=thread,
                    oldest=time_ts(since),
                    limit=PAGE_SIZE,
                )
            except SlackRefused as error:
                if error.code == "thread_not_found":
                    continue  # Deleted while the bot was looking.
                raise
            for raw in replies:
                keep(raw)
        return sorted(found.values(), key=lambda message: message.at)

    def listen(
        self,
        on_action: Callable[[str, str, str, str], None],
        on_event: Callable[[ChannelEvent], None] | None = None,
        on_form: Callable[[str, str, str, str], None] | None = None,
    ) -> SocketModeClient:
        """Hold a Socket Mode connection open and pass on what arrives over it.

        `on_action` gets a pressed button's id, its value, the member who
        pressed it, and the trigger a form can be shown on. `on_event` gets
        each thing that happens to a message a person wrote in a channel.
        `on_form` gets a sent form's id, its value, the member who sent it and
        what they wrote. Slack is told at once that each one arrived, before
        any work starts. For a form, that closes it.
        """

        def on_request(client: Any, request: SocketModeRequest) -> None:
            client.send_socket_mode_response(SocketModeResponse(envelope_id=request.envelope_id))
            payload = request.payload if isinstance(request.payload, dict) else {}
            if request.type == "events_api":
                happened = channel_event(payload.get("event"))
                if happened is not None and on_event is not None:
                    on_event(happened)
                return
            if request.type != "interactive":
                return
            if payload.get("type") == "view_submission":
                sent = form_sent(payload)
                if sent is not None and on_form is not None:
                    on_form(*sent)
                return
            if payload.get("type") != "block_actions":
                return
            user = payload.get("user")
            user_id = user.get("id") if isinstance(user, dict) else None
            trigger = payload.get("trigger_id")
            trigger = trigger if isinstance(trigger, str) else ""
            for action in payload.get("actions") or []:
                if isinstance(action, dict) and isinstance(user_id, str):
                    on_action(
                        str(action.get("action_id")), str(action.get("value")), user_id, trigger
                    )

        socket = SocketModeClient(app_token=self._app_token, web_client=self._client)
        socket.socket_mode_request_listeners.append(on_request)
        socket.connect()
        return socket

    # --- the health check ------------------------------------------------------

    async def check(self) -> Health:
        """Prove both tokens work, the app has every permission, and Socket Mode connects."""
        try:
            who = await self._ask(self._client.auth_test, BOT_TOKEN_ERRORS)
        except PortError as error:
            return Health.failing(str(error), error.fix or FIX_COPY_AGAIN)

        granted = granted_scopes(who)
        missing = [scope for scope in BOT_SCOPES if granted is not None and scope not in granted]
        # An app installed before the bot read notes sent to it still does everything else.
        no_notes = missing == [NOTES_SCOPE]
        if missing and not no_notes:
            return Health.failing(
                "Slack accepted the bot token, but the app is missing a permission: "
                f"{', '.join(missing)}.",
                UPDATE_MANIFEST,
            )

        try:
            await self._ask(lambda: self._open_socket(self._app_token, self._client), {})
        except PortError as error:
            return Health.failing(
                f"The bot token works, but Socket Mode did not connect. {error}",
                FIX_SOCKET_MODE,
            )
        connected = (
            f"Connected to {_field(who, 'team')} as {_field(who, 'user')}. Socket Mode connects."
        )
        if no_notes:
            return Health.ok(f"{connected} {NO_NOTES}")
        return Health.ok(connected)

    # --- internals -------------------------------------------------------------

    async def _pages(
        self,
        method: Callable[..., SlackResponse],
        known: dict[str, tuple[str, str]],
        **arguments: object,
    ) -> list[object]:
        """Every message of a listing that Slack hands out a page at a time."""
        messages: list[object] = []
        cursor: str | None = None
        for _page in range(MAX_PAGES):
            reply = await self._ask(partial(method, cursor=cursor, **arguments), known)
            batch = reply.get("messages")
            messages += batch if isinstance(batch, list) else []
            more = reply.get("response_metadata")
            cursor = more.get("next_cursor") if isinstance(more, dict) else None
            if not cursor:
                return messages
        raise PortError("Slack listed more of the channel's history than the bot reads at once.")

    async def _ask(self, call: Callable[[], T], known: dict[str, tuple[str, str]]) -> T:
        """Run one call to Slack on a worker thread and put its failure in plain words."""
        try:
            return await asyncio.to_thread(call)
        except SlackApiError as error:
            code = error.response.get("error") if error.response is not None else None
            code = code if isinstance(code, str) else "an unreadable reply"
            if code == "missing_scope":
                needed = error.response.get("needed")
                detail = f": {needed}" if isinstance(needed, str) and needed else ""
                raise SlackRefused(
                    f"The Slack app is missing a permission{detail}.", UPDATE_MANIFEST, code=code
                ) from error
            if code in known:
                summary, fix = known[code]
                raise SlackRefused(summary, fix, code=code) from error
            raise SlackRefused(f"Slack refused the request ({code}).", code=code) from error
        except SocketNotGreeted as error:
            raise PortError(
                "Slack accepted the connection but sent no greeting over it.",
                "Try again. If it keeps happening, check that nothing between the bot and "
                "Slack blocks WebSocket connections.",
            ) from error
        except OSError as error:
            # The library lets network failures through as they are.
            raise PortError(
                f"Slack could not be reached ({type(error).__name__}).",
                "Check the network connection of the machine the bot runs on.",
            ) from error
