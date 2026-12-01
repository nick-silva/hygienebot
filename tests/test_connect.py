"""Saving a connection from the terminal, and building it from what was saved."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import select

from hygienebot import cli
from hygienebot.config import Settings
from hygienebot.connectors import slack as slack_module
from hygienebot.connectors.factory import Misconfigured, env_name
from hygienebot.connectors.ollama import OllamaModel
from hygienebot.connectors.slack import SlackChat
from hygienebot.datahome.models import EventRow
from hygienebot.datahome.paths import DataHome
from hygienebot.runtime import open_runtime
from tests.slackstub import APP_ENV, APP_TOKEN, BOT_ENV, BOT_TOKEN, FakeSlack, ask_for_a_socket
from tests.test_ollama import MODEL, stub_model_server
from tests.webstub import serving, serving_full


class Terminal:
    """Answers the questions `connect` asks, and remembers what it was asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.visible: list[str] = []
        self.hidden: list[str] = []
        self.asked: list[str] = []
        self.asked_hidden: list[str] = []
        monkeypatch.setattr(cli, "has_terminal", lambda: True)
        monkeypatch.setattr(cli, "ask", self._ask)
        monkeypatch.setattr(cli, "ask_hidden", self._ask_hidden)

    def _ask(self, prompt: str) -> str:
        self.asked.append(prompt)
        return self.visible.pop(0)

    def _ask_hidden(self, prompt: str) -> str:
        self.asked_hidden.append(prompt)
        return self.hidden.pop(0)


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "data"
    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(path))
    return path


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> Terminal:
    return Terminal(monkeypatch)


@pytest.fixture
def slack_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSlack]:
    fake = FakeSlack()
    with serving_full(fake) as address:
        monkeypatch.setattr(slack_module, "SLACK_API", f"{address}/api/")
        monkeypatch.setattr(slack_module, "open_socket_once", ask_for_a_socket)
        yield fake


def everything_on_disk(folder: Path) -> bytes:
    return b"".join(path.read_bytes() for path in folder.rglob("*") if path.is_file())


