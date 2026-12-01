from __future__ import annotations

from pathlib import Path

import pytest

from hygienebot.config import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    ConfigError,
    Settings,
    check_data_dir,
    default_data_dir,
    display_path,
    find_enclosing_repo,
)


def test_default_data_dir_follows_each_platform(tmp_path: Path) -> None:
    windows = default_data_dir({"LOCALAPPDATA": str(tmp_path)}, platform="win32")
    assert windows == tmp_path / "hygienebot"

    linux = default_data_dir({"XDG_DATA_HOME": str(tmp_path)}, platform="linux")
    assert linux == tmp_path / "hygienebot"

    linux_default = default_data_dir({}, platform="linux")
    assert linux_default == Path.home() / ".local" / "share" / "hygienebot"

    mac = default_data_dir({}, platform="darwin")
    assert mac == Path.home() / "Library" / "Application Support" / "hygienebot"


def test_settings_defaults_bind_to_this_machine_only(tmp_path: Path) -> None:
    settings = Settings.from_env({"HYGIENEBOT_DATA_DIR": str(tmp_path)})
    assert settings.data_dir == tmp_path
    assert settings.host == DEFAULT_HOST == "127.0.0.1"
    assert settings.port == DEFAULT_PORT
    assert settings.secret_key is None


def test_settings_read_the_environment(tmp_path: Path) -> None:
    settings = Settings.from_env(
        {
            "HYGIENEBOT_DATA_DIR": str(tmp_path),
            "HYGIENEBOT_HOST": "0.0.0.0",  # noqa: S104 - a value under test, nothing binds to it
            "HYGIENEBOT_PORT": "9000",
            "HYGIENEBOT_SECRET_KEY": "not-a-real-key",
        }
    )
    assert settings.host == "0.0.0.0"  # noqa: S104
    assert settings.port == 9000
    assert settings.secret_key is not None
    assert "not-a-real-key" not in repr(settings)


@pytest.mark.parametrize("bad_port", ["abc", "0", "70000"])
def test_bad_port_is_refused(tmp_path: Path, bad_port: str) -> None:
    with pytest.raises(ConfigError, match="HYGIENEBOT_PORT"):
        Settings.from_env({"HYGIENEBOT_DATA_DIR": str(tmp_path), "HYGIENEBOT_PORT": bad_port})


def test_data_dir_inside_a_repository_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    inside = repo / "data"

    assert find_enclosing_repo(inside) == repo.resolve()
    with pytest.raises(ConfigError, match="inside the git repository"):
        check_data_dir(inside)


def test_there_is_no_way_to_switch_the_repository_check_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setenv("HYGIENEBOT_ALLOW_DATA_IN_REPO", "1")

    with pytest.raises(ConfigError):
        check_data_dir(Settings.from_env({"HYGIENEBOT_DATA_DIR": str(repo / "data")}).data_dir)


def test_error_messages_do_not_name_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "people" / "jane"
    (home / "project" / ".git").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)

    with pytest.raises(ConfigError) as caught:
        check_data_dir(home / "project" / "data")

    assert "jane" not in str(caught.value)
    assert "~/project/data" in str(caught.value)
    assert "~/project." in str(caught.value)


def test_paths_are_shown_without_naming_the_user() -> None:
    inside_home = Path.home() / "some" / "folder"

    assert display_path(inside_home) == "~/some/folder"
    assert Path.home().name not in display_path(inside_home)


def test_data_dir_outside_a_repository_is_accepted(tmp_path: Path) -> None:
    assert find_enclosing_repo(tmp_path / "data") is None
    check_data_dir(tmp_path / "data")


def test_tests_cannot_reach_this_machines_data_folder() -> None:
    """With no folder named, settings must point at the empty test folder, not at home."""
    from hygienebot.config import Settings

    for env in ({}, {"PATH": "x"}):
        assert "no-machine-settings" in Settings.from_env(env).data_dir.parts
