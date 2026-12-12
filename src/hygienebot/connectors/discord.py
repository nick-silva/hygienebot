"""Discord, through its HTTP API and its gateway.

The bot token speaks for the bot. The gateway is a connection the bot makes
outward, so Discord never has to reach it: messages, button presses and sent
forms all arrive over it. Calls use the HTTP client the bot already has, which
is synchronous here, so each one runs on a worker thread.

Discord wants every press answered within three seconds, and shows a form
only as the answer to a press. The connector answers each press itself: with
the form, when the bot asks for one in time, and with a plain acknowledgement
otherwise.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import httpx2
from httpx2.websockets import HTTPXWSException, WebSocketDisconnect

from hygienebot.chatkinds import DISCORD
from hygienebot.connectors.base import Health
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

logger = logging.getLogger(__name__)

DISCORD_API = "https://discord.com/api/v10"
GATEWAY_URL = "wss://gateway.discord.gg/?v=10&encoding=json"
GATEWAY_QUERY = "?v=10&encoding=json"
REQUEST_SECONDS = 15.0
GREETING_SECONDS = 15.0
PAGE_SIZE = 100
MAX_PAGES = 50
LONGEST_WAIT_SECONDS = 5.0
"""How long one call waits when Discord asks the bot to slow down, before it gives up."""
ACKNOWLEDGE_AFTER_SECONDS = 2.0
"""A press not answered with a form by then is acknowledged, inside Discord's three seconds."""
LARGEST_GATEWAY_MESSAGE = 8 * 1024 * 1024
FIRST_RETRY_SECONDS = 1.0
LONGEST_RETRY_SECONDS = 60.0

DISCORD_EPOCH_MS = 1_420_070_400_000
"""Discord counts the time inside every ID from the start of 2015."""

# What the bot asks to hear over the gateway: messages in servers, messages
# sent to it directly, and the words of both.
GUILD_MESSAGES, DIRECT_MESSAGES, MESSAGE_CONTENT = 1 << 9, 1 << 12, 1 << 15
INTENTS = GUILD_MESSAGES | DIRECT_MESSAGES | MESSAGE_CONTENT
# Either of these on the application means it may read what people write.
CAN_READ_WORDS = (1 << 18) | (1 << 19)
# View Channels, Send Messages and Read Message History.
PERMISSIONS = (1 << 10) | (1 << 11) | (1 << 16)

DISPATCH, HEARTBEAT, IDENTIFY, RESUME, RECONNECT, INVALID_SESSION, HELLO, HEARTBEAT_ACK = (
    0,
    1,
    2,
    6,
    7,
    9,
    10,
    11,
)
BAD_TOKEN_CLOSE, WORDS_NOT_ALLOWED_CLOSE = 4004, 4014
# Discord closed the connection for a reason that trying again cannot mend.
FATAL_CLOSES = frozenset({4004, 4010, 4011, 4012, 4013, 4014})
# After these the conversation cannot be picked up where it stopped.
FRESH_START_CLOSES = frozenset({1000, 1001, 4007, 4009})

COMPONENTS_ONLY = 1 << 15
"""The mark on a message built from parts, each with its own text and buttons."""
TEXT, ROW, BUTTON, TEXT_INPUT, LABEL = 10, 1, 2, 4, 18
PRIMARY, SECONDARY = 1, 2
PARAGRAPH = 2
BUTTONS_IN_A_ROW = 5
LONGEST_CUSTOM_ID = 100
LONGEST_BUTTON_LABEL = 80
LONGEST_FORM_TITLE = 45
LONGEST_FORM_LABEL = 45
LONGEST_FORM_HINT = 100
LONGEST_PLAIN_MESSAGE = 2000
PRESSED, FORM_SENT = 3, 5
ACKNOWLEDGE, SHOW_FORM = 6, 9
WRITTEN_BOX = "written"
# Kinds of message a person writes: an ordinary one, and a reply to another.
PERSON_MESSAGES = frozenset({0, 19})
NO_PINGS: dict[str, list[str]] = {"parse": []}

