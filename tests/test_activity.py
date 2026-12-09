"""The Activity page: every proposal, who was asked, and what became of it."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hygienebot.cli import main
from hygienebot.clock import FixedClock
from hygienebot.runtime import Runtime
from hygienebot.services.activity import Activity
from hygienebot.services.proposals import ProposalState
from hygienebot.web import create_app
from hygienebot.web.app import format_wait
from tests.test_flow import DONE, REVIEW, UNOWNED, World


def page(runtime: Runtime) -> str:
    with TestClient(create_app(runtime, allowed_hosts=["testserver"])) as client:
        response = client.get("/activity")
    assert response.status_code == 200
    return response.text


def by_issue(runtime: Runtime) -> dict[str, Activity]:
    return {one.stored.proposal.issue: one for one in runtime.activity.recent()}


def test_an_empty_page_says_what_will_appear(demo_runtime: Runtime) -> None:
    text = page(demo_runtime)

    assert "Nothing yet." in text
    assert "<table" not in text
    assert '<a href="/activity" aria-current="page">Activity</a>' in text


def test_each_proposal_is_listed_with_its_steps(demo_runtime: Runtime, clock: FixedClock) -> None:
    world = World(demo_runtime)

    async def play() -> None:
        done, review = await world.asked_together(DONE, REVIEW)
        clock.advance(timedelta(minutes=5))
        await world.flow.decide(done.id, "priya", accept=True)
        clock.advance(timedelta(hours=2))
        await world.flow.decide(review.id, "priya", accept=False, note="Still with <QA>.")
        world.record(UNOWNED)  # Found, and not yet asked.

    asyncio.run(play())

    found = demo_runtime.activity.recent()
    assert [one.stored.proposal.issue for one in found] == ["ATL-30", "ATL-14", "ATL-12"]
    seen = by_issue(demo_runtime)
    applied = seen["ATL-12"]
    assert [step.to for step in applied.steps] == [
        ProposalState.PENDING,
        ProposalState.SENT,
        ProposalState.ACCEPTED,
        ProposalState.APPLIED,
    ]
    assert [step.actor for step in applied.steps][2] == "priya"
    assert applied.answered_after == timedelta(minutes=5)
    assert seen["ATL-14"].answered_after == timedelta(hours=2, minutes=5)
    assert seen["ATL-30"].answered_after is None

    text = page(demo_runtime)
    assert "3 proposals:" in text
    assert "1 applied, 1 rejected, 1 waiting for an answer" in text
    assert '<span class="pill pill-ok">Applied</span>' in text
    assert '<span class="pill pill-failing">Rejected</span>' in text
    assert "Not sent yet" in text
    assert "In Progress → Done" in text
    assert "5 minutes" in text
    assert "2 hours" in text
    assert "Accepted, by Priya" in text
    assert "Changed in the tracker</li>" in text  # The bot's own steps name nobody.
    # Words from chat and a person's note are shown as text, never as markup.
    assert "ATL-12 is &lt;done&gt;" in text
    assert "<strong>Their note:</strong> Still with &lt;QA&gt;." in text
    assert "<QA>" not in text
    assert "Retry &amp; resume imports" in text


def test_a_mute_and_its_undoing_are_both_shown(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)

    async def play() -> None:
        sent = await world.asked()
        await world.flow.mute(sent.id, "priya")
        await world.flow.unmute(sent.id, "priya")

    asyncio.run(play())

    text = page(demo_runtime)
    assert "Muted, by Priya" in text
    assert "Unmuted, by Priya" in text
    assert "Waiting for an answer" in text


def test_a_question_nobody_answered_shows_no_time_to_answer(
    demo_runtime: Runtime, clock: FixedClock
) -> None:
    world = World(demo_runtime)

    async def play() -> None:
        sent = await world.asked()
        clock.advance(timedelta(days=7))
        world.proposals.move(sent.id, ProposalState.EXPIRED, actor="bot")

    asyncio.run(play())

    assert by_issue(demo_runtime)["ATL-12"].answered_after is None
    text = page(demo_runtime)
    assert "No answer" in text
    assert "7 days" not in text
    assert "Closed for want of an answer</li>" in text


def test_words_from_notes_say_whose_notes(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    world.record(replace(DONE, noted_by="sam"))

    assert "From standup notes sent by Sam." in page(demo_runtime)


def test_only_the_newest_are_read(demo_runtime: Runtime) -> None:
    world = World(demo_runtime)
    world.record(DONE)
    world.record(REVIEW)

    (only,) = demo_runtime.activity.recent(limit=1)

    assert only.stored.proposal.issue == "ATL-14"
    assert [step.to for step in only.steps] == [ProposalState.PENDING]


@pytest.mark.parametrize(
    ("length", "said"),
    [
        (None, ""),
        (timedelta(seconds=20), "under a minute"),
        (timedelta(seconds=60), "1 minute"),
        (timedelta(minutes=59), "59 minutes"),
        (timedelta(hours=1), "1 hour"),
        (timedelta(hours=47), "47 hours"),
        (timedelta(days=3, hours=2), "3 days"),
    ],
)
def test_a_wait_is_given_in_its_largest_unit(length: timedelta | None, said: str) -> None:
    assert format_wait(length) == said


def test_the_web_command_serves_this_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    served: list[tuple[str, int, str]] = []

    def run(app: object, *, host: str, port: int, log_config: object) -> None:
        with TestClient(app, base_url=f"http://{host}:{port}") as client:  # type: ignore[arg-type]
            served.append((host, port, client.get("/activity").text))

    monkeypatch.setattr(uvicorn, "run", run)
    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(tmp_path / "data"))

    assert main(["web", "--port", "8400"]) == 0

    ((host, port, text),) = served
    assert (host, port) == ("127.0.0.1", 8400)
    assert "Nothing yet." in text
    assert "Demo mode" not in text
    out = capsys.readouterr().out
    assert "Open http://127.0.0.1:8400 to look around." in out
    assert "These pages have no sign-in." in out

    # With no sign-in, a real install's pages are never offered to other machines.
    assert main(["web", "--host", "0.0.0.0"]) == 2  # noqa: S104
    assert len(served) == 1
    assert "served to this machine only" in capsys.readouterr().out
