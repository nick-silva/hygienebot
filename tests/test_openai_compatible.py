"""A model behind the OpenAI-style interface, against a scripted provider.

The replies follow the shape in the provider's API reference. The one live
check so far was against a local server that speaks the same interface.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel

from hygienebot.connectors.base import HealthStatus
from hygienebot.connectors.factory import GuardGate, Misconfigured, connectors_from_env, env_name
from hygienebot.connectors.openai_compatible import (
    OPENAI_BASE_URL,
    OpenAICompatibleModel,
    strict_schema,
)
from hygienebot.connectors.registry import default_registry
from hygienebot.gpuguard import GUARD_FILE_ENV
from hygienebot.ports import ModelOutputError, PortError
from hygienebot.redaction import REDACTOR

pytestmark = pytest.mark.anyio

MODEL = "demo-model"
ADDRESS = "https://models.example.com/v1"
GOOD = '{"answer": 4, "status": "ready"}'
# Assembled at run time: nothing shaped like a key is written out whole.
API_KEY = "sk" + "-" + "stand-in-" + "0" * 20


class Verdict(BaseModel):
    answer: int
    status: str


class Line(BaseModel):
    text: str
    count: int = 1


class Order(BaseModel):
    lines: list[Line]
    note: str | None = None


def completion(content: object, **changes: object) -> dict[str, object]:
    choice: dict[str, object] = {
        "index": 0,
        "message": {"role": "assistant", "content": content, "refusal": None},
        "finish_reason": "stop",
    }
    choice.update(changes)
    return {
        "id": "chatcmpl-000",
        "object": "chat.completion",
        "model": MODEL,
        "choices": [choice],
        "usage": {"prompt_tokens": 60, "completion_tokens": 12, "total_tokens": 72},
    }


class Provider:
    """A scripted provider behind the HTTP client's mock transport."""

    def __init__(self) -> None:
        self.answer: Callable[[Any], httpx2.Response] = lambda _payload: httpx2.Response(
            200, json=completion(GOOD)
        )
        self.requests: list[tuple[str, str | None, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        payload = json.loads(request.content) if request.content else None
        self.requests.append((request.url.path, request.headers.get("Authorization"), payload))
        return self.answer(payload)

    def model(self, **settings: Any) -> OpenAICompatibleModel:
        settings.setdefault("base_url", ADDRESS)
        return OpenAICompatibleModel(MODEL, transport=httpx2.MockTransport(self), **settings)


def refusing(status: int, message: str | None = None) -> Callable[[Any], httpx2.Response]:
    body = {"error": {"message": message, "type": "invalid_request_error"}} if message else {}
    return lambda _payload: httpx2.Response(status, json=body)


# --- the schema ---------------------------------------------------------------


def test_the_schema_is_tightened_at_every_level() -> None:
    tight = strict_schema(Order)

    assert tight["additionalProperties"] is False
    assert tight["required"] == ["lines", "note"]
    line = tight["$defs"]["Line"]
    assert line["additionalProperties"] is False
    assert line["required"] == ["text", "count"]  # A default does not make a field optional.
    # The model's own schema is left as it was.
    assert "additionalProperties" not in Order.model_json_schema()


# --- asking the model ---------------------------------------------------------


async def test_a_call_asks_for_strict_structured_output() -> None:
    provider = Provider()
    verdict = await provider.model(api_key=API_KEY).complete("What is two plus two?", Verdict)

    assert verdict == Verdict(answer=4, status="ready")
    path, authorization, payload = provider.requests[0]
    assert path == "/v1/chat/completions"
    assert authorization == f"Bearer {API_KEY}"
    assert payload["model"] == MODEL
    assert payload["temperature"] == 0
    assert payload["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "Verdict", "schema": strict_schema(Verdict), "strict": True},
    }
    assert payload["messages"][1] == {"role": "user", "content": "What is two plus two?"}


async def test_a_server_without_a_key_gets_no_authorization_header() -> None:
    provider = Provider()
    await provider.model(base_url="http://127.0.0.1:1234/v1/").complete("anything", Verdict)
    path, authorization, _payload = provider.requests[0]
    assert path == "/v1/chat/completions"
    assert authorization is None


@pytest.mark.parametrize(
    ("reply", "problem"),
    [
        (completion('{"answer": "four", "status": "ready"}'), "1 field"),
        (completion("The answer is 4."), "did not match"),
        (completion(""), "empty"),
        (completion(None), "empty"),
        (completion(GOOD, finish_reason="length"), "cut off"),
        # A reasoning model that ran out of room before its answer was cut off, not empty.
        (completion("", finish_reason="length"), "cut off"),
        (
            completion(None, message={"role": "assistant", "content": None, "refusal": "No."}),
            "declined",
        ),
        ({"choices": []}, "expected form"),
        (["not", "an", "object"], "expected form"),
    ],
)
async def test_an_answer_that_does_not_fit_is_refused(reply: object, problem: str) -> None:
    provider = Provider()
    provider.answer = lambda _payload: httpx2.Response(200, json=reply)
    with pytest.raises(ModelOutputError, match=problem):
        await provider.model().complete("anything", Verdict)


async def test_reasoning_left_in_front_of_the_answer_is_skipped() -> None:
    provider = Provider()
    provider.answer = lambda _payload: httpx2.Response(
        200, json=completion(f"<think>Two and two make four.</think>\n{GOOD}")
    )
    assert await provider.model().complete("anything", Verdict) == Verdict(answer=4, status="ready")


@pytest.mark.parametrize(
    ("status", "message", "summary", "fix"),
    [
        (401, f"Incorrect API key provided: {API_KEY[:6]}", "did not accept the API key.", "key"),
        (403, None, "did not accept the API key.", "key"),
        (404, "The model `demo-model` does not exist", "has no model named demo-model", "name"),
        (404, None, "has no chat completions interface", "/v1"),
        (429, "You exceeded your current quota", "limiting requests, or the account", "billing"),
        (400, "Invalid parameter: response_format", "refused the request for structured", "JSON"),
        (500, "The server had an error", "status 500. It said: The server had an error", ""),
        (503, None, "answered with status 503.", ""),
    ],
)
async def test_a_refused_request_is_put_in_plain_words(
    status: int, message: str | None, summary: str, fix: str
) -> None:
    provider = Provider()
    provider.answer = refusing(status, message)
    with pytest.raises(PortError) as caught:
        await provider.model(api_key=API_KEY).complete("anything", Verdict)
    assert summary in str(caught.value)
    assert fix in (caught.value.fix or "")
    # Whatever the provider quoted back, no part of the key is repeated.
    assert API_KEY[:6] not in str(caught.value)


async def test_a_provider_that_quotes_the_key_back_is_redacted() -> None:
    REDACTOR.register(API_KEY)
    provider = Provider()
    provider.answer = refusing(500, f"Request failed for key {API_KEY}")
    with pytest.raises(PortError) as caught:
        await provider.model(api_key=API_KEY).complete("anything", Verdict)
    assert API_KEY not in str(caught.value)
    assert "Request failed for key" in str(caught.value)


async def test_a_model_that_refuses_a_temperature_is_asked_again_without_one() -> None:
    provider = Provider()

    def picky(payload: Any) -> httpx2.Response:
        if "temperature" in payload:
            return refusing(400, "Unsupported value: 'temperature' does not support 0.")(payload)
        return httpx2.Response(200, json=completion(GOOD))

    provider.answer = picky
    model = provider.model()

    assert (await model.complete("first", Verdict)).answer == 4
    assert (await model.complete("second", Verdict)).answer == 4
    sent = ["temperature" in payload for _path, _key, payload in provider.requests]
    # Refused once, retried without it, and not sent again afterwards.
    assert sent == [True, False, False]


@pytest.mark.parametrize(
    ("error", "problem"),
    [
        (httpx2.ConnectError("refused"), "Nothing answered at"),
        (httpx2.ReadTimeout("slow"), "did not answer within"),
        (httpx2.ReadError("reset"), "connection to the provider failed"),
    ],
)
async def test_a_connection_that_fails_is_reported_plainly(error: Exception, problem: str) -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise error

    model = OpenAICompatibleModel(MODEL, base_url=ADDRESS, transport=httpx2.MockTransport(handler))
    with pytest.raises(PortError, match=problem):
        await model.complete("anything", Verdict)


async def test_the_health_check_is_one_structured_call() -> None:
    provider = Provider()
    health = await provider.model(api_key=API_KEY, provider="OpenAI").check()
    assert health.status is HealthStatus.OK
    assert health.summary == f"{MODEL} on OpenAI returned valid structured output."
    assert len(provider.requests) == 1

    provider.answer = refusing(401, "Incorrect API key provided")
    health = await provider.model(api_key=API_KEY).check()
    assert health.status is HealthStatus.FAILING
    assert "did not accept the API key" in health.summary
    assert health.fix is not None
    assert "API key" in health.fix


async def test_a_closed_gate_means_the_model_is_never_called() -> None:
    class ClosedGate:
        def check(self) -> None:
            raise PortError("The container image-studio is running.", "Stop it first.")

    provider = Provider()
    model = provider.model(gate=ClosedGate())
    with pytest.raises(PortError, match="image-studio"):
        await model.complete("anything", Verdict)
    health = await model.check()
    assert "was not called" in health.summary
    assert health.fix == "Stop it first."
    assert provider.requests == []


# --- settings ------------------------------------------------------------------


def llm_env(**settings: str) -> dict[str, str]:
    return {env_name("llm", name): value for name, value in settings.items()}


def test_a_hosted_model_is_built_from_a_provider_a_model_and_a_key() -> None:
    env = llm_env(provider="openai", model=MODEL, api_key=API_KEY)
    model = connectors_from_env(default_registry(), env)["llm"]
    assert isinstance(model, OpenAICompatibleModel)
    assert model.base_url == OPENAI_BASE_URL
    assert model.label == f"{MODEL} on OpenAI"
    assert model._gate is None

    env = llm_env(provider="openai_compatible", model=MODEL, base_url=ADDRESS)
    model = connectors_from_env(default_registry(), env)["llm"]
    assert isinstance(model, OpenAICompatibleModel)
    assert model.base_url == ADDRESS
    assert model.label == f"{MODEL} on an OpenAI-compatible endpoint"


async def test_what_is_missing_is_named() -> None:
    cases = [
        (llm_env(provider="openai", model=MODEL), "needs an API key", "HYGIENEBOT_LLM_API_KEY"),
        (llm_env(provider="openai_compatible", model=MODEL), "needs its address", "BASE_URL"),
        (llm_env(provider="google", model=MODEL), "Google needs an API key", "API_KEY"),
    ]
    for env, summary, fix in cases:
        connector = connectors_from_env(default_registry(), env)["llm"]
        assert isinstance(connector, Misconfigured)
        health = await connector.check()
        assert summary in health.summary
        assert health.fix is not None
        assert fix in health.fix


def test_a_compatible_server_on_this_machine_is_guarded_like_any_local_model(
    tmp_path: Path,
) -> None:
    guard_file = tmp_path / "gpu-guard.toml"
    guard_file.write_text('[[container]]\nname = "image-studio"\n', encoding="utf-8")
    env = llm_env(
        provider="openai_compatible", model=MODEL, base_url="http://127.0.0.1:11434/v1"
    ) | {GUARD_FILE_ENV: str(guard_file)}

    model = connectors_from_env(default_registry(), env)["llm"]
    assert isinstance(model, OpenAICompatibleModel)
    assert isinstance(model._gate, GuardGate)
    with pytest.raises(PortError, match="not running inside a guarded run"):
        model._gate.check()
