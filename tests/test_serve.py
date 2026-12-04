"""`hygienebot serve`, `standup` and `team set`, with stand-ins behind them."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest

from hygienebot import cli
from hygienebot.clock import FixedClock
from hygienebot.config import Settings
from hygienebot.detection.drift import Extraction
from hygienebot.fakes import FakeChat, FakeModel, FakeTracker
from hygienebot.ports import ChannelEvent, ChatMember, ChatPort, TrackerIssue, TrackerProject
from hygienebot.runtime import Runtime, open_runtime
from hygienebot.services.proposals import ProposalState
from hygienebot.services.standup import StandupReader
from hygienebot.services.team import DEFAULT_QUIET_SECONDS, Person, Team

CHANNEL = "C-STANDUP"


class Socket:
    closed = False

    def close(self) -> None:
        self.closed = True


class ListeningChat(FakeChat):
    """A chat workspace the bot can stay connected to."""

    def __init__(self) -> None:
        super().__init__("Example", [ChatMember("priya", "Priya")])
        self.socket = Socket()
        self.press: Callable[[str, str, str], None] = lambda *_press: None
        self.tell: Callable[[ChannelEvent], None] = lambda _event: None

    def listen(
        self,
        on_action: Callable[[str, str, str], None],
        on_event: Callable[[ChannelEvent], None],
    ) -> Socket:
        self.press, self.tell = on_action, on_event
        return self.socket


class Install:
    """A real install in every way but one: its three connections are stand-ins."""

    def __init__(self, settings: Settings, clock: FixedClock) -> None:
        self.clock = clock
        self.chat = ListeningChat()
        self.tracker = FakeTracker(
            projects=[TrackerProject("ATL", "Atlas")],
            issues=[TrackerIssue("ATL-12", "Story", "Retry imports", "In Progress", "acct-priya")],
            workflow={"In Progress": ["Done"], "Done": []},
        )
        self.model = FakeModel()
        self.model.script(
            Extraction,
            lambda _prompt: {
                "claims": [
                    {
                        "issue_key": "ATL-12",
                        "implied_status": "Done",
                        "quote": "ATL-12 is done",
                        "confidence": "high",
                    }
                ]
            },
        )
        self.settings = settings
        self.runtimes: list[Runtime] = []

    def open(self, _settings: Settings) -> Runtime:
        runtime = open_runtime(
            self.settings,
            clock=self.clock,
            connectors={"slack": self.chat, "jira": self.tracker, "llm": self.model},
        )
        self.runtimes.append(runtime)
        return runtime

    def save_team(self, quiet_seconds: int = DEFAULT_QUIET_SECONDS) -> None:
        runtime = self.open(self.settings)
        try:
            runtime.team.save(
                Team(
                    project="ATL",
                    channel=CHANNEL,
                    people=(Person(name="Priya", chat_id="priya", tracker_id="acct-priya"),),
                    quiet_seconds=quiet_seconds,
                ),
                actor="test",
            )
        finally:
            runtime.close()


@pytest.fixture
def install(
    settings: Settings, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Install]:
    made = Install(settings, clock)
    monkeypatch.setattr(cli, "open_runtime", made.open)
    yield made
    for runtime in made.runtimes:
        runtime.close()


def test_serve_reads_the_channel_and_acts_on_the_answer(
    install: Install, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install.save_team()
    chat, clock = install.chat, install.clock

    async def one_morning(reader: StandupReader, _chat: ChatPort, **_options: Any) -> None:
        await reader.tick(chat)
        written = chat.post_as("priya", CHANNEL, "ATL-12 is done.", at=clock.now())
        chat.tell(ChannelEvent("posted", written))
        await reader.tick(chat)
        assert chat.outbox == []  # She may still be writing.
        clock.advance(timedelta(seconds=DEFAULT_QUIET_SECONDS))
        await reader.tick(chat)
        # The press arrives on the connection's own thread, as it does from Slack.
        await asyncio.to_thread(chat.press, "proposal.accept", "1", "priya")
        await asyncio.to_thread(chat.press, "proposal.accept", "1", "sam")
        await asyncio.to_thread(chat.press, "something.else", "1", "priya")

    monkeypatch.setattr(cli, "follow", one_morning)
    assert cli.main(["serve"]) == 0

    out = capsys.readouterr().out
    assert "Listening to the standup channel and for answers in Slack." in out
    assert "ATL-12: In Progress -> Done. Asked priya by direct message." in out
    assert "Proposal 1, accept by priya: Done. ATL-12 is now Done in Jira." in out
    assert "Proposal 1, accept by sam: not carried out. Only the person who was asked" in out
    assert install.tracker.issues["ATL-12"].status == "Done"
    assert chat.socket.closed


def test_serve_can_be_given_a_quiet_period_for_one_run(
    install: Install, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install.save_team(quiet_seconds=3600)
    chat = install.chat

    async def at_once(reader: StandupReader, _chat: ChatPort, **_options: Any) -> None:
        await reader.tick(chat)
        chat.tell(
            ChannelEvent(
                "posted", chat.post_as("priya", CHANNEL, "ATL-12 is done.", at=install.clock.now())
            )
        )
        await reader.tick(chat)

    monkeypatch.setattr(cli, "follow", at_once)
    assert cli.main(["serve", "--quiet-seconds", "0"]) == 0
    assert len(chat.outbox) == 1

    for wrong in ("soon", "-1", "100000"):
        with pytest.raises(SystemExit):
            cli.main(["serve", "--quiet-seconds", wrong])
        assert "give a number of seconds from 0 to 86400" in capsys.readouterr().err


def test_serve_stops_cleanly_when_interrupted(
    install: Install, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install.save_team()

    def interrupted(_reader: StandupReader, _chat: ChatPort, **_options: Any) -> None:
        raise KeyboardInterrupt  # Ctrl+C, as the listener sees it.

    monkeypatch.setattr(cli, "follow", interrupted)
    assert cli.main(["serve"]) == 0
    assert capsys.readouterr().out.rstrip().endswith("Stopped.")
    assert install.chat.socket.closed


def test_serve_and_standup_need_a_team_first(
    install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["serve"]) == 1
    assert "No team is set up yet. Run `hygienebot team set` first." in capsys.readouterr().out
    assert cli.main(["standup", "--as", "priya", "--text", "ATL-12 is done."]) == 1
    assert "No team is set up yet." in capsys.readouterr().out


def test_standup_reads_one_update_by_hand(
    install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    install.save_team()
    assert cli.main(["standup", "--as", "priya", "--text", "ATL-12 is done."]) == 0
    assert "ATL-12: In Progress -> Done. Asked priya by direct message." in capsys.readouterr().out
    assert [sent.to_user_id for sent in install.chat.outbox] == ["priya"]

    runtime = install.open(install.settings)
    assert len(runtime.proposals.in_state(ProposalState.SENT)) == 1


def test_standup_says_what_stopped_it(install: Install, capsys: pytest.CaptureFixture[str]) -> None:
    install.save_team()
    install.tracker.token_expired = True
    assert cli.main(["standup", "--as", "priya", "--text", "ATL-12 is done."]) == 1
    assert "Stopped. Jira rejected the API token." in capsys.readouterr().out


def test_follow_does_one_round_after_another() -> None:
    class Enough(Exception):
        pass

    class Counting:
        rounds = 0

        async def tick(self, _chat: object) -> None:
            self.rounds += 1
            if self.rounds == 3:
                raise Enough

    reader = Counting()
    with pytest.raises(Enough):
        asyncio.run(cli.follow(reader, FakeChat("Example"), pause=0))  # type: ignore[arg-type]
    assert reader.rounds == 3
