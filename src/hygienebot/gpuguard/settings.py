"""The GPU guard file: which containers share the GPU with the local model.

The file describes a machine, not an install, so it lives in the per-user
settings folder. It names private things, so it may never sit inside a git
work tree, for the same reason the data directory may not.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from hygienebot.config import (
    ENV_PREFIX,
    ConfigError,
    default_config_dir,
    display_path,
    find_enclosing_repo,
)

GUARD_FILE_NAME = "gpu-guard.toml"
GUARD_FILE_ENV = f"{ENV_PREFIX}GPU_GUARD_FILE"
DEFAULT_MODEL_SERVER = "http://127.0.0.1:11434"

# Docker's own rule for names. It also keeps a name from being read as an option.
CONTAINER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def _http_address(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must be an http or https address")
    if parts.username or parts.password:
        raise ValueError("must not contain a user name or password")
    return value


class SharedContainer(BaseModel):
    """One container that uses the same GPU as the local model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    busy_url: str | None = None
    busy_fields: tuple[str, ...] = ()

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        if not CONTAINER_NAME.fullmatch(value):
            raise ValueError("must be a container name, as `docker ps` shows it")
        return value

    @field_validator("busy_url")
    @classmethod
    def _valid_busy_url(cls, value: str | None) -> str | None:
        return None if value is None else _http_address(value)

    @model_validator(mode="after")
    def _fields_go_with_the_address(self) -> SharedContainer:
        if self.busy_url and not self.busy_fields:
            raise ValueError("busy_fields must name at least one field when busy_url is set")
        if self.busy_fields and not self.busy_url:
            raise ValueError("busy_fields needs busy_url")
        if any(not field.strip() for field in self.busy_fields):
            raise ValueError("busy_fields must not contain an empty name")
        return self


class GuardConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    model_server: str = DEFAULT_MODEL_SERVER
    containers: tuple[SharedContainer, ...] = Field(default=(), alias="container")

    @field_validator("model_server")
    @classmethod
    def _valid_model_server(cls, value: str) -> str:
        return _http_address(value).rstrip("/")

    @model_validator(mode="after")
    def _names_are_unique(self) -> GuardConfig:
        names = [container.name for container in self.containers]
        if len(names) != len(set(names)):
            raise ValueError("each container may be listed only once")
        return self


def guard_file_path(env: Mapping[str, str] | None = None) -> Path:
    """Where the guard file is, or would be."""
    env = os.environ if env is None else env
    raw = env.get(GUARD_FILE_ENV)
    return Path(raw).expanduser() if raw else default_config_dir(env) / GUARD_FILE_NAME


def load_guard_config(env: Mapping[str, str] | None = None) -> GuardConfig | None:
    """Read the guard file. None means this machine has no guard set up.

    Anything short of a clean read is an error, never "no guard": a file that
    exists but cannot be used must stop a local-model run, not wave it through.
    """
    env = os.environ if env is None else env
    path = guard_file_path(env)
    if not path.exists():
        if env.get(GUARD_FILE_ENV):
            raise ConfigError(
                f"{GUARD_FILE_ENV} points to {display_path(path)}, which does not exist."
            )
        return None

    repo = find_enclosing_repo(path.parent)
    if repo is not None:
        raise ConfigError(
            f"The GPU guard file {display_path(path)} is inside the git repository at "
            f"{display_path(repo)}. It names things on this machine, so it must live outside "
            f"any repository."
        )
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(
            f"The GPU guard file {display_path(path)} could not be read: {error}"
        ) from error
    try:
        return GuardConfig.model_validate(raw)
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in item['loc']) or 'file'}: {item['msg']}"
            for item in error.errors()
        )
        raise ConfigError(
            f"The GPU guard file {display_path(path)} is not valid. {problems}"
        ) from error
