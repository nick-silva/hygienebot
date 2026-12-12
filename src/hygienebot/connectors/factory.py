"""Turning settings into live connectors.

A connection's settings and secrets come from two places: what
`hygienebot connect` saved in the data directory, and environment variables
named HYGIENEBOT_<KIND>_<NAME>. The environment wins, so a deployment can
supply everything without a setup step.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from hygienebot.config import ENV_PREFIX, ConfigError
from hygienebot.connectors.anthropic_model import AnthropicModel
from hygienebot.connectors.base import Connector, ConnectorSpec, Health
from hygienebot.connectors.discord import DiscordChat
from hygienebot.connectors.jira import JiraTracker
from hygienebot.connectors.ollama import (
    DEFAULT_BASE_URL,
    DEFAULT_CONTEXT_TOKENS,
    Gate,
    OllamaModel,
)
from hygienebot.connectors.openai_compatible import OPENAI_BASE_URL, OpenAICompatibleModel
from hygienebot.connectors.registry import ConnectorRegistry
from hygienebot.connectors.slack import APP_TOKEN_PREFIX, BOT_TOKEN_PREFIX, SlackChat
from hygienebot.connectors.specs import DISCORD_SPEC, SLACK_SPEC, JiraConfig, LlmConfig
from hygienebot.datahome.secrets import SecretKeyError
from hygienebot.gpuguard import GpuBusyError, GpuGuard, guard_file_path, load_guard_config
from hygienebot.ports import PortError
from hygienebot.redaction import REDACTOR

Env = Mapping[str, str]
Secrets = Mapping[str, str]


@dataclass(frozen=True)
class Saved:
    """What `hygienebot connect` stored: settings by kind, and a way to read one secret."""

    settings: Callable[[str], Mapping[str, Any]]
    secret: Callable[[str], str | None]


def env_name(kind: str, setting: str) -> str:
    return f"{ENV_PREFIX}{kind}_{setting}".upper()


def settings_from_env(spec: ConnectorSpec, env: Env) -> dict[str, str]:
    """The settings for one connector that the environment supplies."""
    found: dict[str, str] = {}
    for setting in spec.config_model.model_fields:
        value = env.get(env_name(spec.kind, setting))
        if value:
            found[setting] = value
    return found


def secrets_from_env(spec: ConnectorSpec, env: Env) -> dict[str, str]:
    """The secrets for one connector that the environment supplies.

    Each one is handed to the redactor at once, so it cannot appear in a log
    line, a report or an error message from here on.
    """
    found: dict[str, str] = {}
    for field in spec.secret_fields:
        value = env.get(field.env_var(spec.kind))
        if value:
            REDACTOR.register(value)
            found[field.name] = value
    return found


def described_in_env(registry: ConnectorRegistry, env: Env) -> bool:
    """True when the environment says anything about any connection."""
    return any(
        settings_from_env(spec, env) or secrets_from_env(spec, env) for spec in registry.specs()
    )


class Misconfigured:
    """Stands in for a connector whose settings cannot be used, so the page can say why."""

    def __init__(self, summary: str, fix: str) -> None:
        self.summary = summary
        self.fix = fix

    async def check(self) -> Health:
        return Health.failing(self.summary, self.fix)


class GuardGate:
    """Lets a local model be called only inside a guarded run, with the GPU free."""

    def __init__(self, guard: GpuGuard, env: Env) -> None:
        self._guard = guard
        self._env = env

    def check(self) -> None:
        try:
            self._guard.ensure_guarded_run(self._env)
        except GpuBusyError as error:
            raise PortError(str(error), error.fix) from error


def on_this_machine(address: str) -> bool:
    host = urlsplit(address).hostname or ""
    return host in ("localhost", "::1") or host.startswith("127.")


def local_model_gate(address: str, env: Env) -> Gate | None:
    """The GPU guard as a gate, when the model server shares this machine's GPU."""
    if not on_this_machine(address):
        return None
    config = load_guard_config(env)
    if config is None:
        return None
    return GuardGate(GpuGuard(config, guard_file_path(env).parent), env)


GUARD_FILE_FIX = "Correct the GPU guard file. See docs/gpu-guard.md."
GOOGLE_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
HOSTED = {"openai": ("OpenAI", OPENAI_BASE_URL), "google": ("Google", GOOGLE_BASE_URL)}


def build_model(config: BaseModel, secrets: Secrets, env: Env) -> Connector:
    assert isinstance(config, LlmConfig)  # noqa: S101 - the registry pairs kind and settings
    key = secrets.get("api_key")
    if config.provider == "ollama":
        address = config.base_url or DEFAULT_BASE_URL
    elif config.provider in HOSTED or config.provider == "anthropic":
        name = HOSTED[config.provider][0] if config.provider in HOSTED else "Anthropic"
        if not key:
            return Misconfigured(
                f"{name} needs an API key.",
                f"Run `hygienebot connect llm`, or set {env_name('llm', 'api_key')}.",
            )
        if config.provider == "anthropic":
            return AnthropicModel(config.model, api_key=key, base_url=config.base_url)
        address = config.base_url or HOSTED[config.provider][1]
    elif config.provider == "openai_compatible":
        if not config.base_url:
            return Misconfigured(
                "An OpenAI-compatible endpoint needs its address.",
                f"Run `hygienebot connect llm`, or set {env_name('llm', 'base_url')}. "
                f"The address usually ends in /v1.",
            )
        address = config.base_url

    try:
        gate = local_model_gate(address, env)
    except ConfigError as error:
        # A guard file that cannot be read must stop local calls, not wave them through.
        return Misconfigured(str(error), GUARD_FILE_FIX)
    if config.provider == "ollama":
        context = config.context_tokens or DEFAULT_CONTEXT_TOKENS
        return OllamaModel(config.model, base_url=address, gate=gate, context_tokens=context)
    provider = HOSTED.get(config.provider, ("an OpenAI-compatible endpoint", ""))[0]
    return OpenAICompatibleModel(
        config.model, base_url=address, api_key=key, provider=provider, gate=gate
    )


