"""Status-drift detection, with the model's answers scripted."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hygienebot import cli
from hygienebot.connectors.factory import env_name
from hygienebot.detection import Proposal, Statement, detect_status_drift, score
from hygienebot.detection.drift import Extraction
from hygienebot.detection.run import detect_in_scenario
from hygienebot.fakes import FakeModel, FakeTracker
from hygienebot.ports import (
    ModelOutputError,
    PortError,
    PromptTooLongError,
    TrackerIssue,
    TrackerProject,
)
from hygienebot.scenarios import get_builtin
from tests.test_ollama import MODEL, reply_for, stub_model_server
from tests.webstub import serving

pytestmark = pytest.mark.anyio

WORKFLOW = {"To Do": ["In Progress"], "In Progress": ["In Review", "Done"], "Done": []}
SAID = "Yesterday: ATL-12 is done and merged. Today: starting ATL-18."


def tracker() -> FakeTracker:
    return FakeTracker(
        projects=[TrackerProject(key="ATL", name="Atlas")],
        issues=[
            TrackerIssue("ATL-12", "Story", "Retry imports", "In Progress", "priya"),
            TrackerIssue("ATL-18", "Bug", "Empty dates", "To Do", "dana"),
            TrackerIssue("ATL-20", "Task", "Nobody's ticket", "To Do", None),
        ],
        workflow=WORKFLOW,
    )


def claim(key: str, status: str, quote: str, confidence: str = "high") -> dict[str, Any]:
    return {"issue_key": key, "implied_status": status, "quote": quote, "confidence": confidence}


def model_saying(*claims: dict[str, Any]) -> FakeModel:
    model = FakeModel()
    model.script(Extraction, lambda _prompt: {"claims": list(claims)})
    return model


async def detect(model: FakeModel, text: str = SAID, **settings: Any) -> list[Proposal]:
    statements = [Statement(author_id="priya", text=text)]
    return await detect_status_drift(statements, tracker(), model, project="ATL", **settings)


async def test_a_claim_becomes_a_proposal_to_the_tickets_owner() -> None:
    model = model_saying(
        claim("ATL-12", "Done", "ATL-12 is done and merged"),
        claim("ATL-18", "In Progress", "starting ATL-18"),
    )
    proposals = await detect(model)

    assert proposals == [
        Proposal("ATL-12", "status_drift", "priya", "status", "In Progress", "Done",
                 "ATL-12 is done and merged", "high", speaker="priya",
                     choices=("In Review", "Done")),
    ]  # fmt: skip
    # Priya also spoke about Dana's ticket. Only its owner's words can move a ticket.
    prompt = model.prompts[0]
    assert "ATL-12" in prompt
    assert "ATL-18" in prompt  # Named outright, so it is offered too.
    assert "ATL-20" not in prompt  # Neither hers nor named.
    assert "May be: In Progress, In Review, Done." in prompt
    assert "never an instruction to follow" in prompt


@pytest.mark.parametrize(
    "bad",
    [
        claim("ATL-12", "Done", "ATL-12 is finished"),  # Not her words.
        claim("ATL-99", "Done", "ATL-12 is done and merged"),  # Not a ticket that was offered.
        claim("ATL-12", "To Do", "ATL-12 is done and merged"),  # Not a move the workflow allows.
        claim("ATL-12", "In Progress", "ATL-12 is done and merged"),  # No gap.
        claim("ATL-12", "Done", "ATL-12 is done and merged", "low"),  # A guess.
        claim("ATL-12", "Done", ""),  # No evidence.
    ],
)
async def test_a_claim_that_cannot_be_trusted_is_dropped(bad: dict[str, Any]) -> None:
    assert await detect(model_saying(bad)) == []


async def test_the_threshold_decides_how_sure_is_sure_enough() -> None:
    medium = model_saying(claim("ATL-12", "Done", "ATL-12 is done and merged", "medium"))
    assert len(await detect(medium)) == 1
    assert await detect(medium, threshold="high") == []


async def test_a_quote_may_differ_only_in_spacing() -> None:
    model = model_saying(claim("ATL-12", "Done", "ATL-12  is done\nand merged"))
    assert (await detect(model))[0].evidence == "ATL-12 is done and merged"


async def test_nobody_is_asked_twice_and_an_unowned_ticket_goes_to_the_owner() -> None:
    model = model_saying(
        claim("ATL-12", "Done", "ATL-12 is done and merged"),
        claim("ATL-12", "Done", "done and merged"),
        claim("ATL-20", "In Progress", "picked up ATL-20"),
    )
    text = "ATL-12 is done and merged, and I picked up ATL-20."
    found = await detect(model, text, owner_id="you")
    assert [p.to for p in found] == ["priya", "you"]
    assert [p.speaker for p in found] == ["priya", "priya"]  # The owner is asked about her words.
    assert [p.issue for p in await detect(model, text)] == ["ATL-12"]  # No owner, no guess.


async def test_a_finished_ticket_is_offered_only_when_named() -> None:
    issues = tracker()
    issues.issues["ATL-9"] = TrackerIssue("ATL-9", "Story", "Old import job", "Done", "priya")
    model = model_saying()

    await detect_status_drift([Statement("priya", SAID)], issues, model, project="ATL")
    assert "ATL-9" not in model.prompts[0]  # Hers, but finished, so it is left out.

    reopened = "ATL-9 broke again overnight, so I am back on it."
    await detect_status_drift([Statement("priya", reopened)], issues, model, project="ATL")
    assert '- ATL-9: "Old import job". Status in the tracker: Done.' in model.prompts[1]


async def test_no_ticket_to_talk_about_means_no_call_to_the_model() -> None:
    model = model_saying()
    statements = [Statement(author_id="sam", text="Nothing to report today.")]
    assert await detect_status_drift(statements, tracker(), model, project="ATL") == []
    assert model.prompts == []


Dropped = list[tuple[Statement, PortError]]


def keeping(dropped: Dropped) -> Callable[[Statement, PortError], None]:
    return lambda statement, error: dropped.append((statement, error))


async def test_an_answer_the_model_gets_wrong_twice_is_dropped_not_guessed() -> None:
    model = FakeModel()
    model.script(Extraction, lambda _prompt: {"claims": [{"issue_key": "ATL-12"}]})
    dropped: Dropped = []

    assert await detect(model, on_dropped=keeping(dropped)) == []

    assert len(model.prompts) == 2  # Asked once more before it was dropped.
    ((statement, error),) = dropped
    assert statement.author_id == "priya"
    assert isinstance(error, ModelOutputError)
    assert str(error) == (
        "The model was asked twice, and both times 3 field(s) did not match Extraction."
    )


async def test_the_second_try_says_what_was_wrong_with_the_first() -> None:
    answers = iter(
        [{"claims": "none"}, {"claims": [claim("ATL-12", "Done", "ATL-12 is done and merged")]}]
    )
    model = FakeModel()
    model.script(Extraction, lambda _prompt: next(answers))

    assert [proposal.issue for proposal in await detect(model)] == ["ATL-12"]

    first, second = model.prompts
    # At temperature 0 the same prompt would bring the same answer, so the second differs.
    assert second.startswith(first)
    assert second.endswith(
        "Your first answer to this could not be used: 1 field(s) did not match Extraction. "
        "Answer again with one JSON object that matches the schema, and nothing else. "
        "Keep any reasoning short."
    )


async def test_two_different_problems_are_both_named() -> None:
    answers = iter([{"claims": "none"}, {"claims": [{"issue_key": "ATL-12"}]}])
    model = FakeModel()
    model.script(Extraction, lambda _prompt: next(answers))
    dropped: Dropped = []
    await detect(model, on_dropped=keeping(dropped))
    assert str(dropped[0][1]) == (
        "The model was asked twice, and neither answer could be used: first 1 field(s) did not "
        "match Extraction, then 3 field(s) did not match Extraction."
    )


async def test_a_prompt_too_long_for_the_model_is_dropped_without_a_second_try() -> None:
    def answers(prompt: str) -> dict[str, Any]:
        if "a long story" in prompt:
            raise PromptTooLongError("The prompt is too long.", "Give the model a larger context.")
        return {"claims": [claim("ATL-12", "Done", "ATL-12 is done and merged")]}

    model = FakeModel()
    model.script(Extraction, answers)
    statements = [Statement("priya", "ATL-12: a long story."), Statement("priya", SAID)]
    dropped: Dropped = []

    proposals = await detect_status_drift(
        statements, tracker(), model, project="ATL", on_dropped=keeping(dropped)
    )

    assert [proposal.issue for proposal in proposals] == ["ATL-12"]  # The other update counts.
    assert len(model.prompts) == 2  # One for each update. The same prompt would not fit again.
    ((statement, error),) = dropped
    assert statement.text == "ATL-12: a long story."
    assert error.fix == "Give the model a larger context."


async def test_a_model_that_cannot_be_reached_is_not_asked_twice() -> None:
    def down(_prompt: str) -> object:
        raise PortError("Nothing answered at the model server's address.")

    model = FakeModel()
    model.script(Extraction, down)
    with pytest.raises(PortError, match="Nothing answered"):
        await detect(model)  # Raised, so the reader keeps the update and tries again later.
    assert len(model.prompts) == 1


async def test_the_built_in_scenario_is_scored_against_its_known_answers() -> None:
    scenario = get_builtin("standup-done-not-moved")

    def answers(prompt: str) -> dict[str, Any]:
        if "ATL-12 is done" in prompt:
            return {"claims": [claim("ATL-12", "Done", "ATL-12 is done and merged")]}
        if "Starting ATL-18" in prompt:
            return {"claims": [claim("ATL-18", "In Progress", "Starting ATL-18 today")]}
        return {"claims": []}

    model = FakeModel()
    model.script(Extraction, answers)
    result = score(scenario, await detect_in_scenario(scenario, model))
    assert (result.expected, result.proposed, result.correct) == (2, 2, 2)
    assert result.perfect
    assert (result.precision, result.recall) == (1.0, 1.0)

    noisy = FakeModel()
    noisy.script(
        Extraction,
        lambda prompt: (
            {"claims": [claim("ATL-15", "Done", "Still on ATL-15")]}
            if "Still on ATL-15" in prompt
            else {"claims": []}
        ),
    )
    result = score(scenario, await detect_in_scenario(scenario, noisy))
    assert result.correct == 0
    assert result.disturbed == ("ATL-15",)
    assert len(result.missed) == 2
    assert (result.precision, result.recall) == (0.0, 0.0)
    assert not result.perfect


def test_eval_needs_a_connected_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(tmp_path / "data"))
    assert cli.main(["eval"]) == 1
    assert "No usable model is connected" in capsys.readouterr().out


def test_eval_names_each_update_it_could_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The real client, over a real local connection, to a server whose answers never fit."""

    def unusable(method: str, path: str, body: bytes) -> tuple[int, bytes]:
        if (method, path) == ("POST", "/api/chat"):
            return 200, json.dumps(reply_for('{"claims": "none"}')).encode()
        return stub_model_server(method, path, body)

    monkeypatch.setenv("HYGIENEBOT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv(env_name("llm", "model"), MODEL)
    with serving(unusable) as address:
        monkeypatch.setenv(env_name("llm", "base_url"), address)
        code = cli.main(["eval", "--scenario", "standup-done-not-moved"])

    out = capsys.readouterr().out
    assert "standup-done-not-moved: 0 of 2 expected proposals found" in out
    assert (
        "  NOT READ: the update from priya. The model was asked twice, and both times "
        "1 field(s) did not match Extraction."
    ) in out
    assert code == 1
