"""A stand-in for Slack's Web API, following the examples in Slack's method reference."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

from slack_sdk import WebClient

from hygienebot.connectors.slack_manifest import BOT_SCOPES
from tests.webstub import StubReply, StubRequest

# Token-shaped strings are put together at run time, never written out whole.
BOT_TOKEN = "xo" + "xb-" + "0" * 12 + "-stand-in"
APP_TOKEN = "xa" + "pp-" + "1-" + "0" * 12 + "-stand-in"
MEMBER = "U00000000"
BOT_ENV = "HYGIENEBOT_SLACK_BOT_TOKEN"
APP_ENV = "HYGIENEBOT_SLACK_APP_TOKEN"


class FakeSlack:
    """Just enough of Slack's Web API for the calls the bot makes."""

    def __init__(self) -> None:
        self.scopes: str | None = ",".join(BOT_SCOPES)
        self.errors: dict[str, dict[str, object]] = {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def __call__(self, request: StubRequest) -> StubReply:
        method = request.path.removeprefix("/api/")
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        self.calls.append((method, token, self._arguments(request)))
        if method in self.errors:
            return self._reply({"ok": False, **self.errors[method]})
        if method == "auth.test":
            reply = {
                "ok": True,
                "url": "https://example.com/",
                "team": "Acme Sandbox",
                "user": "hygienebot",
                "team_id": "T00000000",
                "user_id": "U0000000B",
                "bot_id": "B00000000",
            }
            return self._reply(reply, with_scopes=True)
        if method == "conversations.open":
            return self._reply({"ok": True, "channel": {"id": "D00000000"}})
        if method == "chat.postMessage":
            sent = {"ok": True, "channel": "D00000000", "ts": "1700000000.000100"}
            return self._reply(sent)
        if method == "apps.connections.open":
            return self._reply({"ok": True, "url": "wss://example.com/link"})
        return self._reply({"ok": False, "error": "unknown_method"})

    @staticmethod
    def _arguments(request: StubRequest) -> dict[str, Any]:
        if not request.body:
            return {}
        text = request.body.decode()
        if text.startswith("{"):
            loaded: dict[str, Any] = json.loads(text)
            return loaded
        return {name: values[0] for name, values in parse_qs(text).items()}

    def _reply(self, payload: dict[str, object], *, with_scopes: bool = False) -> StubReply:
        headers = {"X-OAuth-Scopes": self.scopes} if with_scopes and self.scopes else {}
        return StubReply(200, json.dumps(payload).encode(), headers)

    def methods(self) -> list[str]:
        return [method for method, _token, _arguments in self.calls]


def ask_for_a_socket(app_token: str, client: WebClient) -> None:
    """Stands in for opening Socket Mode: asks for the address and stops there.

    The stand-in has no WebSocket to connect to. The real connection is tried
    against a real workspace, by hand.
    """
    client.apps_connections_open(app_token=app_token)