FIX_SIGN_IN = (
    "On the app's Bot page, press Reset Token, copy the new token, and run "
    "`hygienebot connect discord` again."
)
FIX_WORDS = (
    "On the app's Bot page, under Privileged Gateway Intents, switch on Message Content "
    "Intent and save. Then test again."
)
FIX_INVITE = "Run `hygienebot discord invite` and open the link it prints to add the bot."
FIX_CHANNEL_ACCESS = (
    "In that channel's settings, give the bot View Channel, Send Messages and Read Message History."
)
FIX_CHANNEL_ID = (
    "Check the channel ID given to `hygienebot team set`. With Developer Mode on, "
    "right-click the channel and choose Copy Channel ID."
)
FIX_DIRECT_MESSAGES = (
    "They must share a server with the bot and allow direct messages from its members: "
    "the server's menu, Privacy Settings, Direct Messages."
)
FIX_NETWORK = "Check the network connection of the machine the bot runs on."
TOO_LATE = ("The press came too long ago to show a form for it.", "Press again.")

# What Discord's error codes mean for the person setting the bot up.
KNOWN_ERRORS: dict[int, tuple[str, str]] = {
    10003: ("Discord has no channel with that ID that the bot can see.", FIX_CHANNEL_ID),
    10013: ("Discord has no user with that ID.", DISCORD.member_id_help),
    10062: TOO_LATE,
    40060: TOO_LATE,
    50001: ("The bot cannot see that channel.", FIX_CHANNEL_ACCESS),
    50007: ("Discord would not deliver a direct message to that person.", FIX_DIRECT_MESSAGES),
    50013: ("The bot lacks a permission in that channel.", FIX_CHANNEL_ACCESS),
    50033: ("A bot cannot receive a direct message.", "Choose a person."),
    50278: ("Discord would not deliver a direct message to that person.", FIX_DIRECT_MESSAGES),
}


class DiscordRefused(PortError):
    """Discord answered, and the answer was no. `code` is Discord's own number for the reason."""

    def __init__(self, message: str, fix: str | None = None, *, code: int = 0) -> None:
        super().__init__(message, fix)
        self.code = code


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


# --- time ------------------------------------------------------------------------------


def id_time(snowflake: object) -> datetime | None:
    """The moment one of Discord's IDs was made, or None when it is not one."""
    if not (isinstance(snowflake, str) and snowflake.isascii() and snowflake.isdigit()):
        return None
    try:
        return datetime.fromtimestamp(0, UTC) + timedelta(
            milliseconds=(int(snowflake) >> 22) + DISCORD_EPOCH_MS
        )
    except OverflowError:
        return None


def time_id(moment: datetime) -> str:
    """The smallest ID Discord could have made at this moment."""
    since_epoch = moment.astimezone(UTC) - datetime.fromtimestamp(0, UTC)
    milliseconds = since_epoch // timedelta(milliseconds=1) - DISCORD_EPOCH_MS
    return str(max(milliseconds, 0) << 22)


def _stamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment.astimezone(UTC) if moment.tzinfo else None


# --- reading messages ------------------------------------------------------------------

# Discord writes a mention, a channel, an emoji or a date between angle brackets.
MARKUP = re.compile(r"<(@[!&]?|#|a?:(\w+):|t:)(-?\d+)(?::[a-zA-Z])?>")


def _readable(markup: re.Match[str]) -> str:
    sign, emoji, number = markup.group(1), markup.group(2), markup.group(3)
    if emoji:
        return f":{emoji}:"
    if sign == "#":
        return f"#{number}"
    if sign == "t:":
        try:
            return datetime.fromtimestamp(int(number), UTC).strftime("%Y-%m-%d %H:%M UTC")
        except (OverflowError, OSError, ValueError):
            return number
    return f"@{number}"


def plain(text: str) -> str:
    """A message's words as plain text, from the way Discord stores them.

    A mention becomes @ and the member's ID, a channel # and its ID, an emoji
    its name and a date the date.
    """
    return MARKUP.sub(_readable, text)


