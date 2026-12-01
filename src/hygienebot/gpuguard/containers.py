"""Asking Docker about a container, and stopping or starting it.

The guard talks to the `docker` command, not to a library: it is on every
machine that has Docker, and the guard must not add a dependency.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

INSPECT_SECONDS = 20.0
STOP_GRACE_SECONDS = 30
STOP_SECONDS = 90.0
START_SECONDS = 120.0

if sys.platform == "win32":
    # Keeps a console window from flashing up when there is no terminal.
    _CREATION_FLAGS = subprocess.CREATE_NO_WINDOW
else:
    _CREATION_FLAGS = 0


class ContainerState(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"
    MISSING = "missing"
    """Docker is up and has no container by this name."""
    ENGINE_OFF = "engine_off"
    """Docker is not installed or not running, so no container is running."""
    UNKNOWN = "unknown"
    """Docker could not say. Treated as possibly running."""

    @property
    def free(self) -> bool:
        """True when the container is certainly not using the GPU."""
        return self in (ContainerState.STOPPED, ContainerState.MISSING, ContainerState.ENGINE_OFF)


@dataclass(frozen=True)
class ContainerInfo:
    state: ContainerState
    detail: str


class ContainerError(Exception):
    """A container could not be stopped or started. The message is safe to show."""


class ContainerRuntime(Protocol):
    def inspect(self, name: str) -> ContainerInfo: ...

    def stop(self, name: str) -> None:
        """Shut the container down fully, or raise ContainerError."""
        ...

    def start(self, name: str) -> None:
        """Start the container, or raise ContainerError."""
        ...

    def running_names(self) -> list[str] | None:
        """Names of every running container, or None when Docker cannot say."""
        ...


@dataclass(frozen=True)
class CommandResult:
    code: int
    stdout: str
    stderr: str


Runner = Callable[[Sequence[str], float], CommandResult]

# Docker reports all of these as a failed command. Only the wording tells them
# apart, so anything not recognized here counts as "could not say".
_DENIED = ("permission denied", "access is denied", "access denied")
_ENGINE_OFF = (
    "is the docker daemon running",
    "if the daemon is running",
    "cannot connect to the docker daemon",
    "failed to connect to the docker api",
    "error during connect",
)
_NO_SUCH = ("no such container", "no such object")


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:200]
    return "no detail given"


def classify_failure(stderr: str) -> ContainerInfo:
    """Turn the text of a failed `docker` command into a state."""
    text = stderr.lower()
    if any(phrase in text for phrase in _DENIED):
        return ContainerInfo(ContainerState.UNKNOWN, "Docker refused access to this account")
    if any(phrase in text for phrase in _ENGINE_OFF):
        return ContainerInfo(ContainerState.ENGINE_OFF, "Docker is not running")
    if any(phrase in text for phrase in _NO_SUCH):
        return ContainerInfo(ContainerState.MISSING, "no container has this name")
    return ContainerInfo(ContainerState.UNKNOWN, f"Docker answered: {_first_line(stderr)}")


def _find_docker() -> str | None:
    return shutil.which("docker")


def _run_command(args: Sequence[str], timeout: float) -> CommandResult:
    # The arguments are fixed words plus a container name that the guard file
    # has already checked against Docker's own naming rule.
    completed = subprocess.run(  # noqa: S603
        args,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        creationflags=_CREATION_FLAGS,
    )
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)


class DockerCli:
    """The `docker` command line as a ContainerRuntime."""

    def __init__(self, executable: str | None = None, run: Runner | None = None) -> None:
        self._executable = executable
        self._run = run or _run_command

    def _call(self, args: Sequence[str], timeout: float) -> CommandResult | ContainerInfo:
        executable = self._executable or _find_docker()
        if executable is None:
            return ContainerInfo(ContainerState.ENGINE_OFF, "Docker is not installed")
        try:
            return self._run([executable, *args], timeout)
        except FileNotFoundError:
            return ContainerInfo(ContainerState.ENGINE_OFF, "Docker is not installed")
        except subprocess.TimeoutExpired:
            return ContainerInfo(ContainerState.UNKNOWN, "Docker did not answer in time")
        except OSError as error:
            return ContainerInfo(
                ContainerState.UNKNOWN, f"Docker could not be run ({type(error).__name__})"
            )

    def inspect(self, name: str) -> ContainerInfo:
        result = self._call(
            ["container", "inspect", "--format", "{{.State.Status}}", name], INSPECT_SECONDS
        )
        if isinstance(result, ContainerInfo):
            return result
        if result.code != 0:
            return classify_failure(result.stderr)
        status = result.stdout.strip().lower()
        if status == "running":
            return ContainerInfo(ContainerState.RUNNING, "running")
        if status in ("exited", "created", "dead"):
            return ContainerInfo(ContainerState.STOPPED, f"not running ({status})")
        # Paused, restarting or removing: it may still hold the GPU's memory.
        return ContainerInfo(ContainerState.UNKNOWN, f"it is {status or 'in an unreadable state'}")

    def stop(self, name: str) -> None:
        result = self._call(["stop", "-t", str(STOP_GRACE_SECONDS), name], STOP_SECONDS)
        if isinstance(result, ContainerInfo):
            raise ContainerError(result.detail)
        if result.code != 0:
            raise ContainerError(classify_failure(result.stderr).detail)
        after = self.inspect(name)
        if not after.state.free:
            raise ContainerError(f"after the stop command, {after.detail}")

    def start(self, name: str) -> None:
        result = self._call(["start", name], START_SECONDS)
        if isinstance(result, ContainerInfo):
            raise ContainerError(result.detail)
        if result.code != 0:
            raise ContainerError(classify_failure(result.stderr).detail)
        after = self.inspect(name)
        if after.state is not ContainerState.RUNNING:
            raise ContainerError(f"after the start command, {after.detail}")

    def running_names(self) -> list[str] | None:
        result = self._call(["ps", "--format", "{{.Names}}"], INSPECT_SECONDS)
        if isinstance(result, ContainerInfo) or result.code != 0:
            return None
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]
