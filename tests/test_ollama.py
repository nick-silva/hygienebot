"""The local-model connector, against a scripted model server."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel

from hygienebot import cli
from hygienebot.config import Settings
from hygienebot.connectors.base import HealthStatus
from hygienebot.connectors.factory import (
    GuardGate,
    Misconfigured,
    connectors_from_env,
    env_name,
    on_this_machine,
    settings_from_env,
)
from hygienebot.connectors.ollama import (
    DEFAULT_BASE_URL,
    TEMPLATE_TOKENS,
    OllamaModel,
    canonical,
    estimate_tokens,
    without_thinking,
)
from hygienebot.connectors.probes import PROBE_PROMPT, ModelProbe, probe_model
from hygienebot.connectors.registry import default_registry
from hygienebot.connectors.specs import LLM_SPEC
from hygienebot.gpuguard import GUARD_FILE_ENV, GUARDED_RUN_ENV
from hygienebot.ports import ModelOutputError, PortError, PromptTooLongError
from hygienebot.runtime import open_runtime
from tests.webstub import closed_address, serving

pytestmark = pytest.mark.anyio

MODEL = "demo-model:4b"
GOOD = '{\n  "answer": 4,\n  "status": "ready"\n}'
GB = 1_000_000_000


class Verdict(BaseModel):
    answer: int
    status: str


def reply_for(content: str, **changes: object) -> dict[str, object]:
    """A chat reply with the fields a real server sends, thinking text included."""
    reply: dict[str, object] = {
        "model": MODEL,
        "created_at": "2026-01-05T09:00:00Z",
        "message": {
            "role": "assistant",
            "content": content,
            "thinking": "\nThe person wants a sum. Two and two make four...",
        },
        "done": True,
        "done_reason": "stop",
        "total_duration": 8_800_000_000,
        "load_duration": 0,
        "prompt_eval_count": 60,
        "prompt_eval_cached_count": 0,
        "prompt_eval_duration": 120_000_000,
        "eval_count": 664,
        "eval_duration": 8_500_000_000,
    }
    reply.update(changes)
    return reply


class Server:
    """A scripted model server behind the HTTP client's mock transport."""

    def __init__(self) -> None:
        self.installed = [MODEL]
        self.on_gpu = 9 * GB
        self.chat: Callable[[Any], httpx2.Response] = lambda _payload: httpx2.Response(
            200, json=reply_for(GOOD)
        )
        self.requests: list[tuple[str, str, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        payload = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, payload))
        if (request.method, request.url.path) == ("GET", "/api/tags"):
            listing = [{"name": name, "model": name} for name in self.installed]
            return httpx2.Response(200, json={"models": listing})
        if (request.method, request.url.path) == ("GET", "/api/ps"):
            entry = {"name": canonical(MODEL), "size": 9 * GB, "size_vram": self.on_gpu}
            return httpx2.Response(200, json={"models": [entry]})
        if (request.method, request.url.path) == ("POST", "/api/chat"):
            return self.chat(payload)
        return httpx2.Response(404, text="404 page not found")

    def model(self, name: str = MODEL, **settings: Any) -> OllamaModel:
        return OllamaModel(name, transport=httpx2.MockTransport(self), **settings)

    def paths(self) -> list[str]:
        return [path for _method, path, _payload in self.requests]


class ClosedGate:
    def check(self) -> None:
        raise PortError("The container image-studio is running.", "Stop it first.")


def failing_with(error: Exception) -> httpx2.MockTransport:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise error

    return httpx2.MockTransport(handler)


# --- asking the model ---------------------------------------------------------


async def test_a_call_sends_the_schema_and_returns_a_validated_answer() -> None:
    server = Server()
    model = server.model()

    verdict = await model.complete("What is two plus two?", Verdict)

    assert verdict == Verdict(answer=4, status="ready")
    method, path, payload = server.requests[0]
    assert (method, path) == ("POST", "/api/chat")
    assert payload["model"] == MODEL
    assert payload["format"] == Verdict.model_json_schema()
    assert payload["stream"] is False
    # The context is never left to the server, whose default may be smaller than the prompt.
    assert payload["options"] == {"temperature": 0, "num_ctx": 8192, "num_predict": 4096}
    system, user = payload["messages"]
    assert system["role"] == "system"
    assert '"answer"' in system["content"]
    assert user == {"role": "user", "content": "What is two plus two?"}


