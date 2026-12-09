"""The Slack connection, against a stand-in for Slack's Web API.

The replies follow the examples in Slack's method reference, and the fields
were compared with what a real workspace sends. These tests never reach Slack.
"""

from __future__ import annotations

import json
import urllib.error
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar
from urllib.parse import unquote

import pytest
import yaml
from slack_sdk import WebClient
from sqlalchemy import select

from hygienebot import cli
from hygienebot.config import Settings
from hygienebot.connectors import slack as slack_module
from hygienebot.connectors.base import HealthStatus
from hygienebot.connectors.factory import Misconfigured, connectors_from_env
from hygienebot.connectors.registry import default_registry
from hygienebot.connectors.slack import (
    THREAD_LOOKBACK,
    SlackChat,
    SocketNotGreeted,
    channel_event,
    granted_scopes,
    message_blocks,
    open_socket_once,
    plain,
    time_ts,
    ts_time,
)
from hygienebot.connectors.slack_manifest import (
    BOT_SCOPES,
    CREATE_APP_ADDRESS,
    build_manifest,
    create_app_url,
    manifest_yaml,
)
from hygienebot.datahome.models import EventRow
from hygienebot.ports import (
    ChannelEvent,
    ChannelMessage,
    ChatAction,
    ChatForm,
    ChatIdentity,
    MessagePart,
    PortError,
)
from hygienebot.redaction import redact
from hygienebot.runtime import open_runtime
from tests.slackstub import (
    APP_ENV,
    APP_TOKEN,
    BOT_ENV,
    BOT_TOKEN,
    MEMBER,
    FakeSlack,
    ask_for_a_socket,
)
from tests.webstub import serving_full

pytestmark = pytest.mark.anyio


@pytest.fixture
def slack() -> Iterator[tuple[FakeSlack, SlackChat]]:
    fake = FakeSlack()
    with serving_full(fake) as address:
        yield (
            fake,
            SlackChat(
                BOT_TOKEN, APP_TOKEN, base_url=f"{address}/api/", open_socket=ask_for_a_socket
            ),
        )


# --- the manifest -------------------------------------------------------------


def test_the_manifest_asks_for_socket_mode_and_only_the_permissions_in_use() -> None:
    manifest = build_manifest()
    assert manifest["oauth_config"]["scopes"]["bot"] == [
        "chat:write",
        "im:write",
        "channels:history",
        "groups:history",
        "im:history",
    ]
    assert manifest["settings"]["event_subscriptions"]["bot_events"] == [
        "message.channels",
        "message.groups",
        "message.im",
    ]
    assert manifest["settings"]["interactivity"] == {"is_enabled": True}
    assert manifest["settings"]["socket_mode_enabled"] is True
    assert manifest["settings"]["token_rotation_enabled"] is False
    assert manifest["features"]["bot_user"]["display_name"] == "Hygiene Bot"
    assert manifest["features"]["app_home"]["messages_tab_enabled"] is True
    assert all(reason.endswith(".") for reason in BOT_SCOPES.values())
    # No address for Slack to call: every event will arrive over the bot's own connection.
    assert "request_url" not in json.dumps(manifest)


def test_the_app_name_is_checked_against_slacks_limit() -> None:
    assert build_manifest("  Standup Helper ")["display_information"]["name"] == "Standup Helper"
    for name in ("", "   ", "x" * 36):
        with pytest.raises(ValueError, match="1 to 35 characters"):
            build_manifest(name)


def test_the_manifest_survives_both_of_its_forms() -> None:
    manifest = build_manifest("Team Bot")
    assert yaml.safe_load(manifest_yaml(manifest)) == manifest

    link = create_app_url(manifest)
    assert link.startswith(CREATE_APP_ADDRESS)
    encoded = link.removeprefix(CREATE_APP_ADDRESS)
    assert " " not in encoded
    assert "&" not in encoded
    assert json.loads(unquote(encoded)) == manifest


# --- talking to Slack ---------------------------------------------------------


async def test_the_bot_learns_who_it_is(slack: tuple[FakeSlack, SlackChat]) -> None:
    fake, chat = slack
    assert await chat.identity() == ChatIdentity(
        bot_user_id="U0000000B", bot_name="hygienebot", workspace="Acme Sandbox"
    )
    assert fake.calls == [("auth.test", BOT_TOKEN, {})]