def written(raw: object) -> ChannelMessage | None:
    """A message a person wrote, from Discord's description of it. None for anything else."""
    data = _dict(raw)
    author = _dict(data.get("author"))
    if data.get("type") not in PERSON_MESSAGES or author.get("bot") or data.get("webhook_id"):
        return None
    channel, author_id, ts = (
        _text(data.get("channel_id")),
        _text(author.get("id")),
        _text(data.get("id")),
    )
    at = id_time(ts)
    words = plain(_text(data.get("content")))
    if not (channel and author_id and at is not None and words.strip()):
        return None
    return ChannelMessage(
        channel=channel,
        author_id=author_id,
        text=words,
        ts=ts,
        at=at,
        changed_at=_stamp(data.get("edited_timestamp")),
    )


def channel_event(name: str, raw: object) -> ChannelEvent | None:
    """What one of Discord's message events says happened to a person's message.

    None for everything else, and for anything a bot posted, this bot included.
    """
    data = _dict(raw)
    # Only a message in a server carries the server's ID.
    direct = "guild_id" not in data
    if name == "MESSAGE_DELETE":
        channel, ts = _text(data.get("channel_id")), _text(data.get("id"))
        at = id_time(ts)
        if not channel or at is None:
            return None
        gone = ChannelMessage(channel=channel, author_id="", text="", ts=ts, at=at)
        return ChannelEvent("deleted", gone, direct)
    message = written(data)
    if message is None:
        return None
    if name == "MESSAGE_CREATE":
        return ChannelEvent("posted", message, direct)
    # Discord also reports a change when it adds a link preview. Only a change
    # with an edit time is the author's own.
    if name == "MESSAGE_UPDATE" and message.changed_at is not None:
        return ChannelEvent("edited", message, direct)
    return None


# --- writing messages ------------------------------------------------------------------


def custom_id(action_id: str, value: str) -> str:
    """A button's id and its value as the one name Discord keeps for a button."""
    joined = f"{action_id} {value}"
    if " " in action_id or len(joined) > LONGEST_CUSTOM_ID:
        raise PortError("A button carries more than Discord lets a button carry.")
    return joined


def _rows(actions: Sequence[ChatAction]) -> list[dict[str, Any]]:
    buttons = [
        {
            "type": BUTTON,
            "style": PRIMARY if action.primary else SECONDARY,
            "label": action.label[:LONGEST_BUTTON_LABEL],
            "custom_id": custom_id(action.id, action.value),
        }
        for action in actions
    ]
    return [
        {"type": ROW, "components": buttons[start : start + BUTTONS_IN_A_ROW]}
        for start in range(0, len(buttons), BUTTONS_IN_A_ROW)
    ]


def message_body(text: str, parts: Sequence[MessagePart] = ()) -> dict[str, Any]:
    """A message built from parts: each part's text, then its buttons, five to a row.

    Without parts, the text alone. Nobody is pinged by anything in it.
    """
    components: list[dict[str, Any]] = []
    for part in parts or (MessagePart(text),):
        components.append({"type": TEXT, "content": part.text})
        components.extend(_rows(part.actions))
    return {"flags": COMPONENTS_ONLY, "components": components, "allowed_mentions": NO_PINGS}


def pieces(text: str, longest: int = LONGEST_PLAIN_MESSAGE) -> list[str]:
    """A long text as messages short enough for Discord, cut between lines where it can be."""
    found: list[str] = []
    rest = text
    while len(rest) > longest:
        cut = rest.rfind("\n", 0, longest + 1)
        cut = cut if cut > 0 else longest
        found.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    return [*found, rest] if rest or not found else found


