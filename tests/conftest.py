from __future__ import annotations

import logging
import os
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hygienebot.clock import FixedClock
from hygienebot.config import Settings
from hygienebot.demo import open_demo_runtime
from hygienebot.redaction import REDACTOR
from hygienebot.runtime import Runtime


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _clean_redactor() -> Iterator[None]:
    """Secrets registered by one test must not leak into the next."""
    REDACTOR.clear()
    yield
    REDACTOR.clear()


@pytest.fixture(autouse=True)
def _restore_process_wide_logging() -> Iterator[None]:
    """The command line reconfigures logging and error hooks. Undo that after each test."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    alembic_level = logging.getLogger("alembic").level
    http_level = logging.getLogger("httpx2").level
    hook, thread_hook = sys.excepthook, threading.excepthook
    yield
    logging.captureWarnings(False)
    root.handlers[:] = handlers
    root.setLevel(level)
    logging.getLogger("alembic").setLevel(alembic_level)
    logging.getLogger("httpx2").setLevel(http_level)
    sys.excepthook = hook
    threading.excepthook = thread_hook


@pytest.fixture(autouse=True)
def _no_machine_settings(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tests never read this machine's settings or data folders, and never run Docker.

    A developer's real GPU guard file names real containers. A test that found
    it could stop them.
    """
    empty = tmp_path_factory.getbasetemp() / "no-machine-settings"
    for name in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.setenv(name, str(empty))
    # The variables above are not enough: code that is handed its own environment
    # mapping falls back to the real home folder when the mapping lacks them. So
    # the guard file's default place is pinned as well. Only a test that names a
    # file of its own, through HYGIENEBOT_GPU_GUARD_FILE, reads a guard file.
    monkeypatch.setattr(
        "hygienebot.gpuguard.settings.default_config_dir",
        lambda _env=None: empty / "hygienebot",
    )
    # Nor do settings from the developer's shell, such as a real model connection.
    for name in [name for name in os.environ if name.startswith("HYGIENEBOT_")]:
        monkeypatch.delenv(name)

    def no_docker(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a test tried to run the real docker command")

    monkeypatch.setattr("hygienebot.gpuguard.containers._run_command", no_docker)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(datetime(2026, 1, 5, 9, 0, tzinfo=UTC))


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data")


@pytest.fixture
def demo_runtime(settings: Settings, clock: FixedClock) -> Iterator[Runtime]:
    runtime = open_demo_runtime(settings, clock=clock)
    try:
        yield runtime
    finally:
        runtime.close()