async def test_a_call_records_what_the_server_reported() -> None:
    server = Server()
    model = server.model()
    assert model.last_call is None
    await model.complete("anything", Verdict)
    assert model.last_call is not None
    assert model.last_call.seconds == pytest.approx(8.8)
    assert model.last_call.loading_seconds == 0
    assert (model.last_call.prompt_tokens, model.last_call.reply_tokens) == (60, 664)


@pytest.mark.parametrize(
    ("reply", "problem"),
    [
        (reply_for('{"answer": "four", "status": "ready"}'), "1 field"),
        (reply_for('{"answer": 4}'), "1 field"),
        (reply_for("I think the answer is 4."), "did not match"),
        (reply_for("   "), "empty"),
        (reply_for(GOOD, done_reason="length"), "cut off"),
        ({"model": MODEL, "done": True}, "empty"),
        (["not", "an", "object"], "expected form"),
    ],
)
async def test_an_answer_that_does_not_fit_is_refused(reply: object, problem: str) -> None:
    server = Server()
    server.chat = lambda _payload: httpx2.Response(200, json=reply)
    with pytest.raises(ModelOutputError, match=problem):
        await server.model().complete("anything", Verdict)


@pytest.mark.parametrize(("context", "reply"), [(4096, 2048), (8192, 4096), (32768, 4096)])
async def test_the_reply_gets_half_the_context_up_to_a_limit(context: int, reply: int) -> None:
    server = Server()
    model = server.model(context_tokens=context)
    await model.complete("anything", Verdict)
    options = server.requests[0][2]["options"]
    assert (options["num_ctx"], options["num_predict"]) == (context, reply)


def test_the_size_of_a_prompt_is_guessed_from_its_bytes_and_errs_high() -> None:
    assert estimate_tokens() == TEMPLATE_TOKENS
    assert estimate_tokens("abc") == TEMPLATE_TOKENS + 1
    assert estimate_tokens("abcd", "ef") == TEMPLATE_TOKENS + 2
    assert estimate_tokens("名前") == TEMPLATE_TOKENS + 2  # Three bytes each.
    # English runs nearer four bytes to a token, so the guess is above the real count.
    sentence = "Finished the retry logic, ATL-12 is done and merged."
    assert estimate_tokens(sentence) - TEMPLATE_TOKENS > len(sentence) / 4


async def test_a_prompt_that_might_not_fit_is_not_sent() -> None:
    server = Server()
    model = server.model()

    with pytest.raises(PromptTooLongError) as caught:
        await model.complete("x" * 13_000, Verdict)

    assert server.requests == []  # Nothing reached the server, so nothing was cut short there.
    assert "The prompt comes to about 4," in str(caught.value)
    assert "context of 8,192 tokens has room for 4,096 once 4,096 are kept for the reply" in str(
        caught.value
    )
    assert caught.value.fix is not None
    assert "HYGIENEBOT_LLM_CONTEXT_TOKENS" in caught.value.fix

    # The same number of characters fits when each is one byte, and does not when each is three.
    await model.complete("x" * 4_100, Verdict)
    with pytest.raises(PromptTooLongError):
        await model.complete("名" * 4_100, Verdict)
    # A larger context makes room.
    await server.model(context_tokens=16384).complete("x" * 13_000, Verdict)


async def test_a_reply_cut_off_while_the_model_reasons_says_so() -> None:
    server = Server()
    reasoning = {"role": "assistant", "content": "", "thinking": "Let me think. " * 900}
    server.chat = lambda _payload: httpx2.Response(
        200, json=reply_for("", done_reason="length", eval_count=4096, message=reasoning)
    )
    # Not "empty": the model ran out of room before it reached the answer.
    with pytest.raises(ModelOutputError, match="cut off at 4,096 tokens, reasoning included"):
        await server.model().complete("anything", Verdict)