def test_connect_saves_slack_tokens_encrypted_and_checks_them(
    data_dir: Path, terminal: Terminal, slack_api: FakeSlack, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal.hidden = [BOT_TOKEN, f"  {APP_TOKEN}\n"]

    assert cli.main(["connect", "slack"]) == 0

    captured = capsys.readouterr()
    shown = captured.out + captured.err
    assert "Connect Slack" in shown
    assert "Secrets are stored encrypted." in shown
    assert "[OK]      Slack: Connected to Acme Sandbox as hygienebot." in shown
    # Both tokens were asked for without echo, and neither is shown or stored in the clear.
    assert terminal.asked == []
    assert [("hidden" in prompt) for prompt in terminal.asked_hidden] == [True, True]
    assert BOT_TOKEN not in shown
    assert APP_TOKEN not in shown
    stored = everything_on_disk(data_dir)
    assert BOT_TOKEN.encode() not in stored
    assert APP_TOKEN.encode() not in stored

    # The next run needs no prompt and no environment variable.
    assert cli.main(["doctor"]) == 1
    assert "[OK]      Slack (required): Connected to Acme Sandbox" in capsys.readouterr().out

    runtime = open_runtime(Settings(data_dir=data_dir), env={})
    try:
        assert isinstance(runtime.connectors["slack"], SlackChat)
        with runtime.sessions() as session:
            saved = session.scalars(
                select(EventRow).where(EventRow.kind == "connection.saved")
            ).all()
        assert [(event.actor, event.subject) for event in saved] == [("connect", "slack")]
        assert saved[0].data == {"settings": [], "secrets": ["app_token", "bot_token"]}
    finally:
        runtime.close()


def test_connect_needs_a_terminal_so_a_secret_is_never_echoed(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["connect", "slack"]) == 2
    assert "needs a terminal" in capsys.readouterr().err
    assert not data_dir.exists()


def test_connect_saves_nothing_when_the_answers_cannot_work(
    data_dir: Path, terminal: Terminal, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal.hidden = [APP_TOKEN, BOT_TOKEN]  # Swapped.
    assert cli.main(["connect", "slack"]) == 1
    out = capsys.readouterr().out
    assert "Nothing was saved." in out
    assert "swapped" in out
    assert BOT_TOKEN not in out
    assert not data_dir.exists()

    terminal.hidden = [BOT_TOKEN, ""]  # The second one left empty.
    assert cli.main(["connect", "slack"]) == 1
    assert "missing its app-level token" in capsys.readouterr().out
    assert not data_dir.exists()


def test_connect_saves_a_local_model_and_checks_it(
    data_dir: Path, terminal: Terminal, capsys: pytest.CaptureFixture[str]
) -> None:
    with serving(stub_model_server) as address:
        terminal.visible = ["", MODEL, address]  # Provider left at its default.
        terminal.hidden = [""]  # No key for a local model.
        assert cli.main(["connect", "llm"]) == 0
        out = capsys.readouterr().out

    assert "Connect Language model" in out
    assert f"[OK]      Language model: {MODEL} on Ollama returned valid structured output." in out
    assert "Provider [ollama]: " in terminal.asked[0]
    assert "Enter to skip" in terminal.asked_hidden[0]

    runtime = open_runtime(Settings(data_dir=data_dir), env={})
    try:
        assert runtime.connections.settings("llm") == {"model": MODEL, "base_url": address}
        model = runtime.connectors["llm"]
        assert isinstance(model, OllamaModel)
        assert model.base_url == address
    finally:
        runtime.close()


def test_connect_refuses_settings_that_cannot_work(
    data_dir: Path, terminal: Terminal, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal.visible = ["", "", ""]  # No model named.
    terminal.hidden = [""]
    assert cli.main(["connect", "llm"]) == 1
    out = capsys.readouterr().out
    assert "Nothing was saved." in out
    assert "model: Field required" in out
    assert not data_dir.exists()


def test_the_environment_wins_over_what_was_saved(
    data_dir: Path, terminal: Terminal, capsys: pytest.CaptureFixture[str]
) -> None:
    with serving(stub_model_server) as address:
        terminal.visible = ["", MODEL, address]
        terminal.hidden = [""]
        assert cli.main(["connect", "llm"]) == 0
    capsys.readouterr()

    env = {env_name("llm", "model"): "another-model:1b"}
    runtime = open_runtime(Settings(data_dir=data_dir), env=env)
    try:
        model = runtime.connectors["llm"]
        assert isinstance(model, OllamaModel)
        assert model.model == "another-model:1b"
        assert model.base_url == address  # Still from what was saved.
    finally:
        runtime.close()


def test_connect_says_when_the_environment_will_override_it(
    data_dir: Path,
    terminal: Terminal,
    slack_api: FakeSlack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(BOT_ENV, BOT_TOKEN)
    terminal.hidden = [BOT_TOKEN, APP_TOKEN]
    assert cli.main(["connect", "slack"]) == 0
    assert "take\nprecedence over what was just saved" in capsys.readouterr().out


def test_connect_refuses_a_connection_that_is_not_built(
    data_dir: Path, terminal: Terminal, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["connect", "jira"]) == 1
    assert "cannot be connected yet" in capsys.readouterr().out
    assert terminal.asked == []
    assert not data_dir.exists()


def test_disconnect_removes_the_settings_and_the_secrets(
    data_dir: Path,
    terminal: Terminal,
    slack_api: FakeSlack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    terminal.hidden = [BOT_TOKEN, APP_TOKEN]
    assert cli.main(["connect", "slack"]) == 0
    capsys.readouterr()

    assert cli.main(["disconnect", "slack"]) == 0
    assert "Removed the saved Slack settings and 2 stored secret(s)." in capsys.readouterr().out
    assert cli.main(["doctor"]) == 1
    assert "[MISSING] Slack (required): Not connected yet." in capsys.readouterr().out

    # Removing it again is harmless, and a variable that still connects it is pointed out.
    monkeypatch.setenv(APP_ENV, APP_TOKEN)
    assert cli.main(["disconnect", "slack"]) == 0
    out = capsys.readouterr().out
    assert "0 stored secret(s)" in out
    assert "environment variables are still set" in out


def test_disconnect_with_nothing_stored(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["disconnect", "llm"]) == 0
    assert "nothing to remove" in capsys.readouterr().out
    assert not data_dir.exists()


def test_a_secret_saved_under_another_key_is_explained(
    data_dir: Path, terminal: Terminal, slack_api: FakeSlack, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal.hidden = [BOT_TOKEN, APP_TOKEN]
    assert cli.main(["connect", "slack"]) == 0
    capsys.readouterr()

    DataHome(data_dir).key_path.unlink()  # The next start makes a new key.

    runtime = open_runtime(Settings(data_dir=data_dir), env={})
    try:
        assert isinstance(runtime.connectors["slack"], Misconfigured)
    finally:
        runtime.close()
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "cannot be decrypted with the current key" in out
    assert "Run `hygienebot connect slack` to enter it again." in out
