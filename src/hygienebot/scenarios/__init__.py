"""Scenarios: a small world with known answers.

A scenario states where the tracker starts, what people say, and the proposals
a correct bot would make. The same files feed the tests, the model evaluation,
the live sandbox and demo mode.
"""

from hygienebot.scenarios.loader import (
    ScenarioError,
    builtin_scenarios,
    get_builtin,
    load_scenario,
)
from hygienebot.scenarios.schema import GapType, Scenario

__all__ = [
    "GapType",
    "Scenario",
    "ScenarioError",
    "builtin_scenarios",
    "get_builtin",
    "load_scenario",
]
