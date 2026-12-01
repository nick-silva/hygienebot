"""Scoring proposals against a scenario whose right answers are known."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from hygienebot.detection.drift import Proposal
from hygienebot.scenarios.schema import Scenario

Key = tuple[str, str, str, str]


@dataclass(frozen=True)
class Score:
    expected: int
    proposed: int
    correct: int
    missed: tuple[Key, ...]
    wrong: tuple[Key, ...]
    disturbed: tuple[str, ...]
    """Tickets the scenario says to stay quiet about, that were proposed anyway."""

    @property
    def precision(self) -> float:
        return self.correct / self.proposed if self.proposed else 1.0

    @property
    def recall(self) -> float:
        return self.correct / self.expected if self.expected else 1.0

    @property
    def perfect(self) -> bool:
        return not self.missed and not self.wrong


def score(scenario: Scenario, proposals: Sequence[Proposal]) -> Score:
    """Compare what was proposed with what the scenario expects: ticket, person, and change."""
    expected: set[Key] = {
        (item.issue, item.to, item.change.from_, item.change.to)
        for item in scenario.expected.proposals
    }
    proposed: set[Key] = {(p.issue, p.to, p.from_value, p.to_value) for p in proposals}
    quiet = set(scenario.expected.quiet)
    return Score(
        expected=len(expected),
        proposed=len(proposed),
        correct=len(expected & proposed),
        missed=tuple(sorted(expected - proposed)),
        wrong=tuple(sorted(proposed - expected)),
        disturbed=tuple(sorted({key[0] for key in proposed} & quiet)),
    )
