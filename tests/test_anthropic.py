"""The Anthropic adapter, against scripted replies. Never run against the real API."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel

from hygienebot.connectors.anthropic_model import AnthropicModel
from hygienebot.connectors.base import HealthStatus
from hygienebot.connectors.factory import connectors_from_env, env_name
from hygienebot.connectors.openai_compatible import OpenAICompatibleModel, strict_schema
from hygienebot.connectors.registry import default_registry
from hygienebot.ports import ModelOutputError, PortError

pytestmark = pytest.mark.anyio

MODEL = "claude-demo"
KEY = "stand-in-" + "0" * 20


class Verdict(BaseModel):
    answer: int
    status: str


def message(text: str, stop: str = "end_turn") -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


class Api:
    def __init__(self, reply: httpx2.Response | None = None) -> None:
        self.reply = reply or httpx2.Response(200, json=message('{"answer": 4, "status": "ok"}'))
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.reply

    def model(self) -> AnthropicModel:
        return AnthropicModel(MODEL, api_key=KEY, transport=httpx2.MockTransport(self))


async def test_a_call_asks_for_structured_output_and_sends_no_sampling_settings() -> None:
    api = Api()
    assert await api.model().complete("Two plus two?", Verdict) == Verdict(answer=4, status="ok")

    request = api.requests[0]
    body = json.loads(request.content)
    assert request.url.path == "/v1/messages"
    assert KEY in (request.headers.get("x-api-key"), request.headers.get("authorization", "")[7:])
    assert body["model"] == MODEL
    assert body["messages"] == [{"role": "user", "content": "Two plus two?"}]
    assert body["output_config"] == {
        "format": {"type": "json_schema", "schema": strict_schema(Verdict)}
    }
    assert "temperature" not in body
    assert "thinking" not in body


@pytest.mark.parametrize(
    ("reply", "problem"),
    [
        (message('{"answer": "four", "status": "ok"}'), "1 field"),
        (message("", "refusal"), "declined"),
        (message('{"answer": 4', "max_tokens"), "cut off"),
        (message("  "), "empty"),
    ],
)
async def test_an_answer_that_does_not_fit_is_refused(reply: dict[str, Any], problem: str) -> None:
    with pytest.raises(ModelOutputError, match=problem):
        await Api(httpx2.Response(200, json=reply)).model().complete("anything", Verdict)


@pytest.mark.parametrize(
    ("status", "kind", "summary"),
    [
        (401, "authentication_error", "did not accept the API key"),
        (403, "permission_error", "not allowed to use this model"),
        (404, "not_found_error", "has no model named"),
        (400, "invalid_request_error", "status 400"),
    ],
)
async def test_a_refused_request_is_put_in_plain_words(
    status: int, kind: str, summary: str
) -> None:
    body = {"type": "error", "error": {"type": kind, "message": "nope"}}
    with pytest.raises(PortError, match=summary) as caught:
        await Api(httpx2.Response(status, json=body)).model().complete("anything", Verdict)
    assert KEY not in str(caught.value)


async def test_the_health_check_and_the_builder() -> None:
    assert (await Api().model().check()).status is HealthStatus.OK

    wrong = Api(httpx2.Response(200, json=message('{"answer": 5, "status": "ready"}')))
    assert (await wrong.model().check()).status is HealthStatus.FAILING

    def env(provider: str) -> dict[str, str]:
        names = {"provider": provider, "model": MODEL, "api_key": KEY}
        return {env_name("llm", name): value for name, value in names.items()}

    assert isinstance(
        connectors_from_env(default_registry(), env("anthropic"))["llm"], AnthropicModel
    )
    google = connectors_from_env(default_registry(), env("google"))["llm"]
    assert isinstance(google, OpenAICompatibleModel)
    assert google.label == f"{MODEL} on Google"
    assert google.base_url.startswith("https://generativelanguage.googleapis.com/")
