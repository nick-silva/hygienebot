"""Claude, through Anthropic's own SDK.

One call shape is used: a prompt in, and a reply held to a JSON schema by the
API's structured output. No sampling or thinking settings are sent, because the
current models reject some of them and their defaults suit this job.
"""

from __future__ import annotations

from typing import Any

import anthropic
import httpx2
from pydantic import ValidationError

from hygienebot.connectors.base import Health
from hygienebot.connectors.openai_compatible import strict_schema
from hygienebot.connectors.probes import probe_model
from hygienebot.ports import ModelOutputError, PortError, SchemaT
from hygienebot.redaction import redact

REPLY_TOKENS = 8192
ANSWER_SECONDS = 300.0
CHECK_KEY = "Check the API key. It comes from the Claude Console."


class AnthropicModel:
    def __init__(
        self,
        model: str,
        *,
        api_key: str,
        base_url: str | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        self.label = f"{model} on Anthropic"
        self._api_key = api_key
        self._base_url = base_url
        self._transport = transport

    async def complete(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        http = httpx2.AsyncClient(transport=self._transport, timeout=ANSWER_SECONDS)
        try:
            async with anthropic.AsyncAnthropic(
                api_key=self._api_key, base_url=self._base_url, http_client=http, max_retries=1
            ) as client:
                reply = await client.messages.create(
                    model=self.model,
                    max_tokens=REPLY_TOKENS,
                    messages=[{"role": "user", "content": prompt}],
                    output_config={
                        "format": {"type": "json_schema", "schema": strict_schema(schema)}
                    },
                )
        except anthropic.AuthenticationError as error:
            raise PortError("Anthropic did not accept the API key.", CHECK_KEY) from error
        except anthropic.PermissionDeniedError as error:
            raise PortError(
                "The API key is not allowed to use this model.",
                "Check the key's workspace and the model's name in the Claude Console.",
            ) from error
        except anthropic.NotFoundError as error:
            raise PortError(
                f"Anthropic has no model named {self.model}.",
                "Check the model's name against Anthropic's list of models.",
            ) from error
        except anthropic.RateLimitError as error:
            raise PortError(
                "Anthropic is limiting requests for this key.",
                "Wait and try again, or check the account's limits.",
            ) from error
        except anthropic.APIStatusError as error:
            detail = redact(str(getattr(error, "message", ""))[:300])
            raise PortError(
                f"Anthropic answered with status {error.status_code}. It said: {detail}"
            ) from error
        except anthropic.APIConnectionError as error:
            raise PortError(
                "Anthropic could not be reached.",
                "Check the network connection of the machine the bot runs on.",
            ) from error

        if reply.stop_reason == "refusal":
            raise ModelOutputError("the model declined to answer")
        if reply.stop_reason == "max_tokens":
            raise ModelOutputError("the reply was cut off before it was complete")
        text = next((block.text for block in reply.content if block.type == "text"), "")
        if not text.strip():
            raise ModelOutputError("the reply was empty")
        try:
            return schema.model_validate_json(text)
        except ValidationError as error:
            raise ModelOutputError(
                f"{error.error_count()} field(s) did not match {schema.__name__}"
            ) from error

    async def check(self) -> Health:
        """Make one schema-constrained call. That is the ability the bot depends on."""
        return await probe_model(self, self.label)


__all__: list[Any] = ["AnthropicModel"]
