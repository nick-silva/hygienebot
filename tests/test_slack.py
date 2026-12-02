"""The Slack connection, against a stand-in for Slack's Web API.

The replies follow the examples in Slack's method reference, and the fields
were compared with what a real workspace sends. These tests never reach Slack.
"""

from __future__ import annotations

import json
import urllib.error
from collections.abc import Iterator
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
    SlackChat,
    SocketNotGreeted,
    granted_scopes,
    open_socket_once,
    person_message,
)
from hygienebot.connectors.slack_manifest import (
    BOT_SCOPES,
    CREATE_APP_ADDRESS,
    build_manifest,
    create_app_url,
    manifest_yaml,
)
from hygienebot.datahome.models import EventRow
from hygienebot.ports import ChatIdentity, PortError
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
    ]
    assert manifest["settings"]["event_subscriptions"]["bot_events"] == [
        "message.channels",
        "message.groups",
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
    fake.scopes = "chat:write,commands,channels:history,groups:history"
    health = await chat.check()

    assert health.status is HealthStatus.FAILING
    assert health.summary.endswith("the app is missing a permission: im:write.")
    assert health.fix is not None
    assert "hygienebot slack manifest" in health.fix
    assert fake.methods() == ["auth.test"]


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


def test_only_a_message_a_person_wrote_counts_as_an_update() -> None:
    written = {"type": "message", "channel": "C00000000", "user": MEMBER, "text": "ATL-1 is done"}
    assert person_message(written) == ("C00000000", MEMBER, "ATL-1 is done")
    for other in (
        {**written, "subtype": "message_changed"},
        {**written, "subtype": "channel_join"},
        {**written, "bot_id": "B00000000"},
        {**written, "text": "   "},
        {**written, "type": "reaction_added"},
        {"type": "message", "channel": "C00000000", "text": "no author"},
        None,
        "message",
    ):
        assert person_message(other) is None


def test_the_listener_acknowledges_first_and_sorts_what_arrives(
    fake_socket: type[FakeSocket],
) -> None:
    pressed: list[tuple[str, str, str]] = []
    said: list[tuple[str, str, str]] = []
    chat = SlackChat(BOT_TOKEN, APP_TOKEN)
    chat.listen(lambda *press: pressed.append(press), lambda *message: said.append(message))
    (handler,) = fake_socket.made[0].socket_mode_request_listeners
    acks: list[str] = []
    client = SimpleNamespace(send_socket_mode_response=lambda reply: acks.append(reply.envelope_id))

    def arrive(kind: str, payload: dict[str, Any]) -> None:
        handler(client, SimpleNamespace(type=kind, envelope_id=f"e{len(acks)}", payload=payload))

    event = {"type": "message", "channel": "C00000000", "user": MEMBER, "text": "ATL-1 is done"}
    arrive("events_api", {"event": event})
    arrive("events_api", {"event": {**event, "bot_id": "B00000000"}})
    arrive(
        "interactive",
        {
            "type": "block_actions",
            "user": {"id": MEMBER},
            "actions": [{"action_id": "proposal.accept", "value": "7"}],
        },
    )
    arrive("interactive", {"type": "view_submission", "user": {"id": MEMBER}})
    arrive("slash_commands", {})

    assert acks == ["e0", "e1", "e2", "e3", "e4"]  # Everything is acknowledged.
    assert said == [("C00000000", MEMBER, "ATL-1 is done")]
    assert pressed == [("proposal.accept", "7", MEMBER)]
