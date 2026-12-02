"""Slack, through its Web API and Socket Mode.

The bot token speaks for the bot. The app-level token opens Socket Mode, the
connection the bot makes outward so that Slack never has to reach it. Calls go
through Slack's own Python library, which is synchronous here, so each one
runs on a worker thread.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.socket_mode import SocketModeClient
from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.socket_mode.response import SocketModeResponse
from slack_sdk.web import SlackResponse

from hygienebot.connectors.base import Health
from hygienebot.connectors.slack_manifest import BOT_SCOPES
from hygienebot.ports import ChatAction, ChatIdentity, PortError, SentMessage

BOT_TOKEN_PREFIX = "xoxb-"  # noqa: S105 - how a bot token starts, not a token
APP_TOKEN_PREFIX = "xapp-"  # noqa: S105 - how an app-level token starts, not a token
SLACK_API = "https://slack.com/api/"
REQUEST_SECONDS = 15
GREETING_SECONDS = 15.0

FIX_COPY_AGAIN = (
    "Copy the Bot User OAuth Token again from the app's OAuth & Permissions page, then test again."
)
REINSTALL = "Reinstall the app to the workspace, then use the new bot token."
UPDATE_MANIFEST = (
    "Run `hygienebot slack manifest`, paste the result into the app's App Manifest page, "
    "reinstall the app to the workspace, then test again."
)
FIX_SOCKET_MODE = (
    "On the app's Basic Information page, create an app-level token with the "
    "connections:write scope, and check that Socket Mode is switched on."
)
MEMBER_ID_HELP = (
    "Copy the member ID from the person's Slack profile: the three dots, then Copy member ID."
)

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

T = TypeVar("T")


def _field(response: SlackResponse, name: str) -> str:
    value = response.get(name)
    return value if isinstance(value, str) else ""


def message_blocks(text: str, actions: Sequence[ChatAction]) -> list[dict[str, Any]]:
    """A message as Slack's blocks: the text, then one button for each action."""
    blocks: list[dict[str, Any]] = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    if actions:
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
        blocks.append({"type": "actions", "elements": buttons})
    return blocks


def person_message(event: object) -> tuple[str, str, str] | None:
    """Channel, author and text of a message a person wrote, or None for anything else.

    Edits, deletions, joins and anything a bot posted, this bot included, are
    not standup updates.
    """
    if not isinstance(event, dict) or event.get("type") != "message":
        return None
    if event.get("subtype") or event.get("bot_id"):
        return None
    channel, user, text = event.get("channel"), event.get("user"), event.get("text")
    if not (isinstance(channel, str) and isinstance(user, str) and isinstance(text, str)):
        return None
    return (channel, user, text) if text.strip() else None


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
        self, user_id: str, text: str, *, actions: Sequence[ChatAction] = ()
    ) -> SentMessage:
        errors = BOT_TOKEN_ERRORS | MESSAGE_ERRORS
        opened = await self._ask(lambda: self._client.conversations_open(users=user_id), errors)
        channel: Any = opened.get("channel")
        channel_id = channel.get("id") if isinstance(channel, dict) else None
        if not isinstance(channel_id, str):
            raise PortError("Slack opened the conversation but did not say where it is.")
        blocks = message_blocks(text, actions)
        posted = await self._ask(
            lambda: self._client.chat_postMessage(channel=channel_id, text=text, blocks=blocks),
            errors,
        )
        return SentMessage(
            to_user_id=user_id, text=text, ts=_field(posted, "ts"), channel=channel_id
        )

    async def update_message(self, channel: str, ts: str, text: str) -> None:
        blocks = message_blocks(text, ())
        await self._ask(
            lambda: self._client.chat_update(channel=channel, ts=ts, text=text, blocks=blocks),
            BOT_TOKEN_ERRORS | MESSAGE_ERRORS,
        )

    def listen(
        self,
        on_action: Callable[[str, str, str], None],
        on_message: Callable[[str, str, str], None] | None = None,
    ) -> SocketModeClient:
        """Hold a Socket Mode connection open and pass on what arrives over it.

        `on_action` gets a pressed button's id, its value and the member who
        pressed it. `on_message` gets the channel, the author and the text of a
        message a person wrote. Slack is told at once that each one arrived,
        before any work starts.
        """

        def on_request(client: Any, request: SocketModeRequest) -> None:
            client.send_socket_mode_response(SocketModeResponse(envelope_id=request.envelope_id))
            payload = request.payload if isinstance(request.payload, dict) else {}
            if request.type == "events_api" and on_message is not None:
                written = person_message(payload.get("event"))
                if written is not None:
                    on_message(*written)
                return
            if request.type != "interactive" or payload.get("type") != "block_actions":
                return
            user = payload.get("user")
            user_id = user.get("id") if isinstance(user, dict) else None
            for action in payload.get("actions") or []:
                if isinstance(action, dict) and isinstance(user_id, str):
                    on_action(str(action.get("action_id")), str(action.get("value")), user_id)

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
        if missing:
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
        return Health.ok(
            f"Connected to {_field(who, 'team')} as {_field(who, 'user')}. Socket Mode connects."
        )

    # --- internals -------------------------------------------------------------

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
                raise PortError(
                    f"The Slack app is missing a permission{detail}.", UPDATE_MANIFEST
                ) from error
            if code in known:
                summary, fix = known[code]
                raise PortError(summary, fix) from error
            raise PortError(f"Slack refused the request ({code}).") from error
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