def build_slack(_config: BaseModel, secrets: Secrets, _env: Env) -> Connector:
    # A swapped pair of tokens is the usual mistake, and Slack's own error for it
    # is hard to read. The message names the setting and never repeats a value.
    checks = (("bot_token", BOT_TOKEN_PREFIX, "bot"), ("app_token", APP_TOKEN_PREFIX, "app-level"))
    for name, prefix, kind in checks:
        if not secrets[name].startswith(prefix):
            variable = env_name(SLACK_SPEC.kind, name)
            return Misconfigured(
                f"The value in {variable} is not a Slack {kind} token.",
                f"A Slack {kind} token starts with {prefix}. Check that the two tokens "
                f"are not swapped.",
            )
    return SlackChat(secrets["bot_token"], secrets["app_token"])


def build_discord(_config: BaseModel, secrets: Secrets, _env: Env) -> Connector:
    # The app's pages show three values that look alike. Only the bot token has
    # three parts with dots between. The message never repeats the value.
    if secrets["bot_token"].count(".") != 2:
        variable = env_name(DISCORD_SPEC.kind, "bot_token")
        return Misconfigured(
            f"The value in {variable} is not a Discord bot token.",
            "A bot token has three parts with dots between them. Copy it from the app's "
            "Bot page with Reset Token. The Client Secret and the Public Key are other values.",
        )
    return DiscordChat(secrets["bot_token"])


def build_jira(config: BaseModel, secrets: Secrets, _env: Env) -> Connector:
    assert isinstance(config, JiraConfig)  # noqa: S101 - the registry pairs kind and settings
    return JiraTracker(
        config.site_url,
        config.email,
        secrets["api_token"],
        through_gateway=config.auth == "service_account",
    )


BUILDERS: dict[str, Callable[[Any, Secrets, Env], Connector]] = {
    "discord": build_discord,
    "jira": build_jira,
    "llm": build_model,
    "slack": build_slack,
}


def _problems(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'settings'}: {item['msg']}"
        for item in error.errors()
    )


def build_one(spec: ConnectorSpec, raw: Mapping[str, Any], secrets: Secrets, env: Env) -> Connector:
    """Build one connector, or a stand-in that says why it cannot be built."""
    builder = BUILDERS.get(spec.kind)
    if builder is None:
        return Misconfigured(
            f"{spec.title} cannot be connected yet. That part of the bot is not built.",
            "The roadmap in docs/roadmap.md shows when it arrives.",
        )
    try:
        config = spec.config_model.model_validate(dict(raw))
    except ValidationError as error:
        names = ", ".join(
            env_name(spec.kind, setting) for setting in spec.config_model.model_fields
        )
        return Misconfigured(
            f"The {spec.title} settings are not valid. {_problems(error)}.",
            f"Run `hygienebot connect {spec.kind}`, or correct the environment "
            f"variables ({names}).",
        )
    absent = [field for field in spec.secret_fields if field.required and field.name not in secrets]
    if absent:
        return Misconfigured(
            f"{spec.title} is missing its {absent[0].label.lower()}.",
            f"Run `hygienebot connect {spec.kind}`, or set "
            f"{absent[0].env_var(spec.kind)}. {absent[0].help}",
        )
    return builder(config, secrets, env)


def build_connectors(
    registry: ConnectorRegistry, env: Env, saved: Saved | None = None
) -> dict[str, Connector]:
    """Build a connector for every kind that has settings or secrets from anywhere."""
    live: dict[str, Connector] = {}
    for spec in registry.specs():
        raw: dict[str, Any] = dict(saved.settings(spec.kind)) if saved is not None else {}
        secrets: dict[str, str] = {}
        if saved is not None:
            try:
                for field in spec.secret_fields:
                    value = saved.secret(field.store_name(spec.kind))
                    if value:
                        secrets[field.name] = value
            except SecretKeyError as error:
                live[spec.kind] = Misconfigured(
                    str(error), f"Run `hygienebot connect {spec.kind}` to enter it again."
                )
                continue
        raw.update(settings_from_env(spec, env))
        secrets.update(secrets_from_env(spec, env))
        if raw or secrets:
            live[spec.kind] = build_one(spec, raw, secrets, env)
    return live


def connectors_from_env(registry: ConnectorRegistry, env: Env) -> dict[str, Connector]:
    """Build connectors from the environment alone."""
    return build_connectors(registry, env)
