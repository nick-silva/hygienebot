"""The Slack app manifest: what the bot asks Slack for, and a link that creates the app.

Each workspace creates its own Slack app from this manifest, so the tokens
belong to the team and never to this project. The manifest asks for the
permissions today's features need and no more. When a later feature needs a
new permission, this file changes and the health check says what is missing.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import yaml

DEFAULT_NAME = "Hygiene Bot"
NAME_LIMIT = 35
DESCRIPTION = "Keeps the tracker in step with what the team says."
CREATE_APP_ADDRESS = "https://api.slack.com/apps?new_app=1&manifest_json="

# Every permission the bot asks for, with the reason a person will want to know.
BOT_SCOPES: dict[str, str] = {
    "chat:write": "Send messages as the bot.",
    "im:write": "Open a direct message with one person.",
    "channels:history": "Read messages in public channels the bot was added to.",
    "groups:history": "Read messages in private channels the bot was added to.",
    "im:history": "Read standup notes a person sends the bot by direct message.",
}
NOTES_SCOPE = "im:history"
"""The one permission older installs lack. Without it only notes by direct message are off."""

# What the bot asks Slack to tell it about, over the connection it opens.
BOT_EVENTS: tuple[str, ...] = ("message.channels", "message.groups", "message.im")


def build_manifest(name: str = DEFAULT_NAME) -> dict[str, Any]:
    """The manifest as Slack's create-app page expects it."""
    name = name.strip()
    if not name or len(name) > NAME_LIMIT:
        raise ValueError(f"The app name must be 1 to {NAME_LIMIT} characters.")
    return {
        "display_information": {"name": name, "description": DESCRIPTION},
        "features": {
            "app_home": {
                "home_tab_enabled": False,
                # People can read the bot's messages and write back to it.
                "messages_tab_enabled": True,
                "messages_tab_read_only_enabled": False,
            },
            "bot_user": {"display_name": name, "always_online": True},
        },
        "oauth_config": {"scopes": {"bot": list(BOT_SCOPES)}},
        "settings": {
            # Button presses arrive over the same connection the bot opens.
            "event_subscriptions": {"bot_events": list(BOT_EVENTS)},
            "interactivity": {"is_enabled": True},
            "org_deploy_enabled": False,
            # Events arrive over a connection the bot opens, so it needs no public address.
            "socket_mode_enabled": True,
            "token_rotation_enabled": False,
        },
    }


def manifest_yaml(manifest: dict[str, Any]) -> str:
    return yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True)


def create_app_url(manifest: dict[str, Any]) -> str:
    """A link to Slack's create-app page with the manifest already filled in."""
    compact = json.dumps(manifest, separators=(",", ":"), ensure_ascii=False)
    return CREATE_APP_ADDRESS + quote(compact, safe="")