def form_reply(form: ChatForm) -> dict[str, Any]:
    """A form as the answer to a press. What is written in its box may be left empty."""
    box: dict[str, Any] = {
        "type": LABEL,
        "label": form.label[:LONGEST_FORM_LABEL],
        "component": {
            "type": TEXT_INPUT,
            "custom_id": WRITTEN_BOX,
            "style": PARAGRAPH,
            "required": False,
            "max_length": max(1, min(form.longest, 4000)),
        },
    }
    if form.hint:
        box["description"] = form.hint[:LONGEST_FORM_HINT]
    return {
        "type": SHOW_FORM,
        "data": {
            "custom_id": custom_id(form.id, form.value),
            "title": form.title[:LONGEST_FORM_TITLE],
            "components": [{"type": TEXT, "content": form.text}, box],
        },
    }


@dataclass(frozen=True)
class Interaction:
    """A press or a sent form, as it arrives: what Discord calls it, and what it carries."""

    id: str
    token: str
    kind: int
    name: str
    value: str
    user_id: str
    written: str = ""


def _written_in(components: object) -> str:
    """What was typed into a form's box, wherever Discord nests it."""
    for component in _list(components):
        inside = _dict(component)
        if inside.get("type") == TEXT_INPUT:
            return _text(inside.get("value"))
        nested = [inside["component"]] if "component" in inside else inside.get("components")
        found = _written_in(nested)
        if found:
            return found
    return ""


def interaction(raw: object) -> Interaction | None:
    """A press on a button or a sent form, from Discord's description. None for anything else."""
    data = _dict(raw)
    kind = data.get("type")
    if kind not in (PRESSED, FORM_SENT):
        return None
    inner = _dict(data.get("data"))
    # In a server the person comes wrapped in their membership of it.
    user = _dict(_dict(data.get("member")).get("user")) or _dict(data.get("user"))
    name, _, value = _text(inner.get("custom_id")).partition(" ")
    found = Interaction(
        id=_text(data.get("id")),
        token=_text(data.get("token")),
        kind=PRESSED if kind == PRESSED else FORM_SENT,
        name=name,
        value=value,
        user_id=_text(user.get("id")),
        written=_written_in(inner.get("components")) if kind == FORM_SENT else "",
    )
    return found if found.id and found.token and found.name and found.user_id else None


# --- the gateway -----------------------------------------------------------------------


class GatewayClosed(Exception):
    """Discord closed the connection. `code` is its reason."""

    def __init__(self, code: int) -> None:
        super().__init__(f"closed with {code}")
        self.code = code


class GatewayLost(Exception):
    """The connection to the gateway broke, or never said what it should."""


class Wire(Protocol):
    """One open connection to the gateway."""

    def send(self, payload: dict[str, Any]) -> None: ...

    def receive(self, timeout: float) -> dict[str, Any] | None:
        """The next thing Discord says, or None when it says nothing in time."""
        ...


OpenWire = Callable[[str], AbstractContextManager[Wire]]


class _SocketWire:
    def __init__(self, session: Any) -> None:
        self._session = session

    def send(self, payload: dict[str, Any]) -> None:
        try:
            self._session.send_json(payload)
        except WebSocketDisconnect as closed:
            raise GatewayClosed(closed.code) from closed
        except (HTTPXWSException, httpx2.HTTPError, OSError) as error:
            raise GatewayLost(type(error).__name__) from error

    def receive(self, timeout: float) -> dict[str, Any] | None:
        try:
            return _dict(self._session.receive_json(timeout=timeout))
        except TimeoutError:
            return None
        except WebSocketDisconnect as closed:
            raise GatewayClosed(closed.code) from closed
        except (HTTPXWSException, httpx2.HTTPError, OSError, ValueError) as error:
            raise GatewayLost(type(error).__name__) from error


@contextmanager
def open_wire(url: str) -> Iterator[Wire]:
    """Connect out to the gateway."""
    try:
        with httpx2.websocket(
            url, max_message_size_bytes=LARGEST_GATEWAY_MESSAGE, timeout=REQUEST_SECONDS
        ) as session:
            yield _SocketWire(session)
    except WebSocketDisconnect as closed:
        raise GatewayClosed(closed.code) from closed
    except (HTTPXWSException, httpx2.HTTPError, OSError) as error:
        raise GatewayLost(type(error).__name__) from error


