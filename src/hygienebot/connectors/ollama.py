"""A local model behind Ollama's own HTTP interface.

The native interface is used, not the OpenAI-compatible one. It takes a JSON
schema that the server enforces while the model writes, and it reports how
long a reply took and how much of the model sits on the GPU.

Every call sets the size of the model's context itself. Left to the server, the
context can be smaller than the prompt, and the server then drops part of the
prompt without saying so. A prompt that might not fit is not sent at all.
"""

from __future__ import annotations

import asyncio
import json
import math
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2
from pydantic import ValidationError

from hygienebot.connectors.base import Health, HealthStatus
from hygienebot.connectors.probes import probe_model
from hygienebot.ports import ModelOutputError, PortError, PromptTooLongError, SchemaT

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
CONNECT_SECONDS = 5.0
LOOKUP_SECONDS = 15.0
# Generous on purpose: the first call also loads the model from disk.
ANSWER_SECONDS = 600.0

# The context holds the prompt and the reply together. The reply gets half of
# it, up to REPLY_TOKENS, and a model's reasoning counts as part of the reply.
DEFAULT_CONTEXT_TOKENS = 8192
SMALLEST_CONTEXT_TOKENS = 4096
REPLY_TOKENS = 4096
# Tokenizers differ by model and none ships with the bot, so the size of a
# prompt is guessed from its UTF-8 bytes. English prose runs nearer four bytes
# to a token, so three errs on the high side.
BYTES_PER_TOKEN = 3
# Room for what a chat template adds around the messages.
TEMPLATE_TOKENS = 32

SCHEMA_NOTE = "Reply with one JSON object that matches this JSON schema, and nothing else:\n"
CHECK_ADDRESS = "Start Ollama, or correct the address of the model server."
CONTEXT_FIX = (
    "Give the model a larger context with HYGIENEBOT_LLM_CONTEXT_TOKENS or "
    "`hygienebot connect llm`, if the GPU has room for it. `hygienebot doctor` then "
    "shows how much of the model is still on the GPU."
)
THINKING_ENDS = "</think>"


class Gate(Protocol):
    def check(self) -> None:
        """Raise PortError when the model must not be called right now."""
        ...


@dataclass(frozen=True)
class CallStats:
    """What the server reported about one reply."""

    seconds: float
    loading_seconds: float
    prompt_tokens: int
    reply_tokens: int


