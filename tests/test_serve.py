"""`hygienebot serve`, `standup` and `team set`, with stand-ins behind them."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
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
        self.press: Callable[[str, str, str, str], None] = lambda *_press: None
        self.tell: Callable[[ChannelEvent], None] = lambda _event: None
        self.fill: Callable[[str, str, str, str], None] = lambda *_sent: None

    def listen(
        self,
        on_action: Callable[[str, str, str, str], None],
        on_event: Callable[[ChannelEvent], None],
        on_form: Callable[[str, str, str, str], None],
    ) -> Socket:
        self.press, self.tell, self.fill = on_action, on_event, on_form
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
        await asyncio.to_thread(chat.press, "proposal.accept", "1", "priya", "t1")
        await asyncio.to_thread(chat.press, "proposal.accept", "1", "sam", "t2")
        await asyncio.to_thread(chat.press, "something.else", "1", "priya", "t3")

    monkeypatch.setattr(cli, "follow", one_morning)
    assert cli.main(["serve"]) == 0

    out = capsys.readouterr().out
    assert "Listening to the standup channel and for answers in Slack." in out
    assert "ATL-12: In Progress -> Done. Asked priya by direct message." in out
    assert "Proposal 1, accept by priya: Done. ATL-12 is now Done in Jira." in out
    assert "Proposal 1, accept by sam: not carried out. Only the person who was asked" in out
    assert install.tracker.issues["ATL-12"].status == "Done"
    assert chat.socket.closed


def test_serve_takes_a_note_with_a_reject(
    install: Install, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install.save_team()
    chat, clock = install.chat, install.clock

    async def one_morning(reader: StandupReader, _chat: ChatPort, **_options: Any) -> None:
        await reader.tick(chat)
        chat.tell(
            ChannelEvent(
                "posted", chat.post_as("priya", CHANNEL, "ATL-12 is done.", at=clock.now())
            )
        )
        clock.advance(timedelta(seconds=DEFAULT_QUIET_SECONDS))
        await reader.tick(chat)
        await asyncio.to_thread(chat.press, "proposal.reject", "1", "priya", "t1")
        ((trigger, form),) = chat.forms
        assert trigger == "t1"
        await asyncio.to_thread(chat.fill, "some.other.form", form.value, "priya", "Hello")
        await asyncio.to_thread(chat.fill, form.id, form.value, "priya", "Still in review.")

    monkeypatch.setattr(cli, "follow", one_morning)
    assert cli.main(["serve"]) == 0

    out = capsys.readouterr().out
    assert "Proposal 1, reject by priya: asked for a note." in out
    assert "Your note: “Still in review.”" in out
    assert install.tracker.issues["ATL-12"].status == "In Progress"


def test_serve_mutes_and_unmutes_a_ticket(
    install: Install, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install.save_team()
    chat, clock = install.chat, install.clock

    async def one_morning(reader: StandupReader, _chat: ChatPort, **_options: Any) -> None:
        await reader.tick(chat)
        written = chat.post_as("priya", CHANNEL, "ATL-12 is done.", at=clock.now())
        chat.tell(ChannelEvent("posted", written))
        clock.advance(timedelta(seconds=DEFAULT_QUIET_SECONDS))
        await reader.tick(chat)
        await asyncio.to_thread(chat.press, "proposal.mute", "1", "priya", "t1")
        assert [button.label for button in chat.buttons[chat.outbox[0].ts]] == ["Unmute"]
        await asyncio.to_thread(chat.press, "proposal.unmute", "1", "priya", "t2")
        assert len(chat.buttons[chat.outbox[0].ts]) == 3

    monkeypatch.setattr(cli, "follow", one_morning)
    assert cli.main(["serve"]) == 0

    out = capsys.readouterr().out
    assert "Proposal 1, mute by priya: Muted. I won't ask you about ATL-12 until" in out
    assert "Proposal 1, unmute by priya: Unmuted. I can ask you about ATL-12 again." in out
    assert install.tracker.issues["ATL-12"].status == "In Progress"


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


def test_notes_from_a_file_are_read_and_summed_up(
    install: Install, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    install.save_team()
    notes = tmp_path / "standup.txt"
    notes.write_text("Tuesday\nPriya: ATL-12 is done.\nBob: ATL-99 is done.\n", encoding="utf-8")

    assert cli.main(["notes", str(notes)]) == 0

    out = capsys.readouterr().out
    assert "ATL-12: In Progress -> Done. Asked priya by direct message." in out
    assert "Read the notes." in out
    assert "1 change to ask about." in out
    assert "- Bob: ATL-99 is done." in out
    (sent,) = install.chat.outbox
    assert "The standup notes say you said" in sent.text

    assert cli.main(["notes", str(tmp_path / "missing.txt")]) == 2
    assert "The notes could not be read (FileNotFoundError)." in capsys.readouterr().out


def test_notes_can_be_pasted(
    install: Install, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install.save_team()
    monkeypatch.setattr("sys.stdin", io.StringIO("nothing with a name in it\n"))

    assert cli.main(["notes", "-"]) == 0

    out = capsys.readouterr().out
    assert "I could not tell who said any of this, so I read none of it:" in out
    assert install.chat.outbox == []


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


def test_serve_moves_a_ticket_to_the_status_a_person_picks(
    install: Install, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install.save_team()
    chat, clock = install.chat, install.clock
    install.tracker.workflow["In Progress"] = ("In Review", "Done")
    install.tracker.workflow["In Review"] = ("Done",)
    install.model.script(
        Extraction,
        lambda _prompt: {
            "claims": [
                {
                    "issue_key": "ATL-12",
                    "implied_status": "Done",
                    "quote": "ATL-12 is done",
                    "confidence": "medium",
                }
            ]
        },
    )

    async def one_morning(reader: StandupReader, _chat: ChatPort, **_options: Any) -> None:
        await reader.tick(chat)
        written = chat.post_as("priya", CHANNEL, "I think ATL-12 is done.", at=clock.now())
        chat.tell(ChannelEvent("posted", written))
        clock.advance(timedelta(seconds=DEFAULT_QUIET_SECONDS))
        await reader.tick(chat)
        labels = [button.label for button in chat.buttons[chat.outbox[0].ts]]
        assert labels == ["Done", "In Review", "None of these", "Mute"]
        await asyncio.to_thread(chat.press, "proposal.choose.1", "1|In Review", "priya", "t1")
        await asyncio.to_thread(chat.press, "proposal.choose.9", "1|", "priya", "t2")

    monkeypatch.setattr(cli, "follow", one_morning)
    assert cli.main(["serve"]) == 0

    out = capsys.readouterr().out
    assert "Proposal 1, choose by priya: Done. ATL-12 is now In Review in Jira." in out
    assert out.count("choose by") == 1
    assert install.tracker.issues["ATL-12"].status == "In Review"