def _sign_in(token: str) -> dict[str, Any]:
    return {
        "op": IDENTIFY,
        "d": {
            "token": token,
            "intents": INTENTS,
            "properties": {"os": sys.platform, "browser": "hygienebot", "device": "hygienebot"},
        },
    }


def _greeting(wire: Wire) -> float:
    """Wait for Discord's greeting and return how often it wants a heartbeat, in seconds."""
    hello = wire.receive(GREETING_SECONDS)
    interval = _dict(hello.get("d") if hello else None).get("heartbeat_interval")
    if hello is None or hello.get("op") != HELLO or not isinstance(interval, int | float):
        raise GatewayLost("no greeting")
    return max(float(interval) / 1000, 0.01)


def greet_once(token: str, open_: OpenWire = open_wire, url: str = GATEWAY_URL) -> None:
    """Connect to the gateway, sign in, wait until Discord says the bot is ready, and leave.

    This is the whole path a message will later travel.
    """
    with open_(url) as wire:
        _greeting(wire)
        wire.send(_sign_in(token))
        deadline = time.monotonic() + GREETING_SECONDS
        while (left := deadline - time.monotonic()) > 0:
            said = wire.receive(left)
            if said is not None and said.get("op") == DISPATCH and said.get("t") == "READY":
                return
            if said is not None and said.get("op") == INVALID_SESSION:
                break
    raise GatewayLost("never ready")


def closed_for_good(code: int) -> PortError:
    """Why a connection Discord closed cannot be opened again as things are."""
    if code == BAD_TOKEN_CLOSE:
        return PortError("Discord did not accept the bot token.", FIX_SIGN_IN)
    if code == WORDS_NOT_ALLOWED_CLOSE:
        return PortError(
            "Discord will not let the bot read what people write: the Message Content "
            "Intent is switched off.",
            FIX_WORDS,
        )
    return PortError(f"Discord closed the connection and will not take it back ({code}).")