async def test_a_reply_that_filled_the_context_is_not_used() -> None:
    server = Server()
    server.chat = lambda _payload: httpx2.Response(
        200, json=reply_for(GOOD, prompt_eval_count=6_000, eval_count=2_192)
    )
    with pytest.raises(PromptTooLongError, match="filled the model's context of 8,192") as caught:
        await server.model().complete("anything", Verdict)
    assert caught.value.fix is not None
    assert "larger context" in caught.value.fix


@pytest.mark.parametrize(
    "content",
    [
        f"<think>\nThe update says the sum is wanted. {{not json}}\n</think>\n\n{GOOD}",
        f"The template opened the thinking, so only its end shows.</think>{GOOD}",
        GOOD,
    ],
)
async def test_thinking_left_in_front_of_the_answer_is_skipped(content: str) -> None:
    server = Server()
    server.chat = lambda _payload: httpx2.Response(200, json=reply_for(content))
    assert await server.model().complete("anything", Verdict) == Verdict(answer=4, status="ready")
    assert without_thinking(content).strip().startswith("{")


async def test_thinking_passed_apart_from_the_answer_is_never_read() -> None:
    server = Server()
    thinking = '{"answer": 5, "status": "guessing"}'
    server.chat = lambda _payload: httpx2.Response(
        200,
        json=reply_for(GOOD, message={"role": "assistant", "content": GOOD, "thinking": thinking}),
    )
    assert (await server.model().complete("anything", Verdict)).answer == 4

    server.chat = lambda _payload: httpx2.Response(
        200, json=reply_for("", message={"role": "assistant", "content": "", "thinking": thinking})
    )
    with pytest.raises(ModelOutputError, match="empty"):
        await server.model().complete("anything", Verdict)


async def test_a_model_that_is_not_installed_says_how_to_get_it() -> None:
    server = Server()
    server.chat = lambda _payload: httpx2.Response(
        404, json={"error": f"model '{MODEL}' not found"}
    )
    with pytest.raises(PortError, match="is not installed") as caught:
        await server.model().complete("anything", Verdict)
    assert caught.value.fix is not None
    assert f"ollama pull {MODEL}" in caught.value.fix


async def test_a_server_error_is_reported_with_its_reason() -> None:
    server = Server()
    server.chat = lambda _payload: httpx2.Response(
        500, json={"error": "model requires more system memory than is available"}
    )
    with pytest.raises(PortError, match="status 500: model requires more system memory"):
        await server.model().complete("anything", Verdict)

    server.chat = lambda _payload: httpx2.Response(502, text="<html>bad gateway</html>")
    with pytest.raises(PortError, match="status 502: no detail given"):
        await server.model().complete("anything", Verdict)


async def test_a_reply_that_is_not_json_is_reported() -> None:
    server = Server()
    server.chat = lambda _payload: httpx2.Response(200, text="<html>hello</html>")
    with pytest.raises(PortError, match="was not JSON"):
        await server.model().complete("anything", Verdict)


@pytest.mark.parametrize(
    ("error", "problem"),
    [
        (httpx2.ConnectError("refused"), "Nothing answered at"),
        (httpx2.ConnectTimeout("slow"), "Nothing answered at"),
        (httpx2.ReadTimeout("slow"), "did not answer within 600 seconds"),
        (httpx2.ReadError("reset"), "connection to the model server failed"),
    ],
)
async def test_a_connection_that_fails_is_reported_plainly(error: Exception, problem: str) -> None:
    model = OllamaModel(MODEL, transport=failing_with(error))
    with pytest.raises(PortError, match=problem) as caught:
        await model.complete("anything", Verdict)
    assert caught.value.fix