async def test_a_direct_message_opens_the_conversation_then_posts(
    slack: tuple[FakeSlack, SlackChat],
) -> None:
    fake, chat = slack
    sent = await chat.send_direct_message(MEMBER, "Hello there.")

    assert (sent.to_user_id, sent.text, sent.ts) == (MEMBER, "Hello there.", "1700000000.000100")
    assert fake.calls == [
        ("conversations.open", BOT_TOKEN, {"users": MEMBER}),
        (
            "chat.postMessage",
            BOT_TOKEN,
            {
                "channel": "D00000000",
                "text": "Hello there.",
                "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": "Hello there."}}],
            },
        ),
    ]


def test_a_message_in_parts_shows_each_part_with_its_own_buttons() -> None:
    accept = ChatAction("proposal.accept", "Accept", "7", primary=True)
    reject = ChatAction("proposal.reject", "Reject", "7")
    blocks = message_blocks(
        "Everything in plain words.",
        [
            MessagePart("2 suggestions from standup."),
            MessagePart("*ATL-12* Retry imports", (accept, reject)),
            MessagePart("*ATL-14*: In Progress → Done\nDone."),
        ],
    )

    assert [block["type"] for block in blocks] == [
        "section",
        "divider",
        "section",
        "actions",
        "divider",
        "section",
    ]
    assert blocks[2]["text"] == {"type": "mrkdwn", "text": "*ATL-12* Retry imports"}
    assert blocks[3]["elements"] == [
        {
            "type": "button",
            "action_id": "proposal.accept",
            "value": "7",
            "text": {"type": "plain_text", "text": "Accept"},
            "style": "primary",
        },
        {
            "type": "button",
            "action_id": "proposal.reject",
            "value": "7",
            "text": {"type": "plain_text", "text": "Reject"},
        },
    ]
    # Without parts, the words alone.
    assert message_blocks("Hello.") == [
        {"type": "section", "text": {"type": "mrkdwn", "text": "Hello."}}
    ]


async def test_a_message_is_replaced_whole_by_its_new_parts(
    slack: tuple[FakeSlack, SlackChat],
) -> None:
    fake, chat = slack
    await chat.update_message(
        "D00000000", "1700000000.000100", "Done.", parts=[MessagePart("*ATL-12*: Done.")]
    )
    assert fake.calls == [
        (
            "chat.update",
            BOT_TOKEN,
            {
                "channel": "D00000000",
                "ts": "1700000000.000100",
                "text": "Done.",
                "blocks": [
                    {"type": "section", "text": {"type": "mrkdwn", "text": "*ATL-12*: Done."}}
                ],
            },
        )
    ]


async def test_a_form_opens_on_the_press_that_asked_for_it(
    slack: tuple[FakeSlack, SlackChat],
) -> None:
    fake, chat = slack
    form = ChatForm(
        id="proposal.reject.note",
        value="7",
        title="Reject this suggestion",
        text="*ATL-12*: In Progress → Done",
        label="What is the real status?",
        submit="Reject",
        hint="You can leave this empty.",
    )
    await chat.open_form("trigger-1", form)
    ((method, _token, sent),) = fake.calls
    assert method == "views.open"
    assert sent["trigger_id"] == "trigger-1"
    view = sent["view"] if isinstance(sent["view"], dict) else json.loads(sent["view"])
    assert (view["type"], view["callback_id"], view["private_metadata"]) == (
        "modal",
        "proposal.reject.note",
        "7",
    )
    assert view["submit"]["text"] == "Reject"
    section, box = view["blocks"]
    assert section["text"]["text"] == "*ATL-12*: In Progress → Done"
    assert box["optional"] is True
    assert box["element"]["max_length"] == 500
    assert len(view["title"]["text"]) <= 24  # Slack's limit for a form's title.

    fake.errors["views.open"] = {"error": "expired_trigger_id"}
    with pytest.raises(PortError, match="too long ago"):
        await chat.open_form("trigger-1", form)


async def test_a_healthy_connection_proves_both_tokens(
    slack: tuple[FakeSlack, SlackChat],
) -> None:
    fake, chat = slack
    health = await chat.check()

    assert health.status is HealthStatus.OK
    assert health.summary == "Connected to Acme Sandbox as hygienebot. Socket Mode connects."
    # The second call carries the app-level token, not the bot token.
    assert fake.calls == [
        ("auth.test", BOT_TOKEN, {}),
        ("apps.connections.open", APP_TOKEN, {}),
    ]


