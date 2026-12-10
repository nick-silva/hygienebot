"""Shadow mode: the bot reads and records what it would ask, and messages nobody."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta

import pytest

from hygienebot import cli
from hygienebot.clock import FixedClock
from hygienebot.config import Settings
from hygienebot.ports import ChannelEvent, PortError
from hygienebot.runtime import Runtime
from hygienebot.services.proposals import ProposalState
from hygienebot.services.team import Team, go_live_announcement
from hygienebot.web.app import activity_view
from tests.test_serve import CHANNEL, Install
from tests.test_standup import World

pytestmark = pytest.mark.anyio


def in_mode(world: World, mode: str) -> World:
    """Start the bot again with the team in this mode, as after `team live` or `team shadow`."""
    world.team = world.team.model_copy(update={"mode": mode})
    world.reader = world.start(world.model)
    return world


@pytest.fixture
def world(demo_runtime: Runtime, clock: FixedClock) -> World:
    return in_mode(World(demo_runtime, clock), "shadow")


def shadowed(world: World) -> list[tuple[str, str]]:
    found = world.runtime.proposals.in_state(ProposalState.SHADOW)
    return [(stored.proposal.issue, stored.proposal.to_value) for stored in found]


async def test_in_shadow_a_change_is_recorded_and_nobody_is_asked(world: World) -> None:
    assert await world.reader.read("sam", "ATL-20 is done") == 1

    assert world.chat.outbox == []
    assert shadowed(world) == [("ATL-20", "Done")]
    assert world.said("ATL-20: In Progress -> Done. Shadow mode: sam was not asked.") != []

    # Said again, it is not recorded again.
    assert await world.reader.read("sam", "ATL-20 is done") == 0
    assert world.said("ATL-20: In Progress -> Done. Not sent: this was found in shadow") != []
    assert len(shadowed(world)) == 1

    newest = world.runtime.activity.recent()[0]
    view = activity_view(newest, world.team.name_of)
    assert view.outcome == "Shadow mode: nobody was asked"


async def test_what_was_found_in_shadow_is_asked_once_the_team_is_live(world: World) -> None:
    await world.reader.read("sam", "ATL-20 is done")

    in_mode(world, "live")
    assert await world.reader.read("sam", "ATL-20 is done") == 1

    (sent,) = world.chat.outbox
    assert sent.to_user_id == "sam"
    assert shadowed(world) == [("ATL-20", "Done")]  # The shadow record stays as it was.


async def test_shadow_starts_with_the_last_few_days_of_the_channel(
    world: World, clock: FixedClock
) -> None:
    world.write("sam", "ATL-20 is done")
    clock.advance(timedelta(days=1))

    await world.tick()

    assert world.said("Shadow mode: reading the last 3 days of the standup channel.") != []
    assert shadowed(world) == [("ATL-20", "Done")]
    assert world.chat.outbox == []


async def test_in_shadow_the_sender_of_notes_gets_no_reply(world: World, clock: FixedClock) -> None:
    await world.tick()
    message = world.chat.post_as("priya", "D-PRIYA", "Sam: ATL-20 is done", at=clock.now())
    world.reader.heard(ChannelEvent("posted", message, direct=True))
    clock.advance(timedelta(minutes=1))

    await world.tick()

    assert world.chat.outbox == []
    assert shadowed(world) == [("ATL-20", "Done")]
    assert world.said("Shadow mode: priya was not told how their notes went.") != []


def test_the_announcement_says_what_is_read_where_it_goes_and_how_to_mute() -> None:
    text = go_live_announcement("example-model on Ollama")

    assert "What people on the team list write in this channel" in text
    assert "the language model this team connected (example-model on Ollama)" in text
    assert "Nothing changes in Jira until they press Accept." in text
    assert "Mute a ticket" in text
    assert "(" not in go_live_announcement(None)


# --- the commands ----------------------------------------------------------------------


@dataclass(frozen=True)
class Found:
    account_id: str


@pytest.fixture
def install(
    settings: Settings, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Install]:
    made = Install(settings, clock)

    async def find_user(name: str) -> Found | None:
        return Found("acct-priya") if name == "Priya" else None

    monkeypatch.setattr(made.tracker, "find_user", find_user, raising=False)
    monkeypatch.setattr(cli, "open_runtime", made.open)
    yield made
    for runtime in made.runtimes:
        runtime.close()


def team(install: Install) -> Team:
    runtime = install.open(install.settings)
    try:
        found = runtime.team.get()
    finally:
        runtime.close()
    assert found is not None
    return found


SET = ["team", "set", "--project", "ATL", "--channel", CHANNEL, "--member", "U0PRIYA1=Priya"]


def test_a_new_team_starts_in_shadow_and_goes_live_with_an_announcement(
    install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(SET) == 0
    assert team(install).mode == "shadow"
    assert "The team is in shadow mode" in capsys.readouterr().out

    assert cli.main(["team", "live"]) == 0

    assert team(install).mode == "live"
    ((channel, text),) = install.chat.posts
    assert channel == CHANNEL
    assert text.startswith("Hello. I am Hygiene Bot")
    out = capsys.readouterr().out
    assert "Told the team in the standup channel" in out
    assert "The team is live" in out

    # Saving the team again keeps it live, and going live twice says nothing twice.
    assert cli.main(SET) == 0
    assert team(install).mode == "live"
    assert cli.main(["team", "live"]) == 0
    assert len(install.chat.posts) == 1


def test_a_team_that_cannot_be_told_stays_in_shadow(
    install: Install, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(SET) == 0

    async def down(_channel: str, _text: str) -> None:
        raise PortError("Slack could not be reached.")

    monkeypatch.setattr(install.chat, "post_in_channel", down)
    assert cli.main(["team", "live"]) == 1
    assert team(install).mode == "shadow"
    assert "The team could not be told, so it stays in shadow." in capsys.readouterr().out

    assert cli.main(["team", "live", "--no-announce"]) == 0
    assert team(install).mode == "live"

    assert cli.main(["team", "shadow"]) == 0
    assert team(install).mode == "shadow"
    assert install.chat.posts == []


def test_the_mode_needs_a_team(install: Install, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["team", "live"]) == 1
    assert "No team is set up yet." in capsys.readouterr().out
