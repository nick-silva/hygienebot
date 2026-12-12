"""The Discord connection, against a stand-in for Discord's HTTP API and its gateway.

Nothing here reaches Discord. The connector has not been run against the real
service yet, and docs/connections.md says so.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest

from hygienebot import cli
from hygienebot.chatkinds import DISCORD, SLACK
from hygienebot.clock import FixedClock
from hygienebot.config import Settings
from hygienebot.connectors import discord
from hygienebot.connectors.base import HealthStatus
from hygienebot.connectors.discord import (
    DiscordChat,
    Gateway,
    GatewayClosed,
    GatewayLost,
    Wire,
)
from hygienebot.connectors.factory import Misconfigured, connectors_from_env
from hygienebot.connectors.registry import default_registry
from hygienebot.ports import (
    ChannelEvent,
    ChatAction,
    ChatForm,
    ChatListener,
    ChatPort,
    MessagePart,
    PortError,
)
from hygienebot.runtime import Runtime
from hygienebot.services.flow import ProposalFlow, comment
from hygienebot.services.proposals import ProposalState
from hygienebot.services.team import go_live_announcement
from tests.samples import TOKENS
from tests.test_flow import DONE, REVIEW, UNOWNED, World
from tests.test_serve import Install

pytestmark = pytest.mark.anyio

# Shaped like a bot token, and built at run time so that no token sits in this file.
TOKEN = next(value for rule, _what, value in TOKENS if rule == "discord-bot-token")
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
CHANNEL = "200000000000000001"
PRIYA = "300000000000000001"
BOT = "400000000000000001"
# Where the answer to a press goes, and to a sent form.
PRESS_REPLY = "/interactions/900/p900/callback"
FORM_REPLY = "/interactions/901/f901/callback"


def message_id(at: datetime) -> str:
    return discord.time_id(at)


def message(
    text: str, *, at: datetime = T0, author: str = PRIYA, **more: object
) -> dict[str, object]:
    return {
        "id": message_id(at),
        "channel_id": CHANNEL,
        "type": 0,
        "content": text,
        "author": {"id": author},
        "edited_timestamp": None,
        **more,
    }


# --- reading -----------------------------------------------------------------------------


def test_an_id_carries_the_moment_it_was_made() -> None:
    assert discord.id_time(message_id(T0)) == T0
    assert discord.id_time("not-an-id") is None
    assert discord.id_time(None) is None


def test_markup_is_read_as_plain_text() -> None:
    said = "<@300000000000000001> moved <#200000000000000001> <:done:123456> <@&55> <t:0:R>"

    assert discord.plain(said) == (
        "@300000000000000001 moved #200000000000000001 :done: @55 1970-01-01 00:00 UTC"
    )


def test_only_what_a_person_wrote_counts_as_a_message() -> None:
    wrote = discord.written(message("ATL-12 is done"))
    assert wrote is not None
    assert (wrote.channel, wrote.author_id, wrote.text, wrote.at) == (
        CHANNEL,
        PRIYA,
        "ATL-12 is done",
        T0,
    )
    assert wrote.changed_at is None

    assert (
        discord.written(message("hello", author=BOT) | {"author": {"id": BOT, "bot": True}}) is None
    )
    assert discord.written(message("joined", type=7)) is None
    assert discord.written(message("from a hook", webhook_id="1")) is None
    assert discord.written(message("   ")) is None
    assert discord.written("nonsense") is None
    assert discord.written(message("a reply", type=19)) is not None


def test_events_say_what_happened_to_a_message() -> None:
    posted = discord.channel_event("MESSAGE_CREATE", message("done") | {"guild_id": "1"})
    assert posted is not None
    assert (posted.kind, posted.direct, posted.message.text) == ("posted", False, "done")

    direct = discord.channel_event("MESSAGE_CREATE", message("Sam: ATL-20 is done"))
    assert direct is not None
    assert direct.direct is True

    edit = message("done now", edited_timestamp="2026-12-01T09:05:00+00:00") | {"guild_id": "1"}
    edited = discord.channel_event("MESSAGE_UPDATE", edit)
    assert edited is not None
    assert (edited.kind, edited.message.changed_at) == ("edited", T0 + timedelta(minutes=5))

    # A link preview arriving is not the author's edit.
    assert discord.channel_event("MESSAGE_UPDATE", message("done") | {"guild_id": "1"}) is None

    gone = discord.channel_event(
        "MESSAGE_DELETE", {"id": message_id(T0), "channel_id": CHANNEL, "guild_id": "1"}
    )
    assert gone is not None
    assert (gone.kind, gone.message.ts, gone.message.channel) == (
        "deleted",
        message_id(T0),
        CHANNEL,
    )
    assert discord.channel_event("TYPING_START", {"channel_id": CHANNEL}) is None


# --- writing -----------------------------------------------------------------------------


def test_a_message_is_built_from_parts_with_buttons_five_to_a_row() -> None:
    choices = tuple(
        ChatAction(f"proposal.choose.{n}", f"Status {n}", f"7|Status {n}") for n in range(4)
    )
    buttons = (
        *choices,
        ChatAction("proposal.reject", "None of these", "7"),
        ChatAction("proposal.mute", "Mute", "7"),
    )
    body = discord.message_body(
        "everything", [MessagePart("2 suggestions."), MessagePart("**ATL-12** Move it?", buttons)]
    )

    assert body["flags"] == discord.COMPONENTS_ONLY
    assert body["allowed_mentions"] == {"parse": []}
    assert "content" not in body
    kinds = [part["type"] for part in body["components"]]
    assert kinds == [discord.TEXT, discord.TEXT, discord.ROW, discord.ROW]
    first, second = body["components"][2], body["components"][3]
    assert [len(first["components"]), len(second["components"])] == [5, 1]
    assert first["components"][0] == {
        "type": discord.BUTTON,
        "style": discord.SECONDARY,
        "label": "Status 0",
        "custom_id": "proposal.choose.0 7|Status 0",
    }
    assert second["components"][0]["custom_id"] == "proposal.mute 7"


def test_a_button_that_carries_too_much_is_refused() -> None:
    with pytest.raises(PortError):
        discord.custom_id("proposal.choose.0", "7|" + "x" * 100)


def test_a_long_text_is_cut_between_lines() -> None:
    text = "\n".join(["a" * 900, "b" * 900, "c" * 900])

    cut = discord.pieces(text)

    assert cut == ["a" * 900 + "\n" + "b" * 900, "c" * 900]
    assert discord.pieces("short") == ["short"]
    assert all(len(piece) <= 2000 for piece in discord.pieces("x" * 4500))


FORM = ChatForm(
    id="proposal.reject.note",
    value="7",
    title="Reject this suggestion",
    text="**ATL-12**: In Progress → Done",
    label="What is the real status?",
    submit="Reject",
    hint="You can leave this empty.",
    longest=500,
)


def test_a_form_is_the_answer_to_a_press_and_its_box_may_stay_empty() -> None:
    reply = discord.form_reply(FORM)

    assert reply["type"] == discord.SHOW_FORM
    data = reply["data"]
    assert (data["custom_id"], data["title"]) == (
        "proposal.reject.note 7",
        "Reject this suggestion",
    )
    shown, box = data["components"]
    assert shown == {"type": discord.TEXT, "content": "**ATL-12**: In Progress → Done"}
    assert (box["type"], box["label"], box["description"]) == (
        discord.LABEL,
        "What is the real status?",
        "You can leave this empty.",
    )
    assert box["component"]["required"] is False
    assert box["component"]["max_length"] == 500


def press(custom: str = "proposal.accept 7", *, in_server: bool = True) -> dict[str, Any]:
    who: dict[str, Any] = (
        {"member": {"user": {"id": PRIYA}}} if in_server else {"user": {"id": PRIYA}}
    )
    return {"id": "900", "token": "p900", "type": 3, "data": {"custom_id": custom}, **who}


def test_a_press_and_a_sent_form_are_read_from_what_discord_sends() -> None:
    pressed = discord.interaction(press("proposal.choose.1 7|In Review"))
    assert pressed is not None
    assert (pressed.name, pressed.value, pressed.user_id, pressed.id) == (
        "proposal.choose.1",
        "7|In Review",
        PRIYA,
        "900",
    )
    assert discord.interaction(press(in_server=False)) is not None

    sent = discord.interaction(
        {
            "id": "901",
            "token": "f901",
            "type": 5,
            "user": {"id": PRIYA},
            "data": {
                "custom_id": "proposal.reject.note 7",
                "components": [
                    {"type": 10},
                    {
                        "type": 18,
                        "component": {"type": 4, "custom_id": "written", "value": "Still going"},
                    },
                ],
            },
        }
    )
    assert sent is not None
    assert (sent.kind, sent.name, sent.value, sent.written) == (
        discord.FORM_SENT,
        "proposal.reject.note",
        "7",
        "Still going",
    )
    assert discord.interaction({"id": "1", "token": "t", "type": 2}) is None
    assert discord.interaction(press() | {"token": ""}) is None


# --- the HTTP API ------------------------------------------------------------------------


class Api:
    """Stands in for Discord's HTTP API. Records each call and answers from a table."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.answers: dict[tuple[str, str], list[tuple[int, Any]]] = {}
        self.given(("GET", "/users/@me"), {"id": BOT, "username": "hygienebot"})
        self.given(("GET", "/applications/@me"), {"id": "500000000000000001", "flags": 1 << 19})
        self.given(("GET", "/users/@me/guilds"), [{"id": "1", "name": "Example Team"}])
        self.given(("POST", "/users/@me/channels"), {"id": "600"})
        self.given(("POST", "/channels/600/messages"), {"id": "700"})

    def given(self, call: tuple[str, str], body: Any, status: int = 200) -> None:
        self.answers.setdefault(call, []).append((status, body))

    def instead(self, call: tuple[str, str], body: Any, status: int = 200) -> None:
        self.answers[call] = [(status, body)]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == f"Bot {TOKEN}"
        path = request.url.path.removeprefix("/api/v10")
        sent = json.loads(request.content) if request.content else dict(request.url.params)
        self.calls.append((request.method, path, sent))
        answers = self.answers.get((request.method, path))
        if not answers:
            return httpx2.Response(404, json={"code": 0, "message": "404: Not Found"})
        status, body = answers.pop(0) if len(answers) > 1 else answers[0]
        return httpx2.Response(status, json=body)

    def made(self, method: str, path: str) -> list[Any]:
        return [sent for did, where, sent in self.calls if (did, where) == (method, path)]


