"""The set of connectors this build knows about."""

from __future__ import annotations

from collections.abc import Iterable

from hygienebot.connectors.base import Capability, ConnectorSpec
from hygienebot.connectors.specs import REQUIRED_SPECS


class UnknownConnectorError(KeyError):
    """No connector of this kind is registered."""


class ConnectorRegistry:
    def __init__(self, specs: Iterable[ConnectorSpec] = ()) -> None:
        self._specs: dict[str, ConnectorSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: ConnectorSpec) -> None:
        if spec.kind in self._specs:
            raise ValueError(f"A connector of kind '{spec.kind}' is already registered.")
        self._specs[spec.kind] = spec

    def get(self, kind: str) -> ConnectorSpec:
        try:
            return self._specs[kind]
        except KeyError:
            raise UnknownConnectorError(kind) from None

    def specs(self) -> list[ConnectorSpec]:
        """Every connector, required ones first, in the order they were registered."""
        ordered = list(self._specs.values())
        return [s for s in ordered if s.required] + [s for s in ordered if not s.required]

    def required(self) -> list[ConnectorSpec]:
        return [spec for spec in self._specs.values() if spec.required]

    def providers_of(self, capability: Capability) -> list[ConnectorSpec]:
        return [spec for spec in self._specs.values() if capability in spec.capabilities]


def default_registry() -> ConnectorRegistry:
    return ConnectorRegistry(REQUIRED_SPECS)
