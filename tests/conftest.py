from __future__ import annotations

import logging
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
    hook, thread_hook = sys.excepthook, threading.excepthook
    yield
    logging.captureWarnings(False)
    root.handlers[:] = handlers
    root.setLevel(level)
    logging.getLogger("alembic").setLevel(alembic_level)
    sys.excepthook = hook
    threading.excepthook = thread_hook


@pytest.fixture(autouse=True)
def _no_machine_settings(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tests never read this machine's settings folder, and never run Docker.

    A developer's real GPU guard file names real containers. A test that found
    it could stop them.
    """
    empty = tmp_path_factory.getbasetemp() / "no-machine-settings"
    monkeypatch.setenv("APPDATA", str(empty))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(empty))
    monkeypatch.delenv("HYGIENEBOT_GPU_GUARD_FILE", raising=False)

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
