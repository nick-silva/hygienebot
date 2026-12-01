"""The GPU guard: a local-model run gets the GPU to itself.

A machine with one graphics card cannot hold a local model next to another GPU
workload. The guard knows which containers share the card. Before a run it
stops them fully, unless one is in the middle of a job. After the run it
unloads the model and starts them again.

It keeps one promise above all: the model and a listed container are never
both on the GPU. Whenever something cannot be confirmed, the guard picks the
outcome that keeps that promise. It refuses to start, or it leaves a container
stopped and says so.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from hygienebot.clock import Clock, SystemClock
from hygienebot.config import ENV_PREFIX
from hygienebot.gpuguard.containers import (
    ContainerError,
    ContainerRuntime,
    ContainerState,
    DockerCli,
)
from hygienebot.gpuguard.http import BadReply, NoAnswer, NotListening, get_json
from hygienebot.gpuguard.lock import ClaimLock
from hygienebot.gpuguard.modelserver import ModelServer, ModelServerError, OllamaServer
from hygienebot.gpuguard.settings import CONTAINER_NAME, GuardConfig, SharedContainer

BUSY_SECONDS = 5.0
LOCK_NAME = "gpu-guard.lock"
RECORD_NAME = "gpu-guard.stopped.json"

# Set for the command that `hygienebot gpu run` starts, and for nothing else.
GUARDED_RUN_ENV = f"{ENV_PREFIX}GPU_GUARDED_RUN"

RUN_THROUGH_GUARD = "Run the command through `hygienebot gpu run -- <command>`."
STOP_OR_GUARD = (
    "Stop the container, or run the command through `hygienebot gpu run -- <command>`, "
    "which stops it first and starts it again afterwards."
)


class GpuBusyError(Exception):
    """A local-model run must not start now. `fix` says what to do about it."""

    def __init__(self, message: str, fix: str) -> None:
        super().__init__(message)
        self.fix = fix


class Busy(StrEnum):
    IDLE = "idle"
    BUSY = "busy"
    UNKNOWN = "unknown"
    NOT_CHECKED = "not_checked"


@dataclass(frozen=True)
class BusyReport:
    state: Busy
    detail: str


@dataclass(frozen=True)
class ContainerStatus:
    name: str
    state: ContainerState
    detail: str
    busy: BusyReport | None
    """Set only for a running container."""


@dataclass(frozen=True)
class Blocker:
    """One reason a run cannot start, with what to do about it."""

    message: str
    fix: str


@dataclass
class Claim:
    """The GPU, held for one run."""

    lock: ClaimLock
    restore: tuple[str, ...]
    """Containers to start again afterwards, including any an earlier run left stopped."""
    stopped_now: tuple[str, ...]
    """Containers this run stopped."""


@dataclass(frozen=True)
class Handback:
    """What happened when the GPU was handed back."""

    unloaded: tuple[str, ...]
    started: tuple[str, ...]
    left_stopped: tuple[str, ...]
    problems: tuple[str, ...]


def _has_work(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value > 0
    if isinstance(value, (str, list, dict)):
        return len(value) > 0
    return True


def probe_busy(container: SharedContainer) -> BusyReport:
    """Ask a running container's status address whether it has work in progress."""
    if container.busy_url is None:
        return BusyReport(
            Busy.NOT_CHECKED, "it has no status address, so a job in progress cannot be seen"
        )
    try:
        reply = get_json(container.busy_url, BUSY_SECONDS)
    except (NotListening, NoAnswer):
        return BusyReport(Busy.UNKNOWN, "its status address did not answer")
    except BadReply as error:
        return BusyReport(Busy.UNKNOWN, f"its status address {error}")
    if not isinstance(reply, dict):
        return BusyReport(Busy.UNKNOWN, "its status address did not return a JSON object")
    for field in container.busy_fields:
        if field not in reply:
            return BusyReport(Busy.UNKNOWN, f"its status reply has no field named {field}")
        if _has_work(reply[field]):
            return BusyReport(Busy.BUSY, f"its status field {field} shows work in progress")
    return BusyReport(Busy.IDLE, "its status address reports no work in progress")