@pytest.mark.parametrize(
    ("code", "summary", "fix"),
    [
        ("invalid_auth", "did not accept the bot token", "OAuth & Permissions"),
        ("account_inactive", "was removed from the workspace", "Reinstall"),
        ("token_revoked", "was revoked", "Reinstall"),
        ("token_expired", "has expired", "token rotation"),
        ("not_allowed_token_type", "does not accept this kind of token", "not swapped"),
        ("something_new", "refused the request (something_new)", "OAuth & Permissions"),
    ],
)
async def test_a_bot_token_slack_refuses_says_what_to_do(
    slack: tuple[FakeSlack, SlackChat], code: str, summary: str, fix: str
) -> None:
    fake, chat = slack
    fake.errors["auth.test"] = {"error": code}
    health = await chat.check()

    assert health.status is HealthStatus.FAILING
    assert summary in health.summary
    assert health.fix is not None
    assert fix in health.fix
    assert fake.methods() == ["auth.test"]


async def test_a_missing_permission_is_named(slack: tuple[FakeSlack, SlackChat]) -> None:
    fake, chat = slack
    fake.scopes = "chat:write,commands,channels:history,groups:history,im:history"
    health = await chat.check()

    assert health.status is HealthStatus.FAILING
    assert health.summary.endswith("the app is missing a permission: im:write.")
    assert health.fix is not None
    assert "hygienebot slack manifest" in health.fix
    assert fake.methods() == ["auth.test"]


async def test_an_app_from_before_notes_still_works_and_says_what_is_off(
    slack: tuple[FakeSlack, SlackChat],
) -> None:
    fake, chat = slack
    fake.scopes = "chat:write,im:write,channels:history,groups:history"
    health = await chat.check()

    assert health.status is HealthStatus.OK
    assert "Socket Mode connects." in health.summary
    assert "cannot yet read standup notes sent to it by direct message" in health.summary
    assert "hygienebot slack manifest" in health.summary


async def test_permissions_are_not_judged_when_slack_does_not_list_them(
    slack: tuple[FakeSlack, SlackChat],
) -> None:
    fake, chat = slack
    fake.scopes = None
    assert (await chat.check()).status is HealthStatus.OK


async def test_an_app_token_slack_refuses_points_at_socket_mode(
    slack: tuple[FakeSlack, SlackChat],
) -> None:
    fake, chat = slack
    fake.errors["apps.connections.open"] = {"error": "invalid_auth"}
    health = await chat.check()

    assert health.status is HealthStatus.FAILING
    assert health.summary.startswith("The bot token works, but Socket Mode did not connect.")
    assert health.fix is not None
    assert "connections:write" in health.fix


@pytest.mark.parametrize(
    ("method", "error", "summary", "fix"),
    [
        ("conversations.open", {"error": "users_not_found"}, "no member with that ID", "Copy"),
        ("conversations.open", {"error": "cannot_dm_bot"}, "bot cannot receive", "person"),
        (
            "chat.postMessage",
            {"error": "missing_scope", "needed": "chat:write", "provided": "im:write"},
            "missing a permission: chat:write",
            "hygienebot slack manifest",
        ),
        ("chat.postMessage", {"error": "missing_scope"}, "missing a permission.", "manifest"),
    ],
)
async def test_a_message_slack_refuses_says_why(
    slack: tuple[FakeSlack, SlackChat],
    method: str,
    error: dict[str, object],
    summary: str,
    fix: str,
) -> None:
    fake, chat = slack
    fake.errors[method] = error
    with pytest.raises(PortError, match=summary) as caught:
        await chat.send_direct_message(MEMBER, "Hello there.")
    assert caught.value.fix is not None
    assert fix in caught.value.fix


async def test_a_network_failure_is_reported_without_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = SlackChat(BOT_TOKEN, APP_TOKEN)

    def unreachable(**_arguments: object) -> None:
        raise urllib.error.URLError("no route to host")

    monkeypatch.setattr(chat._client, "auth_test", unreachable)
    health = await chat.check()
    assert health.status is HealthStatus.FAILING
    assert health.summary == "Slack could not be reached (URLError)."
    assert health.fix is not None
    assert "network" in health.fix


