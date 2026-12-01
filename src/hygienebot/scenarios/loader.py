"""Read scenario files."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from hygienebot.scenarios.schema import Scenario

BUILTIN_DIR = Path(__file__).resolve().parent / "data"


class ScenarioError(Exception):
    """A scenario file is missing, unreadable or inconsistent."""


def load_scenario(path: Path) -> Scenario:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ScenarioError(f"Cannot read scenario file {path.name}: {error.strerror}") from error
    except yaml.YAMLError as error:
        raise ScenarioError(f"{path.name} is not valid YAML: {error}") from error
    try:
        return Scenario.model_validate(raw)
    except ValidationError as error:
        details = "; ".join(
            f"{'.'.join(str(part) for part in item['loc']) or 'scenario'}: {item['msg']}"
            for item in error.errors()
        )
        raise ScenarioError(f"{path.name} is not a valid scenario: {details}") from error


def builtin_scenarios() -> list[Scenario]:
    """The scenarios that ship inside the package, in file-name order."""
    return [load_scenario(path) for path in sorted(BUILTIN_DIR.glob("*.yaml"))]


def get_builtin(scenario_id: str) -> Scenario:
    for scenario in builtin_scenarios():
        if scenario.id == scenario_id:
            return scenario
    known = ", ".join(scenario.id for scenario in builtin_scenarios())
    raise ScenarioError(f"No built-in scenario named '{scenario_id}'. Available: {known}.")
