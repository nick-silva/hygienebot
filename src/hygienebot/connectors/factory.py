"""Turning settings into live connectors.

Until the setup wizard exists, a connection's settings and secrets come from
environment variables named HYGIENEBOT_<KIND>_<NAME>. The wizard will store
the same things in the database, with the secrets encrypted.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from hygienebot.config import ENV_PREFIX, ConfigError
from hygienebot.connectors.base import Connector, ConnectorSpec, Health
from hygienebot.connectors.ollama import DEFAULT_BASE_URL, Gate, OllamaModel
from hygienebot.connectors.registry import ConnectorRegistry
from hygienebot.connectors.slack import APP_TOKEN_PREFIX, BOT_TOKEN_PREFIX, SlackChat
from hygienebot.connectors.specs import SLACK_SPEC, LlmConfig
from hygienebot.gpuguard import GpuBusyError, GpuGuard, guard_file_path, load_guard_config
from hygienebot.ports import PortError
from hygienebot.redaction import REDACTOR

Env = Mapping[str, str]
Secrets = Mapping[str, str]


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


def build_model(config: BaseModel, _secrets: Secrets, env: Env) -> Connector:
    assert isinstance(config, LlmConfig)  # noqa: S101 - the registry pairs kind and settings
    if config.provider != "ollama":
        return Misconfigured(
            f"The provider {config.provider} is not built yet. Today the bot can use a "
            f"local model through Ollama.",
            f"Set {env_name('llm', 'provider')} to ollama. Hosted providers arrive later "
            f"in milestone M0.",
        )
    address = config.base_url or DEFAULT_BASE_URL
    try:
        gate = local_model_gate(address, env)
    except ConfigError as error:
        # A guard file that cannot be read must stop local calls, not wave them through.
        return Misconfigured(str(error), "Correct the GPU guard file. See docs/gpu-guard.md.")
    return OllamaModel(config.model, base_url=address, gate=gate)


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


BUILDERS: dict[str, Callable[[Any, Secrets, Env], Connector]] = {
    "llm": build_model,
    "slack": build_slack,
}


def _problems(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'settings'}: {item['msg']}"
        for item in error.errors()
    )


def connectors_from_env(registry: ConnectorRegistry, env: Env) -> dict[str, Connector]:
    """Build a connector for every kind the environment has settings or secrets for."""
    live: dict[str, Connector] = {}
    for spec in registry.specs():
        raw = settings_from_env(spec, env)
        secrets = secrets_from_env(spec, env)
        if not raw and not secrets:
            continue
        builder = BUILDERS.get(spec.kind)
        if builder is None:
            live[spec.kind] = Misconfigured(
                f"{spec.title} cannot be connected yet. That part of the bot is not built.",
                "The roadmap in docs/roadmap.md shows when it arrives.",
            )
            continue
        try:
            config = spec.config_model.model_validate(raw)
        except ValidationError as error:
            names = ", ".join(env_name(spec.kind, setting) for setting in raw)
            live[spec.kind] = Misconfigured(
                f"The {spec.title} settings are not valid. {_problems(error)}.",
                f"Correct the settings ({names}), or add the one that is missing.",
            )
            continue
        absent = [f for f in spec.secret_fields if f.required and f.name not in secrets]
        if absent:
            live[spec.kind] = Misconfigured(
                f"{spec.title} is missing its {absent[0].label.lower()}.",
                f"Set {absent[0].env_var(spec.kind)}. {absent[0].help}",
            )
            continue
        live[spec.kind] = builder(config, secrets, env)
    return live