class FakeSocket:
    """Stands in for the library's Socket Mode client."""

    made: ClassVar[list[FakeSocket]] = []
    greets: ClassVar[bool] = True
    fails: ClassVar[bool] = False

    def __init__(self, **settings: Any) -> None:
        self.settings = settings
        self.closed = False
        self.socket_mode_request_listeners: list[Any] = []
        FakeSocket.made.append(self)

    def connect(self) -> None:
        if FakeSocket.fails:
            raise ConnectionResetError
        if FakeSocket.greets:
            for listener in self.settings.get("on_message_listeners", []):
                listener('{"type": "hello", "num_connections": 1}')

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_socket(monkeypatch: pytest.MonkeyPatch) -> type[FakeSocket]:
    FakeSocket.made.clear()
    monkeypatch.setattr(FakeSocket, "greets", True)
    monkeypatch.setattr(FakeSocket, "fails", False)
    monkeypatch.setattr(slack_module, "SocketModeClient", FakeSocket)
    return FakeSocket


def test_the_socket_is_opened_greeted_and_closed(fake_socket: type[FakeSocket]) -> None:
    client = WebClient(token=BOT_TOKEN)
    open_socket_once(APP_TOKEN, client)

    (socket,) = fake_socket.made
    assert socket.settings["app_token"] == APP_TOKEN
    assert socket.settings["web_client"] is client
    assert socket.settings["auto_reconnect_enabled"] is False
    assert socket.closed


def test_a_socket_that_is_never_greeted_is_an_error_and_is_still_closed(
    fake_socket: type[FakeSocket], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fake_socket, "greets", False)
    with pytest.raises(SocketNotGreeted):
        open_socket_once(APP_TOKEN, WebClient(token=BOT_TOKEN), wait_seconds=0.01)
    assert fake_socket.made[0].closed

    monkeypatch.setattr(fake_socket, "fails", True)
    with pytest.raises(ConnectionResetError):
        open_socket_once(APP_TOKEN, WebClient(token=BOT_TOKEN))
    assert fake_socket.made[1].closed


async def test_a_socket_that_does_not_connect_fails_the_check(
    slack: tuple[FakeSlack, SlackChat], monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake, chat = slack

    def no_greeting(_app_token: str, _client: WebClient) -> None:
        raise SocketNotGreeted

    monkeypatch.setattr(chat, "_open_socket", no_greeting)
    health = await chat.check()
    assert health.status is HealthStatus.FAILING
    assert "Socket Mode did not connect" in health.summary
    assert "sent no greeting" in health.summary

    def reset(_app_token: str, _client: WebClient) -> None:
        raise ConnectionResetError

    monkeypatch.setattr(chat, "_open_socket", reset)
    health = await chat.check()
    assert "Slack could not be reached (ConnectionResetError)." in health.summary
    assert health.fix is not None
    assert "connections:write" in health.fix


def test_scopes_are_read_from_the_reply_whatever_its_capitals() -> None:
    reply = SimpleNamespace(headers={"x-oauth-scopes": "chat:write, im:write,,"})
    assert granted_scopes(reply) == {"chat:write", "im:write"}  # type: ignore[arg-type]

    silent = SimpleNamespace(headers={"content-type": "application/json"})
    assert granted_scopes(silent) is None  # type: ignore[arg-type]


# --- tokens from the environment ---------------------------------------------------


def test_two_tokens_connect_slack_and_are_hidden_from_then_on() -> None:
    env = {BOT_ENV: BOT_TOKEN, APP_ENV: APP_TOKEN}
    built = connectors_from_env(default_registry(), env)

    assert isinstance(built["slack"], SlackChat)
    shown = redact(f"bot {BOT_TOKEN} and app {APP_TOKEN}")
    assert BOT_TOKEN not in shown
    assert APP_TOKEN not in shown


async def test_a_missing_or_swapped_token_is_explained_without_showing_it() -> None:
    cases = [
        ({BOT_ENV: BOT_TOKEN}, "missing its app-level token", APP_ENV),
        ({APP_ENV: APP_TOKEN}, "missing its bot token", BOT_ENV),
        (
            {BOT_ENV: APP_TOKEN, APP_ENV: BOT_TOKEN},
            f"{BOT_ENV} is not a Slack bot token",
            "swapped",
        ),
        ({BOT_ENV: BOT_TOKEN, APP_ENV: "something-else"}, f"{APP_ENV} is not", "swapped"),
    ]
    for env, summary, fix in cases:
        connector = connectors_from_env(default_registry(), env)["slack"]
        assert isinstance(connector, Misconfigured)
        health = await connector.check()
        assert summary in health.summary
        assert health.fix is not None
        assert fix in health.fix
        for value in env.values():
            assert value not in health.summary + health.fix


# --- the commands ---------------------------------------------------------------


def test_the_manifest_command_prints_a_link_and_the_manifest(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["slack", "manifest"]) == 0
    out = capsys.readouterr().out
    assert CREATE_APP_ADDRESS in out
    assert "socket_mode_enabled: true" in out
    assert "docs/connections.md" in out

    assert cli.main(["slack", "manifest", "--format", "link", "--name", "Team Bot"]) == 0
    link = capsys.readouterr().out.strip()
    assert json.loads(unquote(link.removeprefix(CREATE_APP_ADDRESS))) == build_manifest("Team Bot")

    assert cli.main(["slack", "manifest", "--format", "yaml"]) == 0
    assert yaml.safe_load(capsys.readouterr().out) == build_manifest()

    assert cli.main(["slack", "manifest", "--name", "x" * 40]) == 2
    assert "1 to 35 characters" in capsys.readouterr().err


@pytest.fixture
def connected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[FakeSlack, Settings]]:
    """An install whose Slack tokens come from the environment, pointed at the stand-in."""
    fake = FakeSlack()
    settings = Settings(data_dir=tmp_path / "data")
    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv(BOT_ENV, BOT_TOKEN)
    monkeypatch.setenv(APP_ENV, APP_TOKEN)
    with serving_full(fake) as address:
        monkeypatch.setattr(slack_module, "SLACK_API", f"{address}/api/")
        monkeypatch.setattr(slack_module, "open_socket_once", ask_for_a_socket)
        yield fake, settings


