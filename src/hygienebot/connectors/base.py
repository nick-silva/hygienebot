"""What every connector declares, and the result of a health check."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel

from hygienebot.config import ENV_PREFIX


class Category(StrEnum):
    CHAT = "chat"
    TRACKER = "tracker"
    MODEL = "model"
    DOCUMENTS = "documents"
    CODE = "code"


class Capability(StrEnum):
    """Things a feature can require. A feature is offered only when a connection provides them."""

    CHAT_DIRECT_MESSAGE = "chat.direct_message"
    CHAT_READ_CHANNEL = "chat.read_channel"
    TRACKER_READ = "tracker.read"
    TRACKER_WRITE = "tracker.write"
    MODEL_STRUCTURED_OUTPUT = "model.structured_output"


class HealthStatus(StrEnum):
    OK = "ok"
    FAILING = "failing"
    NOT_CONFIGURED = "not_configured"


@dataclass(frozen=True)
class Health:
    """The outcome of one check: a status, one plain sentence, and the fix when there is one."""

    status: HealthStatus
    summary: str
    fix: str | None = None

    @classmethod
    def ok(cls, summary: str) -> Health:
        return cls(HealthStatus.OK, summary)

    @classmethod
    def failing(cls, summary: str, fix: str) -> Health:
        return cls(HealthStatus.FAILING, summary, fix)

    @classmethod
    def not_configured(cls, summary: str, fix: str | None = None) -> Health:
        return cls(HealthStatus.NOT_CONFIGURED, summary, fix)


@dataclass(frozen=True)
class SecretField:
    """One secret a connector needs, such as a token."""

    name: str
    label: str
    help: str
    required: bool = True

    def env_var(self, kind: str) -> str:
        """The environment variable that can supply this secret instead of the wizard."""
        return f"{ENV_PREFIX}{kind}_{self.name}".upper()

    def store_name(self, kind: str) -> str:
        """The name this secret is stored under."""
        return f"{kind}.{self.name}"


@dataclass(frozen=True)
class ConnectorSpec:
    """A connector's declaration. Setup forms and the Connections page are built from it."""

    kind: str
    title: str
    category: Category
    required: bool
    auth_methods: tuple[str, ...]
    config_model: type[BaseModel]
    secret_fields: tuple[SecretField, ...]
    capabilities: frozenset[Capability]
    unlocks: str


class Connector(Protocol):
    async def check(self) -> Health:
        """Prove the connection works right now, or say exactly what to fix."""
        ...