async def test_a_closed_gate_means_the_model_is_never_called() -> None:
    server = Server()
    model = server.model(gate=ClosedGate())

    with pytest.raises(PortError, match="image-studio is running"):
        await model.complete("anything", Verdict)
    health = await model.check()

    assert health.status is HealthStatus.FAILING
    assert "was not called" in health.summary
    assert health.fix == "Stop it first."
    assert server.requests == []


# --- the health check ---------------------------------------------------------


async def test_a_healthy_model_says_how_fast_it_is_and_where_it_runs() -> None:
    server = Server()
    health = await server.model().check()

    assert health.status is HealthStatus.OK
    assert health.summary == (
        f"{MODEL} on Ollama returned valid structured output. "
        "It took 9 seconds. The model is entirely on the GPU, with a context of 8,192 tokens."
    )
    assert server.paths() == ["/api/tags", "/api/chat", "/api/ps"]
    assert server.requests[1][2]["messages"][1]["content"] == PROBE_PROMPT


async def test_the_check_mentions_loading_time_and_a_model_that_spills_off_the_gpu() -> None:
    server = Server()
    server.chat = lambda _payload: httpx2.Response(
        200, json=reply_for(GOOD, total_duration=84_500_000_000, load_duration=35_800_000_000)
    )
    server.on_gpu = int(5.58 * GB)
    health = await server.model().check()
    assert health.status is HealthStatus.OK
    assert "It took 84 seconds, 36 of them loading the model." in health.summary
    assert (
        "Only 62% of the model is on the GPU, with a context of 8,192 tokens, so replies will "
        "be slow. A smaller context or a smaller model would fit better."
    ) in health.summary

    server.on_gpu = 0
    health = await server.model().check()
    assert "running on the processor only" in health.summary


async def test_the_check_names_a_model_that_is_not_installed() -> None:
    server = Server()
    server.installed = ["other-model:latest", "another:7b"]
    health = await server.model().check()

    assert health.status is HealthStatus.FAILING
    assert "is not installed" in health.summary
    assert "Installed: another:7b, other-model:latest." in health.summary
    assert health.fix is not None
    assert f"ollama pull {MODEL}" in health.fix
    assert "/api/chat" not in server.paths()


async def test_a_name_without_a_tag_means_the_latest() -> None:
    server = Server()
    server.installed = ["demo-model:latest"]
    assert (await server.model("demo-model").check()).status is not HealthStatus.FAILING
    assert canonical("demo-model") == "demo-model:latest"
    assert canonical("demo-model:4b") == "demo-model:4b"
    assert canonical("registry.example.com:5000/team/demo-model") == (
        "registry.example.com:5000/team/demo-model:latest"
    )


async def test_the_check_explains_a_server_that_is_missing_or_is_not_ollama() -> None:
    health = await OllamaModel(MODEL, transport=failing_with(httpx2.ConnectError("no"))).check()
    assert health.status is HealthStatus.FAILING
    assert f"Nothing answered at {DEFAULT_BASE_URL}." in health.summary
    assert health.fix is not None
    assert "Start Ollama" in health.fix

    def other_service(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"hello": "world"})

    health = await OllamaModel(MODEL, transport=httpx2.MockTransport(other_service)).check()
    assert health.status is HealthStatus.FAILING
    assert "did not answer the way Ollama does" in health.summary


async def test_the_check_fails_when_the_answer_is_not_structured() -> None:
    server = Server()
    server.chat = lambda _payload: httpx2.Response(200, json=reply_for("The answer is 4."))
    health = await server.model().check()
    assert health.status is HealthStatus.FAILING
    assert "not in the requested structure" in health.summary


async def test_a_refused_call_fails_the_probe_with_its_own_fix() -> None:
    class Refusing:
        async def complete(self, prompt: str, schema: type[BaseModel]) -> BaseModel:
            raise PortError("The model server is busy.", "Wait a minute.")

    health = await probe_model(Refusing(), "The model")  # type: ignore[arg-type]
    assert health.status is HealthStatus.FAILING
    assert health.summary == "The model could not be asked. The model server is busy."
    assert health.fix == "Wait a minute."
    assert ModelProbe(answer=4, status="ready").answer == 4