def test_doctor_reports_slack_without_showing_a_token(
    connected: tuple[FakeSlack, Settings], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["doctor"]) == 1  # Jira and the model are not connected.
    captured = capsys.readouterr()
    shown = captured.out + captured.err
    assert "[OK]      Slack (required): Connected to Acme Sandbox as hygienebot." in shown
    assert BOT_TOKEN not in shown
    assert APP_TOKEN not in shown


def test_hello_sends_one_message_and_records_it(
    connected: tuple[FakeSlack, Settings], capsys: pytest.CaptureFixture[str]
) -> None:
    fake, settings = connected
    assert cli.main(["hello", "--to", MEMBER]) == 0

    assert f"Sent a test message to {MEMBER}." in capsys.readouterr().out
    assert fake.methods() == [
        "auth.test",
        "apps.connections.open",
        "conversations.open",
        "chat.postMessage",
    ]
    assert fake.calls[-1][2]["text"] == cli.HELLO_TEXT

    runtime = open_runtime(settings, env={})
    try:
        with runtime.sessions() as session:
            events = session.scalars(select(EventRow).where(EventRow.kind == "message.sent")).all()
        assert [(event.actor, event.subject) for event in events] == [("hello", MEMBER)]
        assert events[0].data["purpose"] == "test message"
        assert cli.HELLO_TEXT not in json.dumps(events[0].data)
    finally:
        runtime.close()


def test_hello_does_not_send_when_slack_is_not_ready(
    connected: tuple[FakeSlack, Settings], capsys: pytest.CaptureFixture[str]
) -> None:
    fake, _settings = connected
    fake.errors["auth.test"] = {"error": "invalid_auth"}
    assert cli.main(["hello", "--to", MEMBER]) == 1
    out = capsys.readouterr().out
    assert "no message was sent" in out
    assert "Fix:" in out
    assert "chat.postMessage" not in fake.methods()


def test_hello_explains_a_member_slack_does_not_know(
    connected: tuple[FakeSlack, Settings], capsys: pytest.CaptureFixture[str]
) -> None:
    fake, _settings = connected
    fake.errors["conversations.open"] = {"error": "users_not_found"}
    assert cli.main(["hello", "--to", MEMBER]) == 1
    out = capsys.readouterr().out
    assert "The message was not sent." in out
    assert "Copy member ID" in out


def test_hello_wants_a_member_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(tmp_path / "data"))
    for wrong in ("@someone", "someone@example.com", "u00000000"):
        assert cli.main(["hello", "--to", wrong]) == 2
        assert "member ID" in capsys.readouterr().err
    assert not (tmp_path / "data").exists()


def test_hello_without_a_slack_connection_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(tmp_path / "data"))
    assert cli.main(["hello", "--to", MEMBER]) == 1
    assert "Slack is not ready" in capsys.readouterr().out


# --- what arrives over the connection -------------------------------------------

CHANNEL = "C00000000"
NINE = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)


def minutes(count: int) -> timedelta:
    return timedelta(minutes=count)


