"""A language model whose answers are scripted."""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, ValidationError

from hygienebot.connectors.base import Health
from hygienebot.connectors.probes import ModelProbe, probe_model
from hygienebot.ports import ModelOutputError, SchemaT

Responder = Callable[[str], object]


class FakeModel:
    """Stands in for an LLM. Each schema has a scripted answer, validated like a real reply."""

    def __init__(self, *, name: str = "stand-in model", structured_output: bool = True) -> None:
        self.name = name
        self.structured_output = structured_output
        self.prompts: list[str] = []
        self._responders: dict[type[BaseModel], Responder] = {
            ModelProbe: lambda _prompt: {"answer": 4, "status": "ready"},
        }

    def script(self, schema: type[BaseModel], responder: Responder) -> None:
        """Set what the model returns when asked for `schema`."""
        self._responders[schema] = responder

    async def complete(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        self.prompts.append(prompt)
        if not self.structured_output:
            raise ModelOutputError("the reply was free text, not the requested fields")
        responder = self._responders.get(schema)
        if responder is None:
            raise ModelOutputError(f"no scripted answer for {schema.__name__}")
        try:
            return schema.model_validate(responder(prompt))
        except ValidationError as error:
            raise ModelOutputError(
                f"{error.error_count()} field(s) did not match {schema.__name__}"
            ) from error

    async def check(self) -> Health:
        return await probe_model(self, f"The {self.name}")