class Gateway:
    """Holds the gateway connection open on a thread of its own, and opens it again when it drops.

    A connection that stops answering heartbeats is taken for dead and replaced,
    and the conversation is picked up where it stopped, so nothing sent in
    between is lost.
    """

    def __init__(
        self,
        token: str,
        on_dispatch: Callable[[str, dict[str, Any]], None],
        *,
        open_: OpenWire = open_wire,
        url: str = GATEWAY_URL,
        first_retry: float = FIRST_RETRY_SECONDS,
    ) -> None:
        self._token = token
        self._on_dispatch = on_dispatch
        self._open = open_
        self._url = url
        self._first_retry = first_retry
        self._closed = threading.Event()
        self._session = ""
        self._resume_url = ""
        self._seq: int | None = None
        self.ready = threading.Event()
        self.failed: PortError | None = None
        self._thread = threading.Thread(target=self._run, name="discord-gateway", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._closed.set()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        wait = self._first_retry
        while not self._closed.is_set():
            self.ready.clear()
            try:
                with self._open(self._resume_url or self._url) as wire:
                    self._converse(wire)
            except GatewayClosed as closed:
                if closed.code in FATAL_CLOSES:
                    self.failed = closed_for_good(closed.code)
                    logger.error("%s %s", self.failed, self.failed.fix or "")
                    return
                if closed.code in FRESH_START_CLOSES:
                    self._forget()
            except GatewayLost:
                pass
            except Exception:
                # Whatever went wrong inside a handler must not end the listening.
                logger.exception("The Discord connection stopped on an unexpected error")
            if self.ready.is_set():
                wait = self._first_retry
            if self._closed.wait(wait):
                return
            wait = min(wait * 2, LONGEST_RETRY_SECONDS)

    def _forget(self) -> None:
        self._session, self._resume_url, self._seq = "", "", None

    def _converse(self, wire: Wire) -> None:
        """Talk over one connection until it has to be replaced."""
        interval = _greeting(wire)
        if self._session:
            resume = {"token": self._token, "session_id": self._session, "seq": self._seq}
            wire.send({"op": RESUME, "d": resume})
        else:
            wire.send(_sign_in(self._token))
        next_beat = time.monotonic() + interval
        answered = True
        while not self._closed.is_set():
            now = time.monotonic()
            if now >= next_beat:
                if not answered:
                    return  # Discord has gone quiet. Open a new connection.
                wire.send({"op": HEARTBEAT, "d": self._seq})
                answered, next_beat = False, now + interval
            said = wire.receive(min(max(next_beat - now, 0.01), 1.0))
            if said is None:
                continue
            op = said.get("op")
            if op == DISPATCH:
                seq, name, data = said.get("s"), _text(said.get("t")), _dict(said.get("d"))
                self._seq = seq if isinstance(seq, int) else self._seq
                if name == "READY":
                    self._session = _text(data.get("session_id"))
                    again = _text(data.get("resume_gateway_url")).rstrip("/")
                    self._resume_url = f"{again}/{GATEWAY_QUERY}" if again else ""
                if name in ("READY", "RESUMED"):
                    self.ready.set()
                self._on_dispatch(name, data)
            elif op == HEARTBEAT:
                next_beat = now
                answered = True
            elif op == HEARTBEAT_ACK:
                answered = True
            elif op == RECONNECT:
                return
            elif op == INVALID_SESSION:
                if said.get("d") is not True:
                    self._forget()
                return


# --- the connector ---------------------------------------------------------------------


@dataclass
class _Press:
    """A press Discord is still waiting to have answered."""

    token: str
    answered: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


class _Listening:
    def __init__(self, gateway: Gateway, workers: ThreadPoolExecutor) -> None:
        self.gateway = gateway
        self._workers = workers

    def close(self) -> None:
        self.gateway.close()
        self._workers.shutdown(wait=False, cancel_futures=True)


class DiscordChat:
    kind = DISCORD

    def __init__(
        self,
        bot_token: str,
        *,
        base_url: str = DISCORD_API,
        transport: httpx2.BaseTransport | None = None,
        open_gateway: OpenWire = open_wire,
        gateway_url: str = GATEWAY_URL,
        acknowledge_after: float = ACKNOWLEDGE_AFTER_SECONDS,
    ) -> None:
        self._token = bot_token
        self._client = httpx2.Client(
            base_url=base_url,
            headers={"Authorization": f"Bot {bot_token}"},
            timeout=REQUEST_SECONDS,
            transport=transport,
        )
        self._open_gateway = open_gateway
        self._gateway_url = gateway_url
        self._acknowledge_after = acknowledge_after
        self._presses: dict[str, _Press] = {}

    # --- the port --------------------------------------------------------------

    async def identity(self) -> ChatIdentity:
        me = _dict(await self._ask("GET", "/users/@me"))
        servers = _list(await self._ask("GET", "/users/@me/guilds"))
        return ChatIdentity(
            bot_user_id=_text(me.get("id")),
            bot_name=_text(me.get("global_name")) or _text(me.get("username")),
            workspace=_server_names(servers),
        )

    async def send_direct_message(
        self, user_id: str, text: str, *, parts: Sequence[MessagePart] = ()
    ) -> SentMessage:
        opened = _dict(await self._ask("POST", "/users/@me/channels", {"recipient_id": user_id}))
        channel = _text(opened.get("id"))
        if not channel:
            raise PortError("Discord opened the conversation but did not say where it is.")
        if parts:
            bodies = [message_body(text, parts)]
        else:
            bodies = [{"content": piece, "allowed_mentions": NO_PINGS} for piece in pieces(text)]
        posted: dict[str, Any] = {}
        for body in bodies:
            posted = _dict(await self._ask("POST", f"/channels/{channel}/messages", body))
        return SentMessage(
            to_user_id=user_id, text=text, ts=_text(posted.get("id")), channel=channel
        )

    async def post_in_channel(self, channel: str, text: str) -> None:
        for piece in pieces(text):
            body = {"content": piece, "allowed_mentions": NO_PINGS}
            await self._ask("POST", f"/channels/{channel}/messages", body)

    async def update_message(
        self, channel: str, ts: str, text: str, *, parts: Sequence[MessagePart] = ()
    ) -> None:
        body = message_body(text, parts)
        await self._ask("PATCH", f"/channels/{channel}/messages/{ts}", body)

    async def open_form(self, trigger: str, form: ChatForm) -> None:
        press = self._presses.get(trigger)
        if press is None:
            raise PortError(*TOO_LATE)
        await asyncio.to_thread(self._answer, trigger, press, form_reply(form))

    async def channel_history(self, channel: str, since: datetime) -> list[ChannelMessage]:
        found: dict[str, ChannelMessage] = {}
        after = time_id(since)
        for _page in range(MAX_PAGES):
            query = {"after": after, "limit": PAGE_SIZE}
            batch = _list(await self._ask("GET", f"/channels/{channel}/messages", params=query))
            for raw in batch:
                message = written(raw)
                if message is not None and message.at > since:
                    found.setdefault(message.ts, message)
            ids = [int(_text(_dict(raw).get("id")) or 0) for raw in batch]
            if len(batch) < PAGE_SIZE or not ids:
                return sorted(found.values(), key=lambda message: (message.at, int(message.ts)))
            after = str(max(ids))
        raise PortError("Discord listed more of the channel's history than the bot reads at once.")

    def listen(
        self,
        on_action: Callable[[str, str, str, str], None],
        on_event: Callable[[ChannelEvent], None] | None = None,
        on_form: Callable[[str, str, str, str], None] | None = None,
    ) -> _Listening:
        """Hold the gateway connection open and pass on what arrives over it.

        A press or a sent form is handed to a worker thread, so slow work
        behind one never holds up the connection. The trigger that comes with
        a press shows a form only for about two seconds: after that the press
        has been acknowledged, and Discord takes one answer to a press.
        """
        workers = ThreadPoolExecutor(max_workers=8, thread_name_prefix="discord-answer")

        def pressed(what: Interaction) -> None:
            press = self._presses.setdefault(what.id, _Press(what.token))
            late = threading.Timer(self._acknowledge_after, self._acknowledge, (what.id, press))
            late.daemon = True
            late.start()
            try:
                on_action(what.name, what.value, what.user_id, what.id)
            except Exception:
                logger.exception("Acting on a press in Discord stopped on an unexpected error")
            finally:
                late.cancel()
                self._acknowledge(what.id, press)
                self._presses.pop(what.id, None)

        def sent(what: Interaction) -> None:
            # Told at once that the form arrived, before any work starts. That closes it.
            self._acknowledge(what.id, _Press(what.token))
            if on_form is None:
                return
            try:
                on_form(what.name, what.value, what.user_id, what.written)
            except Exception:
                logger.exception("Acting on a form from Discord stopped on an unexpected error")

        def on_dispatch(name: str, data: dict[str, Any]) -> None:
            if name == "INTERACTION_CREATE":
                what = interaction(data)
                if what is not None:
                    workers.submit(pressed if what.kind == PRESSED else sent, what)
                return
            happened = channel_event(name, data)
            if happened is not None and on_event is not None:
                on_event(happened)

        gateway = Gateway(self._token, on_dispatch, open_=self._open_gateway, url=self._gateway_url)
        gateway.start()
        return _Listening(gateway, workers)

    # --- setting up ------------------------------------------------------------

    async def invite_url(self) -> str:
        """The link that adds the bot to a server, with the three permissions it needs."""
        app = _dict(await self._ask("GET", "/applications/@me"))
        app_id = _text(app.get("id"))
        if not app_id:
            raise PortError("Discord did not say which application the token belongs to.")
        return (
            "https://discord.com/oauth2/authorize"
            f"?client_id={app_id}&scope=bot&permissions={PERMISSIONS}"
        )

    async def check(self) -> Health:
        """Prove the token works, the bot may read words, it is in a server, and it connects."""
        try:
            me = _dict(await self._ask("GET", "/users/@me"))
            app = _dict(await self._ask("GET", "/applications/@me"))
            servers = _list(await self._ask("GET", "/users/@me/guilds"))
        except PortError as error:
            return Health.failing(str(error), error.fix or FIX_SIGN_IN)
        name = _text(me.get("global_name")) or _text(me.get("username"))
        flags = app.get("flags")
        if not (isinstance(flags, int) and flags & CAN_READ_WORDS):
            return Health.failing(
                "Discord accepted the bot token, but the bot may not read what people write.",
                FIX_WORDS,
            )
        if not servers:
            return Health.failing(
                "Discord accepted the bot token, but the bot is in no server yet.", FIX_INVITE
            )
        try:
            await asyncio.to_thread(greet_once, self._token, self._open_gateway, self._gateway_url)
        except GatewayClosed as closed:
            problem = closed_for_good(closed.code)
            return Health.failing(
                f"The bot token works, but the gateway did not connect. {problem}",
                problem.fix or FIX_NETWORK,
            )
        except GatewayLost:
            return Health.failing(
                "The bot token works, but the gateway did not connect.",
                "Try again. If it keeps happening, check that nothing between the bot and "
                "Discord blocks WebSocket connections.",
            )
        return Health.ok(f"Connected to {_server_names(servers)} as {name}. The gateway connects.")

    # --- internals -------------------------------------------------------------

    def _acknowledge(self, trigger: str, press: _Press) -> None:
        """Tell Discord a press arrived, unless it has had its answer already."""
        try:
            self._answer(trigger, press, {"type": ACKNOWLEDGE}, late_is_fine=True)
        except PortError as error:
            logger.warning("Discord was not told that a press arrived. %s", error)

    def _answer(
        self, trigger: str, press: _Press, reply: dict[str, Any], *, late_is_fine: bool = False
    ) -> None:
        with press.lock:
            if press.answered:
                if late_is_fine:
                    return
                raise PortError(*TOO_LATE)
            self._request("POST", f"/interactions/{trigger}/{press.token}/callback", reply)
            press.answered = True

    async def _ask(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        params: dict[str, Any] | None = None,
    ) -> object:
        return await asyncio.to_thread(self._request, method, path, body, params)

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> object:
        """Make one call to Discord and put its failure in plain words."""
        waited = 0.0
        while True:
            try:
                reply = self._client.request(method, path, json=body, params=params)
            except httpx2.TimeoutException as error:
                raise PortError("Discord did not answer in time.", "Try again.") from error
            except (httpx2.HTTPError, OSError) as error:
                raise PortError(
                    f"Discord could not be reached ({type(error).__name__}).", FIX_NETWORK
                ) from error
            try:
                said = reply.json() if reply.content else {}
            except ValueError:
                said = {}
            if reply.status_code == httpx2.codes.TOO_MANY_REQUESTS:
                pause = _dict(said).get("retry_after")
                pause = float(pause) if isinstance(pause, int | float) else LONGEST_WAIT_SECONDS
                if waited + pause > LONGEST_WAIT_SECONDS:
                    raise DiscordRefused(
                        "Discord asked the bot to slow down.", "Wait a minute, then try again."
                    )
                time.sleep(pause)
                waited += pause
                continue
            if reply.status_code == httpx2.codes.UNAUTHORIZED:
                raise DiscordRefused("Discord did not accept the bot token.", FIX_SIGN_IN)
            if reply.is_success:
                return said
            code = _dict(said).get("code")
            code = code if isinstance(code, int) else 0
            if code in KNOWN_ERRORS:
                summary, fix = KNOWN_ERRORS[code]
                raise DiscordRefused(summary, fix, code=code)
            raise DiscordRefused(
                f"Discord refused the request ({code or reply.status_code}).", code=code
            )


def _server_names(servers: Sequence[object]) -> str:
    names = [_text(_dict(server).get("name")) for server in servers]
    names = [name for name in names if name]
    if not names:
        return "no server"
    return names[0] if len(names) == 1 else f"{len(names)} servers"
