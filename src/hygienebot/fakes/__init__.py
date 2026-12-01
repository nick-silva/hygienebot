"""In-memory stand-ins for Slack, Jira and the model.

They implement the same ports as the real connectors, so tests, demo mode and
the scenario set exercise the bot's real logic with no network and no keys.
"""

from hygienebot.fakes.chat import FakeChat
from hygienebot.fakes.model import FakeModel
from hygienebot.fakes.tracker import FakeTracker

__all__ = ["FakeChat", "FakeModel", "FakeTracker"]