class FakeWire:
    """One gateway connection that says what its script says, then nothing."""

    def __init__(self, script: Sequence[object]) -> None:
        self.script: deque[object] = deque(script)
        self.sent: list[dict[str, Any]] = []

    def send(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    def receive(self, timeout: float) -> dict[str, Any] | None:
        if not self.script:
            time.sleep(min(timeout, 0.005))
            return None
        said = self.script.popleft()
        if isinstance(said, Exception):
            raise said
        assert isinstance(said, dict)
        return said


class FakeGateway:
    """Hands out one scripted connection for each time the gateway is opened."""

    def __init__(self, *scripts: Sequence[object]) -> None:
        self.wires = [FakeWire(script) for script in scripts]
        self.opened: list[str] = []

    @contextmanager
    def __call__(self, url: str) -> Iterator[Wire]:
        self.opened.append(url)
        if len(self.opened) > len(self.wires):
            raise GatewayLost("nothing more is scripted")
        yield self.wires[len(self.opened) - 1]


def hello(interval_ms: int = 60_000) -> dict[str, Any]:
    return {"op": discord.HELLO, "d": {"heartbeat_interval": interval_ms}}


def dispatch(name: str, data: dict[str, Any], seq: int = 1) -> dict[str, Any]:
    return {"op": discord.DISPATCH, "t": name, "s": seq, "d": data}


READY = dispatch("READY", {"session_id": "session-1", "resume_gateway_url": "wss://resume.example"})


def chat(api: Api, gateway: FakeGateway | None = None, **more: Any) -> DiscordChat:
    return DiscordChat(
        TOKEN,
        transport=httpx2.MockTransport(api),
        open_gateway=gateway or FakeGateway([hello(), READY]),
        **more,
    )


def until(true: Callable[[], bool], seconds: float = 3.0) -> None:
    deadline = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < deadline, "waited too long"
        time.sleep(0.005)


def test_discord_fills_the_chat_port_and_can_listen() -> None:
    # The type checker holds the connector to both interfaces here.
    port: ChatPort = chat(Api())
    listener: ChatListener = chat(Api())

    assert port.kind is DISCORD
    assert callable(listener.listen)


async def test_a_direct_message_opens_the_conversation_and_posts_into_it() -> None:
    api = Api()
    accept = ChatAction("proposal.accept", "Accept", "7", primary=True)

    sent = await chat(api).send_direct_message(
        PRIYA, "Move it?", parts=[MessagePart("Move it?", (accept,))]
    )

    assert (sent.to_user_id, sent.channel, sent.ts) == (PRIYA, "600", "700")
    assert api.made("POST", "/users/@me/channels") == [{"recipient_id": PRIYA}]
    (body,) = api.made("POST", "/channels/600/messages")
    assert body["components"][1]["components"][0]["style"] == discord.PRIMARY

    await chat(api).send_direct_message(PRIYA, "Hello @everyone")
    assert api.made("POST", "/channels/600/messages")[-1] == {
        "content": "Hello @everyone",
        "allowed_mentions": {"parse": []},
    }


async def test_a_message_is_replaced_and_a_channel_is_written_in() -> None:
    api = Api()
    api.given(("PATCH", "/channels/600/messages/700"), {"id": "700"})
    api.given(("POST", f"/channels/{CHANNEL}/messages"), {"id": "701"})

    await chat(api).update_message("600", "700", "Done.", parts=[MessagePart("Done.")])
    await chat(api).post_in_channel(CHANNEL, "Hello.")

    (replaced,) = api.made("PATCH", "/channels/600/messages/700")
    assert replaced["components"] == [{"type": discord.TEXT, "content": "Done."}]
    assert api.made("POST", f"/channels/{CHANNEL}/messages") == [
        {"content": "Hello.", "allowed_mentions": {"parse": []}}
    ]


async def test_history_is_read_page_by_page_oldest_first() -> None:
    api = Api()
    path = ("GET", f"/channels/{CHANNEL}/messages")
    full = [message(f"note {n}", at=T0 + timedelta(seconds=n)) for n in range(1, 101)]
    # Discord hands each page out newest first.
    api.given(path, list(reversed(full)))
    api.given(
        path,
        [
            message("last", at=T0 + timedelta(seconds=200)),
            message("bot", author=BOT) | {"author": {"id": BOT, "bot": True}},
        ],
    )

    found = await chat(api).channel_history(CHANNEL, T0)

    assert len(found) == 101
    assert [found[0].text, found[-1].text] == ["note 1", "last"]
    first, second = api.made("GET", f"/channels/{CHANNEL}/messages")
    assert first == {"after": message_id(T0), "limit": "100"}
    assert second["after"] == message_id(T0 + timedelta(seconds=100))


async def test_discords_refusals_are_put_in_plain_words_with_a_fix() -> None:
    api = Api()
    api.instead(("POST", "/channels/600/messages"), {"code": 50007, "message": "no"}, 403)
    with pytest.raises(PortError) as cannot:
        await chat(api).send_direct_message(PRIYA, "Hello")
    assert str(cannot.value) == "Discord would not deliver a direct message to that person."
    assert cannot.value.fix is not None
    assert "Privacy Settings" in cannot.value.fix

    api.instead(("GET", "/users/@me"), {"code": 0, "message": "401: Unauthorized"}, 401)
    with pytest.raises(PortError) as refused:
        await chat(api).identity()
    assert str(refused.value) == "Discord did not accept the bot token."
    assert TOKEN not in str(refused.value) + (refused.value.fix or "")

    api.instead(("GET", "/users/@me"), {"code": 12345, "message": "odd"}, 400)
    with pytest.raises(PortError, match=r"Discord refused the request \(12345\)\."):
        await chat(api).identity()


async def test_a_short_wait_is_waited_out_and_a_long_one_is_reported() -> None:
    api = Api()
    api.answers[("GET", "/users/@me")] = [
        (429, {"message": "slow down", "retry_after": 0.01, "global": False}),
        (200, {"id": BOT, "username": "hygienebot"}),
    ]
    assert (await chat(api).identity()).bot_name == "hygienebot"

    api.instead(("GET", "/users/@me"), {"message": "slow down", "retry_after": 60.0}, 429)
    with pytest.raises(PortError, match="slow down"):
        await chat(api).identity()


async def test_a_network_failure_is_reported_without_detail() -> None:
    def down(_request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route to a private host name")

    broken = DiscordChat(TOKEN, transport=httpx2.MockTransport(down))
    with pytest.raises(PortError) as problem:
        await broken.identity()
    assert str(problem.value) == "Discord could not be reached (ConnectError)."


# --- the health check --------------------------------------------------------------------


async def test_the_check_proves_the_token_the_intent_a_server_and_the_gateway() -> None:
    gateway = FakeGateway([hello(), READY])

    health = await chat(Api(), gateway).check()

    assert health.status is HealthStatus.OK
    assert health.summary == "Connected to Example Team as hygienebot. The gateway connects."
    (wire,) = gateway.wires
    (signed_in,) = wire.sent
    assert signed_in["op"] == discord.IDENTIFY
    assert signed_in["d"]["intents"] == discord.INTENTS


async def test_the_check_names_what_is_missing_and_how_to_mend_it() -> None:
    api = Api()
    api.instead(("GET", "/applications/@me"), {"id": "5", "flags": 0})
    no_words = await chat(api).check()
    assert no_words.status is HealthStatus.FAILING
    assert "may not read what people write" in no_words.summary
    assert "Message Content Intent" in (no_words.fix or "")

    api = Api()
    api.instead(("GET", "/users/@me/guilds"), [])
    nowhere = await chat(api).check()
    assert "in no server yet" in nowhere.summary
    assert "hygienebot discord invite" in (nowhere.fix or "")

    api = Api()
    api.instead(("GET", "/users/@me"), {"message": "401: Unauthorized"}, 401)
    refused = await chat(api).check()
    assert refused.summary == "Discord did not accept the bot token."

    closed = await chat(Api(), FakeGateway([hello(), GatewayClosed(4014)])).check()
    assert closed.status is HealthStatus.FAILING
    assert "Message Content Intent" in closed.summary
    assert TOKEN not in closed.summary + (closed.fix or "")

    silent = await chat(Api(), FakeGateway([GatewayLost("nothing")])).check()
    assert silent.summary == "The bot token works, but the gateway did not connect."


async def test_the_invite_link_asks_for_three_permissions() -> None:
    link = await chat(Api()).invite_url()

    assert link == (
        "https://discord.com/oauth2/authorize"
        "?client_id=500000000000000001&scope=bot&permissions=68608"
    )


# --- the gateway -------------------------------------------------------------------------


def test_the_gateway_signs_in_passes_events_on_and_keeps_its_heart_beating() -> None:
    heard: list[tuple[str, dict[str, Any]]] = []
    wires = FakeGateway([hello(20), READY, dispatch("MESSAGE_CREATE", message("done"), seq=2)])
    gateway = Gateway(TOKEN, lambda name, data: heard.append((name, data)), open_=wires)

    gateway.start()
    try:
        until(lambda: len(heard) == 2 and len(wires.wires[0].sent) >= 2)
    finally:
        gateway.close()

    assert [name for name, _data in heard] == ["READY", "MESSAGE_CREATE"]
    sign_in, beat = wires.wires[0].sent[:2]
    assert sign_in["op"] == discord.IDENTIFY
    assert beat == {"op": discord.HEARTBEAT, "d": 2}


def test_a_connection_that_goes_quiet_is_replaced_and_picked_up_where_it_stopped() -> None:
    heard: list[str] = []
    # The first connection never answers a heartbeat.
    wires = FakeGateway(
        [hello(20), READY],
        [
            hello(60_000),
            dispatch("RESUMED", {}, seq=2),
            dispatch("MESSAGE_CREATE", message("late"), seq=3),
        ],
    )
    gateway = Gateway(TOKEN, lambda name, _data: heard.append(name), open_=wires, first_retry=0.01)

    gateway.start()
    try:
        until(lambda: "MESSAGE_CREATE" in heard)
    finally:
        gateway.close()

    assert wires.opened[:2] == [discord.GATEWAY_URL, "wss://resume.example/?v=10&encoding=json"]
    (resumed,) = wires.wires[1].sent[:1]
    assert resumed == {
        "op": discord.RESUME,
        "d": {"token": TOKEN, "session_id": "session-1", "seq": 1},
    }


def test_a_session_discord_calls_invalid_starts_again_from_sign_in() -> None:
    wires = FakeGateway(
        [hello(), READY, {"op": discord.INVALID_SESSION, "d": False}],
        [hello(), READY],
    )
    gateway = Gateway(TOKEN, lambda _name, _data: None, open_=wires, first_retry=0.01)

    gateway.start()
    try:
        until(lambda: len(wires.opened) >= 2 and bool(wires.wires[1].sent))
    finally:
        gateway.close()

    assert wires.opened[1] == discord.GATEWAY_URL
    assert wires.wires[1].sent[0]["op"] == discord.IDENTIFY


def test_a_refusal_that_trying_again_cannot_mend_stops_the_gateway() -> None:
    wires = FakeGateway([hello(), GatewayClosed(4014)])
    gateway = Gateway(TOKEN, lambda _name, _data: None, open_=wires, first_retry=0.01)

    gateway.start()
    until(lambda: gateway.failed is not None)
    gateway.close()

    assert "Message Content Intent" in str(gateway.failed)
    assert len(wires.opened) == 1


# --- presses and forms -------------------------------------------------------------------


def listening(
    api: Api, *events: dict[str, Any], acknowledge_after: float = 5.0
) -> tuple[DiscordChat, FakeGateway]:
    wires = FakeGateway([hello(), READY, *events])
    return chat(api, wires, acknowledge_after=acknowledge_after), wires


def test_a_press_reaches_the_bot_and_discord_is_told_it_arrived() -> None:
    api = Api()
    api.given(("POST", PRESS_REPLY), {})
    pressed: list[tuple[str, str, str, str]] = []
    heard: list[ChannelEvent] = []
    bot, _wires = listening(
        api,
        dispatch("INTERACTION_CREATE", press("proposal.accept 7"), seq=2),
        dispatch("MESSAGE_CREATE", message("ATL-12 is done") | {"guild_id": "1"}, seq=3),
    )

    held = bot.listen(lambda *args: pressed.append(args), heard.append)
    try:
        until(lambda: bool(api.made("POST", PRESS_REPLY)) and bool(heard))
    finally:
        held.close()

    assert pressed == [("proposal.accept", "7", PRIYA, "900")]
    assert api.made("POST", PRESS_REPLY) == [{"type": discord.ACKNOWLEDGE}]
    assert [event.message.text for event in heard] == ["ATL-12 is done"]


def test_a_form_asked_for_in_time_is_the_answer_to_the_press() -> None:
    api = Api()
    api.given(("POST", PRESS_REPLY), {})
    done = threading.Event()
    bot, _wires = listening(api, dispatch("INTERACTION_CREATE", press("proposal.reject 7"), seq=2))

    def on_action(_name: str, _value: str, _user: str, trigger: str) -> None:
        import asyncio

        asyncio.run(bot.open_form(trigger, FORM))
        done.set()

    held = bot.listen(on_action)
    try:
        assert done.wait(3)
        until(lambda: not bot._presses)
    finally:
        held.close()

    # One answer to the press: the form. No plain acknowledgement follows it.
    (answer,) = api.made("POST", PRESS_REPLY)
    assert answer["type"] == discord.SHOW_FORM


def test_a_form_asked_for_too_late_is_refused_so_the_press_still_counts() -> None:
    api = Api()
    api.given(("POST", PRESS_REPLY), {})
    problems: list[PortError] = []
    done = threading.Event()
    bot, _wires = listening(
        api,
        dispatch("INTERACTION_CREATE", press("proposal.reject 7"), seq=2),
        acknowledge_after=0.01,
    )

    def on_action(_name: str, _value: str, _user: str, trigger: str) -> None:
        import asyncio

        until(lambda: bool(api.made("POST", PRESS_REPLY)))
        try:
            asyncio.run(bot.open_form(trigger, FORM))
        except PortError as error:
            problems.append(error)
        done.set()

    held = bot.listen(on_action)
    try:
        assert done.wait(3)
    finally:
        held.close()

    assert [str(problem) for problem in problems] == [
        "The press came too long ago to show a form for it."
    ]
    assert api.made("POST", PRESS_REPLY) == [{"type": discord.ACKNOWLEDGE}]


async def test_a_form_for_a_press_nobody_made_is_refused() -> None:
    with pytest.raises(PortError):
        await chat(Api()).open_form("unknown", FORM)


def test_a_sent_form_is_acknowledged_and_passed_on() -> None:
    api = Api()
    api.given(("POST", FORM_REPLY), {})
    forms: list[tuple[str, str, str, str]] = []
    sent = {
        "id": "901",
        "token": "f901",
        "type": 5,
        "user": {"id": PRIYA},
        "data": {
            "custom_id": "proposal.reject.note 7",
            "components": [{"type": 18, "component": {"type": 4, "value": "Still going"}}],
        },
    }
    bot, _wires = listening(api, dispatch("INTERACTION_CREATE", sent, seq=2))

    held = bot.listen(lambda *_args: None, None, lambda *args: forms.append(args))
    try:
        until(lambda: bool(forms))
    finally:
        held.close()

    assert forms == [("proposal.reject.note", "7", PRIYA, "Still going")]
    assert api.made("POST", FORM_REPLY) == [{"type": discord.ACKNOWLEDGE}]


# --- the same questions, in Discord's markup ---------------------------------------------


def test_text_is_made_safe_for_each_chat_system() -> None:
    risky = "*bold* <@1> @everyone [x](y) & <b>"

    assert SLACK.plain(risky) == "*bold* &lt;@1&gt; @everyone [x](y) &amp; &lt;b&gt;"
    safe = DISCORD.plain(risky)
    assert safe.startswith(r"\*bold\* \<@")
    assert "@everyone" not in safe
    assert "@​everyone" in safe
    assert (SLACK.bold("ATL-12"), DISCORD.bold("ATL-12")) == ("*ATL-12*", "**ATL-12**")


def test_a_member_id_is_known_by_its_shape() -> None:
    assert [kind.name for kind in cli.member_id_kinds(PRIYA)] == ["Discord"]
    assert [kind.name for kind in cli.member_id_kinds("U0PRIYA1")] == ["Slack"]
    assert cli.member_id_kinds("priya") == []


async def test_a_question_in_discord_uses_its_markup_and_fits_its_messages(
    demo_runtime: Runtime,
) -> None:
    world = World(demo_runtime)
    world.chat.kind = DISCORD
    flow = ProposalFlow(demo_runtime.proposals, world.chat, world.tracker, demo_runtime.mutes)
    five = [
        DONE,
        replace(DONE, to_value="In Review"),
        REVIEW,
        replace(REVIEW, to_value="Done"),
        replace(UNOWNED, speaker="priya"),
    ]
    stored = [world.record(proposal) for proposal in five]

    batch = await flow.send(stored)

    # Five questions do not fit one Discord message, so they go out as four and one.
    assert batch.problem is None
    assert [state.state for state in batch.proposals] == [ProposalState.SENT] * 5
    first, second = world.chat.outbox
    assert len(world.chat.buttons[first.ts]) == 4 * 3
    assert len(world.chat.buttons[second.ts]) == 3
    assert "**ATL-12** Retry & resume imports" in first.text
    assert r"“ATL\-12 is \<done\>”" in first.text

    said = comment(stored[0], "Priya Nair", chat=DISCORD.name)
    assert "Priya Nair accepted this change in Discord" in said
    assert go_live_announcement(None, DISCORD).count("**") == 8


# --- setting it up -----------------------------------------------------------------------


def test_the_token_setting_alone_connects_discord() -> None:
    env = {"HYGIENEBOT_DISCORD_BOT_TOKEN": TOKEN}

    built = connectors_from_env(default_registry(), env)

    assert isinstance(built["discord"], DiscordChat)
    assert built["discord"].kind is DISCORD
    assert "slack" not in built


async def test_a_value_that_is_not_a_bot_token_is_caught_before_any_call() -> None:
    env = {"HYGIENEBOT_DISCORD_BOT_TOKEN": "a-client-secret-without-dots"}

    connector = connectors_from_env(default_registry(), env)["discord"]

    assert isinstance(connector, Misconfigured)
    health = await connector.check()
    assert health.summary == "The value in HYGIENEBOT_DISCORD_BOT_TOKEN is not a Discord bot token."
    assert "three parts" in (health.fix or "")


@pytest.fixture
def install(
    settings: Settings, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Install]:
    made = Install(settings, clock)
    monkeypatch.setattr(cli, "open_runtime", made.open)
    yield made
    for runtime in made.runtimes:
        runtime.close()


def test_the_setup_command_prints_the_steps_and_the_invite_command_needs_a_connection(
    install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["discord", "setup"]) == 0
    out = capsys.readouterr().out
    assert "https://discord.com/developers/applications?new_application=true" in out
    assert "Message Content Intent" in out
    assert "hygienebot connect discord" in out

    assert cli.main(["discord", "invite"]) == 1
    assert "Discord is not connected yet." in capsys.readouterr().out


def test_an_install_on_discord_needs_discord_and_not_slack(install: Install) -> None:
    runtime = install.open(install.settings)
    try:
        runtime.connectors["discord"] = runtime.connectors.pop("slack")
        runtime.connections.ensure_rows()
        views = {view.kind: view.required for view in runtime.connections.views()}
    finally:
        runtime.close()

    assert views == {"discord": True, "jira": True, "llm": True}