# --- settings from the environment ----------------------------------------------


def llm_env(**settings: str) -> dict[str, str]:
    return {env_name("llm", name): value for name, value in settings.items()}


def test_settings_are_read_from_named_variables() -> None:
    env = llm_env(provider="ollama", model=MODEL) | {"HYGIENEBOT_LLM_COLOR": "blue", "PATH": "x"}
    assert env_name("llm", "base_url") == "HYGIENEBOT_LLM_BASE_URL"
    assert settings_from_env(LLM_SPEC, env) == {"provider": "ollama", "model": MODEL}
    assert settings_from_env(LLM_SPEC, {}) == {}


def test_nothing_is_built_without_settings() -> None:
    assert connectors_from_env(default_registry(), {}) == {}


def test_a_local_model_is_built_from_two_settings() -> None:
    built = connectors_from_env(default_registry(), llm_env(model=MODEL))
    assert list(built) == ["llm"]
    model = built["llm"]
    assert isinstance(model, OllamaModel)
    assert model.model == MODEL
    assert model.base_url == DEFAULT_BASE_URL
    assert (model.context_tokens, model.reply_tokens) == (8192, 4096)
    assert model._gate is None  # No guard file on this machine, so nothing to check.


async def test_the_context_size_is_a_setting_with_a_floor() -> None:
    assert env_name("llm", "context_tokens") == "HYGIENEBOT_LLM_CONTEXT_TOKENS"
    built = connectors_from_env(default_registry(), llm_env(model=MODEL, context_tokens="16384"))
    model = built["llm"]
    assert isinstance(model, OllamaModel)
    assert (model.context_tokens, model.reply_tokens) == (16384, 4096)

    (connector,) = connectors_from_env(
        default_registry(), llm_env(model=MODEL, context_tokens="2048")
    ).values()
    assert isinstance(connector, Misconfigured)
    health = await connector.check()
    assert "context_tokens: Input should be greater than or equal to 4096" in health.summary
    assert health.fix is not None
    assert "HYGIENEBOT_LLM_CONTEXT_TOKENS" in health.fix


async def test_settings_that_cannot_work_say_why() -> None:
    cases = [
        (llm_env(provider="ollama"), "model: Field required", "HYGIENEBOT_LLM_PROVIDER"),
        (llm_env(provider="carrier-pigeon", model=MODEL), "provider:", "HYGIENEBOT_LLM_MODEL"),
        (llm_env(model=MODEL, base_url="ftp://127.0.0.1"), "http or https", "BASE_URL"),
        (llm_env(provider="anthropic", model="some-model"), "needs an API key", "API_KEY"),
        ({env_name("jira", "email"): "bot@example.com"}, "site_url: Field required", "SITE_URL"),
    ]
    for env, summary, fix in cases:
        (connector,) = connectors_from_env(default_registry(), env).values()
        assert isinstance(connector, Misconfigured)
        health = await connector.check()
        assert health.status is HealthStatus.FAILING
        assert summary in health.summary
        assert health.fix is not None
        assert fix in health.fix


def test_an_address_may_not_carry_a_login() -> None:
    address = "http://{}@127.0.0.1:11434".format("someone:something")
    (connector,) = connectors_from_env(
        default_registry(), llm_env(model=MODEL, base_url=address)
    ).values()
    assert isinstance(connector, Misconfigured)
    assert "user name" in connector.summary


@pytest.mark.parametrize(
    ("address", "local"),
    [
        ("http://127.0.0.1:11434", True),
        ("http://localhost:11434", True),
        ("http://[::1]:11434", True),
        ("http://127.0.0.53:11434", True),
        ("http://models.example.com:11434", False),
        ("https://localhost.example.com", False),
    ],
)
def test_which_addresses_are_this_machine(address: str, local: bool) -> None:
    assert on_this_machine(address) is local


# --- the GPU guard in front of a local model --------------------------------------