def said(text: str, at: datetime, *, user: str = MEMBER, **more: Any) -> dict[str, Any]:
    """A message as Slack describes one."""
    return {"type": "message", "user": user, "text": text, "ts": time_ts(at), **more}


def test_a_message_name_is_a_moment_exact_to_the_microsecond() -> None:
    assert ts_time("1700000000.000100") == datetime(2023, 11, 14, 22, 13, 20, 100, tzinfo=UTC)
    assert ts_time("1700000000") == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
    for name in ("1700000000.000100", "1767603600.123456", "1.000001"):
        moment = ts_time(name)
        assert moment is not None
        assert time_ts(moment) == name
    # Another time zone names the same moment.
    assert time_ts(NINE.astimezone(timezone(timedelta(hours=2)))) == time_ts(NINE)
    for junk in (None, 1700000000, "", "soon", "17e8", "1700000000.x", "-5.000001", "9" * 40):
        assert ts_time(junk) is None


def test_a_message_a_person_wrote_arrives_as_posted() -> None:
    written = {**said("ATL-1 is done", NINE), "channel": CHANNEL}
    message = ChannelMessage(
        channel=CHANNEL, author_id=MEMBER, text="ATL-1 is done", ts=time_ts(NINE), at=NINE
    )
    assert channel_event(written) == ChannelEvent("posted", message)
    # The same words written to the bot itself are marked as such.
    to_the_bot = channel_event({**written, "channel_type": "im"})
    assert to_the_bot == ChannelEvent("posted", message, direct=True)
    assert channel_event({**written, "channel_type": "channel"}) == ChannelEvent("posted", message)
    # A reply in a thread, a reply also sent to the channel, and a file with words
    # are all a person writing.
    assert channel_event({**written, "thread_ts": time_ts(NINE - minutes(5))}) is not None
    assert channel_event({**written, "subtype": "thread_broadcast"}) is not None
    assert channel_event({**written, "subtype": "file_share"}) is not None

    for other in (
        {**written, "subtype": "channel_join"},
        {**written, "subtype": "bot_message"},
        {**written, "bot_id": "B00000000"},
        {**written, "text": "   "},
        {**written, "ts": "not a time"},
        {**written, "type": "reaction_added"},
        {"type": "message", "channel": CHANNEL, "text": "no author", "ts": time_ts(NINE)},
        said("no channel", NINE),
        None,
        "message",
    ):
        assert channel_event(other) is None


def test_an_edit_arrives_with_the_new_words_and_when_they_were_changed() -> None:
    later = NINE + minutes(3)
    inner = said("ATL-1 is in review", NINE, edited={"user": MEMBER, "ts": time_ts(later)})
    changed = {
        "type": "message",
        "subtype": "message_changed",
        "channel": CHANNEL,
        "ts": time_ts(later),
        "message": inner,
        "previous_message": said("ATL-1 is done", NINE),
    }
    assert channel_event(changed) == ChannelEvent(
        "edited",
        ChannelMessage(
            channel=CHANNEL,
            author_id=MEMBER,
            text="ATL-1 is in review",
            ts=time_ts(NINE),
            at=NINE,
            changed_at=later,
        ),
    )
    # Slack reports a change for a link preview or a new reply too. The author
    # edited nothing, so there is no edit time and nothing to pass on.
    assert channel_event({**changed, "message": said("ATL-1 is done", NINE)}) is None
    # Nor is a bot's edit of its own message anyone's update.
    assert channel_event({**changed, "message": {**inner, "bot_id": "B00000000"}}) is None
    assert channel_event({**changed, "message": None}) is None


def test_a_deletion_names_the_message_that_went() -> None:
    gone = {
        "type": "message",
        "subtype": "message_deleted",
        "channel": CHANNEL,
        "ts": time_ts(NINE + minutes(4)),
        "deleted_ts": time_ts(NINE),
    }
    event = channel_event(gone)
    assert event is not None
    assert (event.kind, event.message.channel, event.message.ts) == (
        "deleted",
        CHANNEL,
        time_ts(NINE),
    )
    assert channel_event({**gone, "deleted_ts": None}) is None


