from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from hygienebot.scenarios import (
    GapType,
    ScenarioError,
    builtin_scenarios,
    get_builtin,
    load_scenario,
)
from hygienebot.scenarios.loader import BUILTIN_DIR

SEED = "standup-done-not-moved"


def _seed_data() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(
        (BUILTIN_DIR / f"{SEED}.yaml").read_text(encoding="utf-8")
    )
    return data


def _write(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_every_built_in_scenario_loads_and_is_named_after_its_file() -> None:
    scenarios = builtin_scenarios()

    assert scenarios
    assert len({scenario.id for scenario in scenarios}) == len(scenarios)
    assert sorted(path.stem for path in BUILTIN_DIR.glob("*.yaml")) == sorted(
        scenario.id for scenario in scenarios
    )


def test_seed_scenario_states_its_answers_up_front() -> None:
    scenario = get_builtin(SEED)

    assert scenario.viewer.id == "you"
    assert [(p.issue, p.to, p.change.from_, p.change.to) for p in scenario.expected.proposals] == [
        ("ATL-12", "priya", "In Progress", "Done"),
        ("ATL-18", "dana", "To Do", "In Progress"),
    ]
    assert all(p.gap is GapType.STATUS_DRIFT for p in scenario.expected.proposals)
    assert scenario.expected.quiet == ["ATL-15"]
    for proposal in scenario.expected.proposals:
        author = scenario.issue(proposal.issue).assignee
        assert author == proposal.to
        assert any(
            proposal.evidence in message.text and message.author == author
            for message in scenario.chat.messages
        )


def test_unknown_built_in_scenario_lists_what_exists() -> None:
    with pytest.raises(ScenarioError, match=SEED):
        get_builtin("no-such-scenario")


def _break(mutate: Any) -> dict[str, Any]:
    data = copy.deepcopy(_seed_data())
    mutate(data)
    return data


BROKEN: dict[str, tuple[Any, str]] = {
    "unknown assignee": (
        lambda d: d["tracker"]["issues"][0].update(assignee="nobody"),
        "unknown member nobody",
    ),
    "unknown author": (
        lambda d: d["chat"]["messages"][0].update(author="nobody"),
        "written by unknown member",
    ),
    "evidence that was never said": (
        lambda d: d["expected"]["proposals"][0].update(evidence="it shipped last week"),
        "not a verbatim quote",
    ),
    "a move the workflow forbids": (
        lambda d: d["expected"]["proposals"][1]["change"].update(to="Done"),
        "does not allow ATL-18",
    ),
    "a stale starting status": (
        lambda d: d["expected"]["proposals"][0]["change"].update({"from": "To Do"}),
        "but the issue is In Progress",
    ),
    "two viewers": (
        lambda d: d["team"]["members"][1].update(viewer=True),
        "exactly one member must be the viewer",
    ),
    "an issue both proposed and quiet": (
        lambda d: d["expected"].update(quiet=["ATL-12"]),
        "both the proposals and the quiet list",
    ),
    "an issue from another project": (
        lambda d: d["tracker"]["issues"][0].update(key="ZZZ-1"),
        "not in project ATL",
    ),
    "an unknown field": (lambda d: d.update(surprise=True), "surprise"),
    "a newer format": (lambda d: d.update(format=1), "format"),
}


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_an_inconsistent_scenario_is_rejected_with_the_reason(tmp_path: Path, name: str) -> None:
    mutate, reason = BROKEN[name]
    path = _write(tmp_path, _break(mutate))

    with pytest.raises(ScenarioError, match=reason):
        load_scenario(path)


def test_unreadable_files_are_reported_plainly(tmp_path: Path) -> None:
    with pytest.raises(ScenarioError, match="Cannot read scenario file"):
        load_scenario(tmp_path / "missing.yaml")

    broken = tmp_path / "broken.yaml"
    broken.write_text("team: [unclosed", encoding="utf-8")
    with pytest.raises(ScenarioError, match="not valid YAML"):
        load_scenario(broken)