def guard_env(
    tmp_path: Path, text: str = '[[container]]\nname = "image-studio"\n'
) -> dict[str, str]:
    path = tmp_path / "gpu-guard.toml"
    path.write_text(text, encoding="utf-8")
    return {GUARD_FILE_ENV: str(path)}


def test_a_guarded_machine_calls_a_local_model_only_inside_a_guarded_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hygienebot.gpuguard.containers._find_docker", lambda: None)
    env = llm_env(model=MODEL) | guard_env(tmp_path)

    model = connectors_from_env(default_registry(), env)["llm"]
    assert isinstance(model, OllamaModel)
    gate = model._gate
    assert isinstance(gate, GuardGate)
    with pytest.raises(PortError, match="not running inside a guarded run") as caught:
        gate.check()
    assert caught.value.fix is not None
    assert "hygienebot gpu run" in caught.value.fix

    inside = connectors_from_env(default_registry(), env | {GUARDED_RUN_ENV: "1"})["llm"]
    assert isinstance(inside, OllamaModel)
    assert inside._gate is not None
    inside._gate.check()  # Docker is absent here, so no listed container can be running.


def test_a_model_server_on_another_machine_is_not_guarded(tmp_path: Path) -> None:
    env = llm_env(model=MODEL, base_url="http://models.example.com:11434") | guard_env(tmp_path)
    model = connectors_from_env(default_registry(), env)["llm"]
    assert isinstance(model, OllamaModel)
    assert model._gate is None


async def test_a_broken_guard_file_blocks_the_local_model(tmp_path: Path) -> None:
    env = llm_env(model=MODEL) | guard_env(tmp_path, "[[container]]\nname = 5\n")
    connector = connectors_from_env(default_registry(), env)["llm"]
    assert isinstance(connector, Misconfigured)
    health = await connector.check()
    assert "GPU guard file" in health.summary
    assert health.fix is not None
    assert "docs/gpu-guard.md" in health.fix


# --- from the environment to the report -------------------------------------------


def stub_model_server(method: str, path: str, body: bytes) -> tuple[int, bytes]:
    if (method, path) == ("GET", "/api/tags"):
        return 200, json.dumps({"models": [{"name": MODEL}]}).encode()
    if (method, path) == ("GET", "/api/ps"):
        entry = {"name": MODEL, "size": 9 * GB, "size_vram": 9 * GB}
        return 200, json.dumps({"models": [entry]}).encode()
    if (method, path) == ("POST", "/api/chat"):
        assert json.loads(body)["model"] == MODEL
        return 200, json.dumps(reply_for(GOOD)).encode()
    return 404, b"{}"


def test_the_runtime_builds_connections_from_the_environment(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    runtime = open_runtime(settings, env=llm_env(model=MODEL))
    try:
        assert isinstance(runtime.connectors["llm"], OllamaModel)
    finally:
        runtime.close()

    bare = open_runtime(Settings(data_dir=tmp_path / "bare"), env={})
    try:
        assert bare.connectors == {}
    finally:
        bare.close()


def test_doctor_checks_a_real_connection_to_a_model_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The real client, over a real local connection, to a scripted server."""
    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv(env_name("llm", "model"), MODEL)
    with serving(stub_model_server) as address:
        monkeypatch.setenv(env_name("llm", "base_url"), address)
        code = cli.main(["doctor"])

    captured = capsys.readouterr()
    out = captured.out
    # The report names no address: the HTTP client's request log is switched off.
    assert "HTTP Request" not in captured.err
    assert "127.0.0.1" not in out + captured.err
    assert f"[OK]      Language model (required): {MODEL} on Ollama returned valid" in out
    assert "The model is entirely on the GPU, with a context of 8,192 tokens." in out
    assert "[MISSING] Slack (required)" in out
    assert code == 1  # Slack and Jira are still missing.


def test_doctor_says_how_to_fix_a_model_server_that_is_not_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv(env_name("llm", "model"), MODEL)
    monkeypatch.setenv(env_name("llm", "base_url"), closed_address())

    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "[FAILING] Language model (required): Nothing answered at" in out
    assert "Fix: Start Ollama, or correct the address of the model server." in out
