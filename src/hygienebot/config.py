"""Settings from the environment, and where the data directory lives.

The data directory holds the database, snapshots and the secret key. It must
never sit inside a git work tree: this repository is public, and a data
directory inside it is one `git add` away from publishing a team's tokens.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import SecretStr

APP_NAME = "hygienebot"
ENV_PREFIX = "HYGIENEBOT_"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8321


class ConfigError(Exception):
    """A setting is missing or unusable. The message says how to fix it."""


def display_path(path: Path) -> str:
    """Show a path without naming the user: a home folder becomes ~."""
    try:
        return "~/" + path.resolve().relative_to(Path.home().resolve()).as_posix()
    except ValueError:
        return str(path)


def default_data_dir(env: Mapping[str, str] | None = None, platform: str | None = None) -> Path:
    """Return the per-user data directory for this platform."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if platform == "win32":
        base = env.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
    elif platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        xdg = env.get("XDG_DATA_HOME")
        root = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return root / APP_NAME


def default_config_dir(env: Mapping[str, str] | None = None, platform: str | None = None) -> Path:
    """Return the per-user folder for settings that describe this machine.

    It is separate from the data directory on purpose: clearing an install's
    data must not also remove a machine-wide safeguard such as the GPU guard.
    """
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if platform == "win32":
        base = env.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    else:
        xdg = env.get("XDG_CONFIG_HOME")
        root = Path(xdg) if xdg else Path.home() / ".config"
    return root / APP_NAME


def find_enclosing_repo(path: Path) -> Path | None:
    """Return the git work tree that contains `path`, or None."""
    current = path.resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def check_data_dir(path: Path) -> None:
    """Refuse a data directory that lives inside a git work tree. There is no override."""
    repo = find_enclosing_repo(path)
    if repo is not None:
        raise ConfigError(
            f"The data directory {display_path(path)} is inside the git repository at "
            f"{display_path(repo)}. It holds tokens and team data, so it must live outside "
            f"any repository. Set {ENV_PREFIX}DATA_DIR to a folder elsewhere."
        )


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    secret_key: SecretStr | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        raw_dir = env.get(f"{ENV_PREFIX}DATA_DIR")
        data_dir = Path(raw_dir).expanduser() if raw_dir else default_data_dir(env)

        raw_port = env.get(f"{ENV_PREFIX}PORT")
        port = DEFAULT_PORT
        if raw_port:
            try:
                port = int(raw_port)
            except ValueError as error:
                raise ConfigError(f"{ENV_PREFIX}PORT must be a number.") from error
            if not 1 <= port <= 65535:
                raise ConfigError(f"{ENV_PREFIX}PORT must be between 1 and 65535.")

        raw_key = env.get(f"{ENV_PREFIX}SECRET_KEY")
        return cls(
            data_dir=data_dir,
            host=env.get(f"{ENV_PREFIX}HOST") or DEFAULT_HOST,
            port=port,
            secret_key=SecretStr(raw_key) if raw_key else None,
        )