def blockers(statuses: Sequence[ContainerStatus]) -> list[Blocker]:
    """Why a run cannot start, given what the containers are doing. Empty means it can."""
    found: list[Blocker] = []
    for status in statuses:
        if status.state is ContainerState.UNKNOWN:
            found.append(
                Blocker(
                    f"Could not tell whether the container {status.name} is running: "
                    f"{status.detail}.",
                    "Check Docker, then try again.",
                )
            )
        elif status.state is ContainerState.RUNNING and status.busy is not None:
            if status.busy.state is Busy.BUSY:
                found.append(
                    Blocker(
                        f"The container {status.name} is in the middle of a job: "
                        f"{status.busy.detail}.",
                        "Wait for it to finish, then try again.",
                    )
                )
            elif status.busy.state is Busy.UNKNOWN:
                found.append(
                    Blocker(
                        f"Could not tell whether the container {status.name} is idle: "
                        f"{status.busy.detail}.",
                        "Check it, or stop it yourself, then try again.",
                    )
                )
    return found


class GpuGuard:
    def __init__(
        self,
        config: GuardConfig,
        state_dir: Path,
        *,
        containers: ContainerRuntime | None = None,
        model_server: ModelServer | None = None,
        probe: Callable[[SharedContainer], BusyReport] = probe_busy,
        clock: Clock | None = None,
    ) -> None:
        self.config = config
        self._containers = containers or DockerCli()
        self._model_server = model_server or OllamaServer(config.model_server)
        self._probe = probe
        self._clock = clock or SystemClock()
        self._lock_path = state_dir / LOCK_NAME
        self._record_path = state_dir / RECORD_NAME

    # --- looking --------------------------------------------------------------

    def survey(self) -> tuple[ContainerStatus, ...]:
        """What every listed container is doing right now. Changes nothing."""
        found: list[ContainerStatus] = []
        for container in self.config.containers:
            info = self._containers.inspect(container.name)
            busy = self._probe(container) if info.state is ContainerState.RUNNING else None
            found.append(ContainerStatus(container.name, info.state, info.detail, busy))
        return tuple(found)

    def ensure_free(self) -> None:
        """Raise unless every listed container is certainly not running.

        This stops nothing. It runs before each call to a local model, so a
        container that starts in the middle of a run is noticed.
        """
        for container in self.config.containers:
            info = self._containers.inspect(container.name)
            if info.state is ContainerState.RUNNING:
                raise GpuBusyError(
                    f"The container {container.name} is running and shares the GPU with "
                    f"the local model.",
                    STOP_OR_GUARD,
                )
            if not info.state.free:
                raise GpuBusyError(
                    f"Could not tell whether the container {container.name} is running: "
                    f"{info.detail}.",
                    "Check Docker, then try again.",
                )

    def ensure_guarded_run(self, env: Mapping[str, str] | None = None) -> None:
        """Raise unless this process is inside `hygienebot gpu run` with the GPU free.

        On a machine with a guard file, a local model is called only this way.
        Every call then sits between a stop and a hand-back, so the model is
        always unloaded before a container comes back.
        """
        env = os.environ if env is None else env
        if env.get(GUARDED_RUN_ENV) != "1":
            raise GpuBusyError(
                "This machine has a GPU guard, and this command is not running inside "
                "a guarded run.",
                RUN_THROUGH_GUARD,
            )
        self.ensure_free()

    def running_names(self) -> list[str] | None:
        return self._containers.running_names()

    def loaded_models(self) -> list[str] | None:
        """Models the local server holds in memory. None means it is not running."""
        return self._model_server.loaded()

    def leftover(self) -> tuple[str, ...]:
        """Containers a run stopped and has not started again."""
        try:
            record = json.loads(self._record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ()
        names = record.get("stopped") if isinstance(record, dict) else None
        if not isinstance(names, list):
            return ()
        return tuple(
            name for name in names if isinstance(name, str) and CONTAINER_NAME.fullmatch(name)
        )

    def in_use(self) -> bool:
        """True while another guarded run holds the GPU."""
        if not self._lock_path.exists():
            return False
        lock = ClaimLock(self._lock_path)
        if lock.acquire():
            lock.release()
            return False
        return True

    # --- taking and handing back ---------------------------------------------

    def claim(self) -> Claim:
        """Take the GPU: stop every listed container that is running and idle.

        Raises GpuBusyError, having changed nothing, when a container is in
        the middle of a job or its state cannot be confirmed.
        """
        lock = ClaimLock(self._lock_path)
        if not lock.acquire():
            raise GpuBusyError(
                "Another guarded run is using the GPU.", "Wait for it to end, then try again."
            )
        try:
            adopted = self.leftover()
            statuses = self.survey()
            blocked = blockers(statuses)
            if blocked:
                raise GpuBusyError(blocked[0].message, f"{blocked[0].fix} Nothing was stopped.")

            to_stop = [s.name for s in statuses if s.state is ContainerState.RUNNING]
            restore = tuple(dict.fromkeys([*adopted, *to_stop]))
            # Written before anything stops, so an interrupted run can be put right.
            self._write_record(restore)

            stopped: list[str] = []
            for name in to_stop:
                try:
                    self._containers.stop(name)
                except ContainerError as error:
                    put_back_failed = self._start_again(stopped)
                    self._write_record(tuple(dict.fromkeys([*adopted, *put_back_failed])))
                    raise GpuBusyError(
                        f"The container {name} did not stop: {error}.",
                        "Stop it yourself, then try again.",
                    ) from error
                stopped.append(name)
            return Claim(lock=lock, restore=restore, stopped_now=tuple(stopped))
        except BaseException:
            lock.release()
            raise

    def release(self, claim: Claim) -> Handback:
        """Hand the GPU back: unload the model, then start what was stopped.

        The order matters. A container is started only once the model server
        confirms it holds nothing, so the two never overlap.
        """
        try:
            try:
                unloaded = tuple(self._model_server.unload_all())
            except ModelServerError as error:
                return Handback(
                    unloaded=(),
                    started=(),
                    left_stopped=claim.restore,
                    problems=(
                        f"The local model could not be unloaded: {error}. Nothing was "
                        f"started, because the model may still be on the GPU.",
                    ),
                )

            started: list[str] = []
            left: list[str] = []
            problems: list[str] = []
            for name in claim.restore:
                info = self._containers.inspect(name)
                if info.state is ContainerState.RUNNING:
                    continue
                if info.state is ContainerState.MISSING:
                    problems.append(
                        f"The container {name} no longer exists, so it was not started."
                    )
                    continue
                try:
                    self._containers.start(name)
                except ContainerError as error:
                    problems.append(f"The container {name} did not start: {error}.")
                    left.append(name)
                else:
                    started.append(name)
            self._write_record(tuple(left))
            return Handback(
                unloaded=unloaded,
                started=tuple(started),
                left_stopped=tuple(left),
                problems=tuple(problems),
            )
        finally:
            claim.lock.release()

    def recover(self) -> Handback:
        """Finish what an interrupted run left undone."""
        lock = ClaimLock(self._lock_path)
        if not lock.acquire():
            raise GpuBusyError(
                "A guarded run is using the GPU right now.",
                "Wait for it to end. It hands the GPU back by itself.",
            )
        return self.release(Claim(lock=lock, restore=self.leftover(), stopped_now=()))

    # --- internals ------------------------------------------------------------

    def _start_again(self, names: Sequence[str]) -> list[str]:
        """Start containers a failed claim had already stopped. Returns those that did not."""
        failed: list[str] = []
        for name in names:
            try:
                self._containers.start(name)
            except ContainerError:
                failed.append(name)
        return failed

    def _write_record(self, stopped: tuple[str, ...]) -> None:
        if not stopped:
            self._record_path.unlink(missing_ok=True)
            return
        self._record_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "stopped": list(stopped),
            "since": self._clock.now().isoformat(),
            "pid": os.getpid(),
        }
        draft = self._record_path.with_suffix(".tmp")
        draft.write_text(json.dumps(record), encoding="utf-8")
        draft.replace(self._record_path)
