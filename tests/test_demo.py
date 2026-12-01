from __future__ import annotations

from pathlib import Path

import pytest

from hygienebot.config import ConfigError, Settings
from hygienebot.connectors import HealthStatus
from hygienebot.demo import HELLO, build_demo_world, open_demo_runtime, start_demo
from hygienebot.runtime import Runtime
from hygienebot.scenarios import get_builtin

pytestmark = pytest.mark.anyio


def test_demo_world_holds_the_scenario() -> None:
    scenario = get_builtin("standup-done-not-moved")

    world = build_demo_world(scenario)

    assert sorted(world.chat.members) == ["dana", "priya", "sam", "you"]
    assert [m.author_id for m in world.chat.channel_messages] == ["priya", "sam", "dana"]
    assert sorted(world.tracker.issues) == ["ATL-12", "ATL-15", "ATL-18"]
    assert world.tracker.issues["ATL-12"].status == "In Progress"
    assert world.chat.outbox == []


async def test_demo_starts_with_no_credentials_and_says_hello(demo_runtime: Runtime) -> None:
    views = await start_demo(demo_runtime)

    assert [view.status for view in views] == [HealthStatus.OK] * 3
    assert demo_runtime.connections.all_required_ok()
    assert demo_runtime.demo is not None
    assert [(sent.to_user_id, sent.text) for sent in demo_runtime.demo.chat.outbox] == [
        ("you", HELLO)
    ]
    assert demo_runtime.secrets.names() == []


async def test_demo_says_nothing_when_a_connection_is_broken(demo_runtime: Runtime) -> None:
    assert demo_runtime.demo is not None
    demo_runtime.demo.chat.missing_scopes = ("im:write",)

    views = await start_demo(demo_runtime)

    assert views[0].status is HealthStatus.FAILING
    assert demo_runtime.demo.chat.outbox == []


def test_demo_keeps_everything_inside_its_data_directory(demo_runtime: Runtime) -> None:
    root = demo_runtime.home.root

    assert demo_runtime.home.db_path.is_file()
    assert demo_runtime.home.key_path.is_file()
    assert demo_runtime.home.db_path.parent == root
    assert demo_runtime.migration.snapshot_path is None


def test_a_data_directory_inside_a_repository_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)

    with pytest.raises(ConfigError, match="must live outside any repository"):
        open_demo_runtime(Settings(data_dir=repo / "data"))

    assert not (repo / "data").exists()
