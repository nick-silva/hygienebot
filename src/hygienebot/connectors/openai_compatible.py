"""A model behind the OpenAI-style chat completions interface.

Many providers and local servers speak it: a hosted API with a key, or a
server on this machine with none. The bot asks for one thing through it, a
reply held to a JSON schema, and treats a server that cannot do that as
unusable.
"""

from __future__ import annotations

import asyncio
import copy
import json
from typing import Any

import httpx2
from pydantic import BaseModel, ValidationError

from hygienebot.connectors.base import Health
from hygienebot.connectors.ollama import (
    ANSWER_SECONDS,
    CONNECT_SECONDS,
    SCHEMA_NOTE,
    Gate,
    without_thinking,
)
from hygienebot.connectors.probes import probe_model
from hygienebot.ports import ModelOutputError, PortError, SchemaT
from hygienebot.redaction import redact

OPENAI_BASE_URL = "https://api.openai.com/v1"

CHECK_KEY = "Check the API key, and that it belongs to this provider."
CHECK_ADDRESS = "Check the address. It usually ends in /v1."


def strict_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """The model's JSON schema in the form strict structured output accepts.

    Every object must list all of its properties as required and allow no
    others. Pydantic leaves both out when a field has a default.
    """
    result = copy.deepcopy(schema.model_json_schema())

    def tighten(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and isinstance(node.get("properties"), dict):
                node["required"] = list(node["properties"])
                node["additionalProperties"] = False
            for value in node.values():
                tighten(value)
        elif isinstance(node, list):
            for item in node:
                tighten(item)

    tighten(result)
    return result


def _error_text(response: httpx2.Response) -> str:
    """The provider's own explanation, shortened and redacted. Empty when it gave none.

    The text ends up in a stored health summary, so anything the bot knows to
    be a secret is removed here and not only when the summary is printed.
    """
    try:
        body = response.json()
    except ValueError:
        return ""
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        error = error.get("message")
    return redact(error.strip()[:300]) if isinstance(error, str) else ""


class OpenAICompatibleModel:
    def __init__(
        self,
        model: str,
        *,
        base_url: str,
        api_key: str | None = None,
        provider: str = "an OpenAI-compatible endpoint",
        gate: Gate | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        answer_seconds: float = ANSWER_SECONDS,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.label = f"{model} on {provider}"
        self._api_key = api_key
        self._gate = gate
        self._transport = transport
        self._answer_seconds = answer_seconds
        # Some hosted models accept only their default temperature. The first
        # refusal is remembered, so later calls leave the setting out.
        self._send_temperature = True

    # --- the port --------------------------------------------------------------

    async def complete(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        if self._gate is not None:
            await asyncio.to_thread(self._gate.check)
        tight = strict_schema(schema)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SCHEMA_NOTE + json.dumps(tight)},
                {"role": "user", "content": prompt},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "schema": tight, "strict": True},
            },
        }
        if self._send_temperature:
            payload["temperature"] = 0
        try:
            reply = await self._call("POST", "/chat/completions", self._answer_seconds, payload)
        except _TemperatureRefused:
            self._send_temperature = False
            del payload["temperature"]
            reply = await self._call("POST", "/chat/completions", self._answer_seconds, payload)

        choices = reply.get("choices") if isinstance(reply, dict) else None
        choice = choices[0] if isinstance(choices, list) and choices else None
        message = choice.get("message") if isinstance(choice, dict) else None
        if not isinstance(message, dict):
            raise ModelOutputError("the provider's reply was not in the expected form")
        if message.get("refusal"):
            raise ModelOutputError("the model declined to answer")
        if isinstance(choice, dict) and choice.get("finish_reason") == "length":
            # Checked before the answer: a model still reasoning at the limit has none yet.
            raise ModelOutputError("the reply was cut off before it was complete")
        content = message.get("content")
        answer = without_thinking(content) if isinstance(content, str) else ""
        if not answer.strip():
            raise ModelOutputError("the reply was empty")
        try:
            return schema.model_validate_json(answer)
        except ValidationError as error:
            raise ModelOutputError(
                f"{error.error_count()} field(s) did not match {schema.__name__}"
            ) from error

    # --- the health check ------------------------------------------------------

    async def check(self) -> Health:
        """Make one schema-constrained call. That is the ability the bot depends on."""
        if self._gate is not None:
            try:
                await asyncio.to_thread(self._gate.check)
            except PortError as error:
                return Health.failing(
                    f"{self.label} was not called. {error}",
                    error.fix or "Free the GPU, then test again.",
                )
        return await probe_model(self, self.label)

    # --- internals -------------------------------------------------------------

    async def _call(
        self, method: str, path: str, seconds: float, payload: dict[str, Any] | None = None
    ) -> Any:
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        try:
            async with httpx2.AsyncClient(
                base_url=self.base_url,
                transport=self._transport,
                timeout=httpx2.Timeout(seconds, connect=CONNECT_SECONDS),
                headers=headers,
            ) as client:
                response = await client.request(method, path, json=payload)
        except (httpx2.ConnectError, httpx2.ConnectTimeout) as error:
            raise PortError(f"Nothing answered at {self.base_url}.", CHECK_ADDRESS) from error
        except httpx2.TimeoutException as error:
            raise PortError(
                f"The provider did not answer within {seconds:.0f} seconds.",
                "Try again, or choose a faster model.",
            ) from error
        except httpx2.HTTPError as error:
            raise PortError(
                f"The connection to the provider failed ({type(error).__name__}).",
                CHECK_ADDRESS,
            ) from error

        if response.status_code >= 400:
            raise self._refusal(response, payload)
        try:
            return response.json()
        except ValueError as error:
            raise PortError("The provider's reply was not JSON.", CHECK_ADDRESS) from error

    def _refusal(self, response: httpx2.Response, payload: dict[str, Any] | None) -> Exception:
        """Put a refused request in plain words, with the fix when there is one."""
        status = response.status_code
        detail = _error_text(response)
        said = f" It said: {detail}" if detail else ""
        lowered = detail.lower()
        if status in (401, 403):
            # Providers tend to quote part of the key back here, so their text is left out.
            return PortError("The provider did not accept the API key.", CHECK_KEY)
        if status == 404:
            if "model" in lowered:
                return PortError(
                    f"The provider has no model named {self.model}.{said}",
                    "Check the model's name against the provider's list.",
                )
            return PortError(
                f"The address {self.base_url} has no chat completions interface.", CHECK_ADDRESS
            )
        if status == 429:
            return PortError(
                f"The provider is limiting requests, or the account is out of credit.{said}",
                "Wait and try again, or check the account's limits and billing.",
            )
        if status == 400 and payload is not None:
            if "temperature" in payload and "temperature" in lowered:
                return _TemperatureRefused()
            if "response_format" in lowered or "json_schema" in lowered or "schema" in lowered:
                return PortError(
                    f"The provider refused the request for structured output.{said}",
                    "Choose a model that supports structured output with a JSON schema.",
                )
        return PortError(f"The provider answered with status {status}.{said}")


class _TemperatureRefused(Exception):
    """The model accepts only its default temperature. The call is retried without one."""
