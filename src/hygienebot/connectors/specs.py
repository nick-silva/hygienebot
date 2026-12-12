"""Declarations for the required connections: a chat system, the tracker and a model."""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hygienebot.connectors.base import Capability, Category, ConnectorSpec, SecretField
from hygienebot.connectors.ollama import DEFAULT_CONTEXT_TOKENS, SMALLEST_CONTEXT_TOKENS


class SlackConfig(BaseModel):
    """Slack needs no settings beyond its two tokens: Socket Mode uses no address."""

    model_config = ConfigDict(extra="forbid")


class DiscordConfig(BaseModel):
    """Discord needs no settings beyond its bot token: the gateway uses no address of ours."""

    model_config = ConfigDict(extra="forbid")


class JiraConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_url: str = Field(
        title="Site address",
        description="Your Jira Cloud address, such as https://your-team.atlassian.net",
    )
    email: str = Field(
        title="Account email",
        description="The account that owns the API token. A dedicated bot account is best.",
    )

    @field_validator("site_url")
    @classmethod
    def _secure_address(cls, value: str) -> str:
        parts = urlsplit(value.strip())
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("must be an https address such as https://your-team.atlassian.net")
        return f"https://{parts.netloc}"

    auth: Literal["api_token", "service_account"] = Field(
        default="api_token",
        title="Sign-in method",
        description="An API token on a bot account, or a scoped token on a service account.",
    )


class LlmConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["ollama", "openai_compatible", "anthropic", "openai", "google"] = Field(
        default="ollama",
        title="Provider",
        description="A local model through Ollama, or a hosted provider with an API key.",
    )
    model: str = Field(title="Model", description="The model name as the provider spells it.")
    base_url: str | None = Field(
        default=None,
        title="Address",
        description="Only for local or OpenAI-compatible endpoints.",
    )
    context_tokens: int | None = Field(
        default=None,
        ge=SMALLEST_CONTEXT_TOKENS,
        title="Context size",
        description=(
            "Only for a local model through Ollama: how many tokens one call may hold, "
            f"prompt and reply together. Empty means {DEFAULT_CONTEXT_TOKENS}."
        ),
    )

    @field_validator("base_url")
    @classmethod
    def _web_address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("must be an http or https address")
        if parts.username or parts.password:
            raise ValueError("must not contain a user name or password; a key has its own setting")
        return value


SLACK_SPEC = ConnectorSpec(
    kind="slack",
    title="Slack",
    category=Category.CHAT,
    required=True,
    auth_methods=("bot token and app-level token",),
    config_model=SlackConfig,
    secret_fields=(
        SecretField(
            name="bot_token",
            label="Bot token",
            help="From the app's OAuth & Permissions page after you install it.",
        ),
        SecretField(
            name="app_token",
            label="App-level token",
            help="From the app's Basic Information page, with the connections:write scope.",
        ),
    ),
    capabilities=frozenset({Capability.CHAT_DIRECT_MESSAGE, Capability.CHAT_READ_CHANNEL}),
    unlocks="Reading standup threads and sending each owner a proposal by direct message.",
)

DISCORD_SPEC = ConnectorSpec(
    kind="discord",
    title="Discord",
    category=Category.CHAT,
    required=True,
    auth_methods=("bot token",),
    config_model=DiscordConfig,
    secret_fields=(
        SecretField(
            name="bot_token",
            label="Bot token",
            help="From the app's Bot page: press Reset Token and copy it.",
        ),
    ),
    capabilities=frozenset({Capability.CHAT_DIRECT_MESSAGE, Capability.CHAT_READ_CHANNEL}),
    unlocks="Reading the standup channel and sending each owner a proposal by direct message.",
)

JIRA_SPEC = ConnectorSpec(
    kind="jira",
    title="Jira Cloud",
    category=Category.TRACKER,
    required=True,
    auth_methods=("API token on a bot account", "scoped token on a service account"),
    config_model=JiraConfig,
    secret_fields=(
        SecretField(
            name="api_token",
            label="API token",
            help="Created by the bot account. Atlassian tokens expire within 365 days.",
        ),
    ),
    capabilities=frozenset({Capability.TRACKER_READ, Capability.TRACKER_WRITE}),
    unlocks="Comparing what was said with the tracker, and applying accepted changes.",
)

LLM_SPEC = ConnectorSpec(
    kind="llm",
    title="Language model",
    category=Category.MODEL,
    required=True,
    auth_methods=("local model, no key", "provider API key"),
    config_model=LlmConfig,
    secret_fields=(
        SecretField(
            name="api_key",
            label="API key",
            help="Not needed for a local model.",
            required=False,
        ),
    ),
    capabilities=frozenset({Capability.MODEL_STRUCTURED_OUTPUT}),
    unlocks="Reading plain-language updates and drafting the wording of each fix.",
)

# An install talks to one chat system. Whichever is connected fills that place.
REQUIRED_SPECS: tuple[ConnectorSpec, ...] = (SLACK_SPEC, DISCORD_SPEC, JIRA_SPEC, LLM_SPEC)