def test_slacks_markup_is_read_as_plain_text() -> None:
    for stored, seen in (
        ("ATL-1 is done &amp; merged", "ATL-1 is done & merged"),
        ("a &lt;b&gt; c", "a <b> c"),
        ("typed &amp;lt; as it is", "typed &lt; as it is"),
        (f"ATL-1 is done, thanks <@{MEMBER}>", f"ATL-1 is done, thanks @{MEMBER}"),
        (f"<@{MEMBER}|priya> reviewed it", "@priya reviewed it"),
        ("asked in <#C00000001|support>", "asked in #support"),
        ("asked in <#C00000001>", "asked in #C00000001"),
        ("<!here> ATL-1 is done", "@here ATL-1 is done"),
        ("<!channel> and <!everyone>", "@channel and @everyone"),
        ("<!subteam^S00000001|@reviewers> please look", "@reviewers please look"),
        ("<!subteam^S00000001> please look", "@S00000001 please look"),
        ("due <!date^1767603600^{date_short}|Jan 5, 2026>", "due Jan 5, 2026"),
        ("see <https://example.com/pr/12>", "see https://example.com/pr/12"),
        ("see <http://example.com|example.com>", "see example.com"),
        (
            "see <https://example.com/pr/12|the pull request &amp; notes>",
            "see the pull request & notes (https://example.com/pr/12)",
        ),
        ("ask <mailto:team@example.com|team@example.com>", "ask team@example.com"),
        ("ask <mailto:team@example.com>", "ask team@example.com"),
    ):
        assert plain(stored) == seen, stored

    # A message arrives with the words its author sees.
    posted = channel_event({**said("ATL-1 &amp; ATL-2 are done", NINE), "channel": CHANNEL})
    assert posted is not None
    assert posted.message.text == "ATL-1 & ATL-2 are done"


def test_the_listener_acknowledges_first_and_sorts_what_arrives(
    fake_socket: type[FakeSocket],
) -> None:
    pressed: list[tuple[str, str, str, str]] = []
    happened: list[ChannelEvent] = []
    filled: list[tuple[str, str, str, str]] = []
    chat = SlackChat(BOT_TOKEN, APP_TOKEN)
    chat.listen(
        lambda *press: pressed.append(press), happened.append, lambda *sent: filled.append(sent)
    )
    (handler,) = fake_socket.made[0].socket_mode_request_listeners
    acks: list[str] = []
    client = SimpleNamespace(send_socket_mode_response=lambda reply: acks.append(reply.envelope_id))

    def arrive(kind: str, payload: dict[str, Any]) -> None:
        handler(client, SimpleNamespace(type=kind, envelope_id=f"e{len(acks)}", payload=payload))

    event = {**said("ATL-1 is done", NINE), "channel": CHANNEL}
    arrive("events_api", {"event": event})
    arrive("events_api", {"event": {**event, "bot_id": "B00000000"}})
    arrive(
        "interactive",
        {
            "type": "block_actions",
            "user": {"id": MEMBER},
            "trigger_id": "trigger-1",
            "actions": [{"action_id": "proposal.accept", "value": "7"}],
        },
    )
    arrive("interactive", {"type": "view_submission", "user": {"id": MEMBER}})
    view = {
        "callback_id": "proposal.reject.note",
        "private_metadata": "7",
        "state": {"values": {"note": {"written": {"type": "plain_text_input", "value": "No."}}}},
    }
    arrive("interactive", {"type": "view_submission", "user": {"id": MEMBER}, "view": view})
    # A box left empty comes back as nothing at all.
    empty = {**view, "state": {"values": {"note": {"written": {"value": None}}}}}
    arrive("interactive", {"type": "view_submission", "user": {"id": MEMBER}, "view": empty})
    arrive("slash_commands", {})

    assert len(acks) == 7  # Everything is acknowledged, which closes a form.
    assert filled == [
        ("proposal.reject.note", "7", MEMBER, "No."),
        ("proposal.reject.note", "7", MEMBER, ""),
    ]
    assert [(e.kind, e.message.author_id, e.message.text) for e in happened] == [
        ("posted", MEMBER, "ATL-1 is done")
    ]
    assert pressed == [("proposal.accept", "7", MEMBER, "trigger-1")]


def test_a_listener_with_nobody_to_tell_still_acknowledges(fake_socket: type[FakeSocket]) -> None:
    SlackChat(BOT_TOKEN, APP_TOKEN).listen(lambda *_press: None)
    (handler,) = fake_socket.made[0].socket_mode_request_listeners
    acks: list[str] = []
    client = SimpleNamespace(send_socket_mode_response=lambda reply: acks.append(reply.envelope_id))
    event = {**said("ATL-1 is done", NINE), "channel": CHANNEL}
    handler(client, SimpleNamespace(type="events_api", envelope_id="e0", payload={"event": event}))
    assert acks == ["e0"]