def canonical(name: str) -> str:
    """A model name with its tag, the way the server lists it."""
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def _error_text(response: httpx2.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return "no detail given"
    detail = body.get("error") if isinstance(body, dict) else None
    return detail[:200] if isinstance(detail, str) and detail else "no detail given"


def _number(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def estimate_tokens(*texts: str) -> int:
    """How many tokens these texts take as one call's messages, guessed on the high side."""
    size = sum(len(text.encode("utf-8")) for text in texts)
    return TEMPLATE_TOKENS + math.ceil(size / BYTES_PER_TOKEN)


def without_thinking(content: str) -> str:
    """The answer alone, when a server leaves a reasoning model's thinking in front of it.

    Ollama passes thinking apart from the answer, and it is never read. Older
    versions, and some other servers, put it first in the reply, between
    <think> and </think>, or with only the closing tag when the template
    opened it. An answer that starts as a JSON object is left as it is.
    """
    if content.lstrip().startswith("{") or THINKING_ENDS not in content:
        return content
    return content.split(THINKING_ENDS, 1)[1]


class OllamaModel:
    def __init__(
        self,
        model: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        gate: Gate | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        answer_seconds: float = ANSWER_SECONDS,
        context_tokens: int = DEFAULT_CONTEXT_TOKENS,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.label = f"{model} on Ollama"
        self.context_tokens = context_tokens
        self.reply_tokens = min(REPLY_TOKENS, context_tokens // 2)
        self.last_call: CallStats | None = None
        self._gate = gate
        self._transport = transport
        self._answer_seconds = answer_seconds

    # --- the port --------------------------------------------------------------

    async def complete(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        if self._gate is not None:
            await asyncio.to_thread(self._gate.check)
        json_schema = schema.model_json_schema()
        system = SCHEMA_NOTE + json.dumps(json_schema)
        self._make_room(system, prompt)
        reply = await self._call(
            "POST",
            "/api/chat",
            seconds=self._answer_seconds,
            payload={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                # The server holds the model to this schema as it writes.
                "format": json_schema,
                "stream": False,
                "options": {
                    "temperature": 0,
                    "num_ctx": self.context_tokens,
                    "num_predict": self.reply_tokens,
                },
            },
        )
        if not isinstance(reply, dict):
            raise ModelOutputError("the model server's reply was not in the expected form")
        stats = self.last_call = CallStats(
            seconds=_number(reply.get("total_duration")) / 1e9,
            loading_seconds=_number(reply.get("load_duration")) / 1e9,
            prompt_tokens=int(_number(reply.get("prompt_eval_count"))),
            reply_tokens=int(_number(reply.get("eval_count"))),
        )
        if reply.get("done_reason") == "length":
            # Checked before the answer: a model still reasoning at the limit has none yet.
            raise ModelOutputError(
                f"the reply was cut off at {self.reply_tokens:,} tokens, reasoning included"
            )
        if stats.prompt_tokens + stats.reply_tokens >= self.context_tokens:
            # The guess at the prompt's size was too low. Asking again would not help.
            raise PromptTooLongError(
                f"The prompt and the reply filled the model's context of "
                f"{self.context_tokens:,} tokens, so the server may have dropped part of "
                "the prompt. The answer was not used.",
                CONTEXT_FIX,
            )
        message = reply.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        answer = without_thinking(content) if isinstance(content, str) else ""
        if not answer.strip():
            raise ModelOutputError("the reply was empty")
        try:
            return schema.model_validate_json(answer)
        except ValidationError as error:
            raise ModelOutputError(
                f"{error.error_count()} field(s) did not match {schema.__name__}"
            ) from error

    def _make_room(self, *texts: str) -> None:
        """Refuse a prompt that might not fit, rather than let the server cut it short."""
        needed = estimate_tokens(*texts)
        room = self.context_tokens - self.reply_tokens
        if needed > room:
            raise PromptTooLongError(
                f"The prompt comes to about {needed:,} tokens, and the model's context of "
                f"{self.context_tokens:,} tokens has room for {room:,} once "
                f"{self.reply_tokens:,} are kept for the reply. It was not sent.",
                CONTEXT_FIX,
            )

    # --- the health check ------------------------------------------------------

    async def check(self) -> Health:
        """Reach the server, find the model, and make one schema-constrained call."""
        if self._gate is not None:
            try:
                await asyncio.to_thread(self._gate.check)
            except PortError as error:
                return Health.failing(
                    f"{self.label} was not called. {error}",
                    error.fix or "Free the GPU, then test again.",
                )
        try:
            listing = await self._call("GET", "/api/tags", seconds=LOOKUP_SECONDS)
        except PortError as error:
            return Health.failing(str(error), error.fix or CHECK_ADDRESS)
        installed = self._names(listing)
        if installed is None:
            return Health.failing(
                f"The server at {self.base_url} did not answer the way Ollama does.",
                CHECK_ADDRESS,
            )
        if canonical(self.model) not in installed:
            have = ", ".join(sorted(installed)) or "none"
            return Health.failing(
                f"The model {self.model} is not installed on the model server. Installed: {have}.",
                f"Run `ollama pull {self.model}`, or choose a model that is installed.",
            )

        health = await probe_model(self, self.label)
        if health.status is not HealthStatus.OK:
            return health
        return Health.ok(f"{health.summary}{self._timing_note()}{await self._gpu_note()}")

    def _timing_note(self) -> str:
        stats = self.last_call
        if stats is None or stats.seconds <= 0:
            return ""
        note = f" It took {stats.seconds:.0f} seconds"
        if stats.loading_seconds >= 1:
            note += f", {stats.loading_seconds:.0f} of them loading the model"
        return f"{note}."

    async def _gpu_note(self) -> str:
        """Say how much of the model is on the GPU. Slow replies usually trace back to this."""
        try:
            listing = await self._call("GET", "/api/ps", seconds=LOOKUP_SECONDS)
        except PortError:
            return ""
        models = listing.get("models") if isinstance(listing, dict) else None
        for entry in models if isinstance(models, list) else []:
            if not isinstance(entry, dict) or entry.get("name") != canonical(self.model):
                continue
            size, on_gpu = _number(entry.get("size")), _number(entry.get("size_vram"))
            if size <= 0:
                return ""
            # How much fits on the GPU depends on the context, so the report names it.
            context = f"with a context of {self.context_tokens:,} tokens"
            if on_gpu >= size:
                return f" The model is entirely on the GPU, {context}."
            if on_gpu <= 0:
                return " The model is running on the processor only, so replies will be slow."
            share = round(100 * on_gpu / size)
            return (
                f" Only {share}% of the model is on the GPU, {context}, so replies will be "
                "slow. A smaller context or a smaller model would fit better."
            )
        return ""

    # --- internals -------------------------------------------------------------

    @staticmethod
    def _names(listing: object) -> set[str] | None:
        models = listing.get("models") if isinstance(listing, dict) else None
        if not isinstance(models, list):
            return None
        names = {entry.get("name") for entry in models if isinstance(entry, dict)}
        return {name for name in names if isinstance(name, str)}

    async def _call(
        self,
        method: str,
        path: str,
        *,
        seconds: float,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        try:
            async with httpx2.AsyncClient(
                base_url=self.base_url,
                transport=self._transport,
                timeout=httpx2.Timeout(seconds, connect=CONNECT_SECONDS),
                # A proxy setting meant for the internet must not reroute a local call.
                trust_env=False,
            ) as client:
                response = await client.request(method, path, json=payload)
        except (httpx2.ConnectError, httpx2.ConnectTimeout) as error:
            raise PortError(f"Nothing answered at {self.base_url}.", CHECK_ADDRESS) from error
        except httpx2.TimeoutException as error:
            raise PortError(
                f"The model server did not answer within {seconds:.0f} seconds.",
                "Try again, or choose a smaller model.",
            ) from error
        except httpx2.HTTPError as error:
            raise PortError(
                f"The connection to the model server failed ({type(error).__name__}).",
                CHECK_ADDRESS,
            ) from error

        if response.status_code >= 400:
            detail = _error_text(response)
            if response.status_code == 404 and "model" in detail and "not found" in detail:
                raise PortError(
                    f"The model {self.model} is not installed on the model server.",
                    f"Run `ollama pull {self.model}`, or choose a model that is installed.",
                )
            raise PortError(
                f"The model server answered with status {response.status_code}: {detail}."
            )
        try:
            return response.json()
        except ValueError as error:
            raise PortError("The model server's reply was not JSON.", CHECK_ADDRESS) from error
