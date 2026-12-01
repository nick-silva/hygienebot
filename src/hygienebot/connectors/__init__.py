"""Connections to outside systems.

A connector declares what it is, what it needs and what it provides, and can
check its own health. Three are required (chat, tracker and model); every other
connector is optional and unlocks named features.
"""

from hygienebot.connectors.base import (
    Capability,
    Category,
    Connector,
    ConnectorSpec,
    Health,
    HealthStatus,
    SecretField,
)
from hygienebot.connectors.registry import ConnectorRegistry, default_registry

__all__ = [
    "Capability",
    "Category",
    "Connector",
    "ConnectorRegistry",
    "ConnectorSpec",
    "Health",
    "HealthStatus",
    "SecretField",
    "default_registry",
]