# --- catching up from the channel's history -------------------------------------


async def test_history_is_what_people_wrote_since_then_oldest_first(
    slack: tuple[FakeSlack, SlackChat],
) -> None:
    fake, chat = slack
    fake.page_size = 2  # Slack hands a long listing out a page at a time.
    fake.history = [
        said("Before the bot stopped.", NINE - minutes(1)),
        said("First.", NINE + minutes(1)),
        said("joined the channel", NINE + minutes(2), subtype="channel_join"),
        said("A reminder from an app.", NINE + minutes(3), bot_id="B00000000"),
        said("Second, by someone else.", NINE + minutes(4), user="U00000001"),
        said(
            "Third, reworded.",
            NINE + minutes(5),
            edited={"user": MEMBER, "ts": time_ts(NINE + minutes(6))},
        ),
    ]

    found = await chat.channel_history(CHANNEL, NINE)

    assert [(m.author_id, m.text) for m in found] == [
        (MEMBER, "First."),
        ("U00000001", "Second, by someone else."),
        (MEMBER, "Third, reworded."),
    ]
    assert [m.at for m in found] == [NINE + minutes(1), NINE + minutes(4), NINE + minutes(5)]
    assert found[2].changed_at == NINE + minutes(6)
    assert all(m.channel == CHANNEL for m in found)
    # Three pages were asked for, each with the bot token, and each from far
    # enough back to find the start of a thread that is still being replied to.
    assert fake.methods() == ["conversations.history"] * 3
    assert all(token == BOT_TOKEN for _method, token, _arguments in fake.calls)
    assert {arguments["oldest"] for _m, _t, arguments in fake.calls} == {
        time_ts(NINE - THREAD_LOOKBACK)
    }
    assert [arguments.get("cursor") for _m, _t, arguments in fake.calls] == [None, "2", "4"]


async def test_history_includes_replies_under_an_older_message(
    slack: tuple[FakeSlack, SlackChat],
) -> None:
    fake, chat = slack
    parent = time_ts(NINE - minutes(30))
    reply = said("ATL-2 is done.", NINE + minutes(2), thread_ts=parent)
    aloud = said("Also sent to the channel.", NINE + minutes(3), subtype="thread_broadcast")
    fake.history = [
        said(
            "Standup thread for today.", NINE - minutes(30), latest_reply=time_ts(NINE + minutes(3))
        ),
        said("An old thread.", NINE - minutes(90), latest_reply=time_ts(NINE - minutes(80))),
        aloud,
    ]
    fake.threads[parent] = [said("An early reply.", NINE - minutes(20)), reply, aloud]

    found = await chat.channel_history(CHANNEL, NINE)

    # The thread's first message and its early reply were written before, and
    # the reply that is in both listings comes back once.
    assert [m.text for m in found] == ["ATL-2 is done.", "Also sent to the channel."]
    # Only the thread with a newer reply was opened, and only for what is newer.
    replies = [arguments for method, _t, arguments in fake.calls if method.endswith("replies")]
    assert [(asked["ts"], asked["oldest"]) for asked in replies] == [(parent, time_ts(NINE))]


async def test_history_comes_back_whole_or_not_at_all(
    slack: tuple[FakeSlack, SlackChat],
) -> None:
    fake, chat = slack
    fake.history = [
        said("Thread.", NINE - minutes(5), latest_reply=time_ts(NINE + minutes(1))),
        said("Top-level.", NINE + minutes(2)),
    ]

    # A thread that was deleted while the bot was looking is passed over.
    fake.errors["conversations.replies"] = {"error": "thread_not_found"}
    assert [m.text for m in await chat.channel_history(CHANNEL, NINE)] == ["Top-level."]

    # Anything else stops the whole read, so that nothing is taken for complete.
    fake.errors["conversations.replies"] = {"error": "ratelimited"}
    with pytest.raises(PortError, match="slow down"):
        await chat.channel_history(CHANNEL, NINE)

    for code, summary, fix in (
        ("not_in_channel", "The bot is not in the standup channel.", "/invite"),
        ("channel_not_found", "no channel with that ID", "hygienebot team set"),
        ("invalid_auth", "did not accept the bot token", "OAuth & Permissions"),
    ):
        fake.errors["conversations.history"] = {"error": code}
        with pytest.raises(PortError, match=summary) as caught:
            await chat.channel_history(CHANNEL, NINE)
        assert caught.value.fix is not None
        assert fix in caught.value.fix
