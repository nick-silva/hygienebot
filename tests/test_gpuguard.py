"""The GPU guard: a local model and a listed container are never on the GPU together."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.error
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hygienebot import cli
from hygienebot.clock import FixedClock
from hygienebot.config import ConfigError, default_config_dir
from hygienebot.gpuguard import (
    GUARD_FILE_ENV,
    GUARDED_RUN_ENV,
    Busy,
    BusyReport,
    GpuBusyError,
    GpuGuard,
    GuardConfig,
    Handback,
    ModelServerError,
    SharedContainer,
    guard_file_path,
    load_guard_config,
)
from hygienebot.gpuguard import http as guard_http
from hygienebot.gpuguard.containers import (
    CommandResult,
    ContainerError,
    ContainerInfo,
    ContainerState,
    DockerCli,
    classify_failure,
)
from hygienebot.gpuguard.guard import RECORD_NAME, probe_busy
from hygienebot.gpuguard.http import BadReply, NoAnswer, NotListening, get_json
from hygienebot.gpuguard.lock import ClaimLock
from hygienebot.gpuguard.modelserver import OllamaServer
from tests.webstub import answering, closed_address, serving

RUNNING = ContainerState.RUNNING
STOPPED = ContainerState.STOPPED
MISSING = ContainerState.MISSING
ENGINE_OFF = ContainerState.ENGINE_OFF
UNKNOWN = ContainerState.UNKNOWN

STUDIO = "image-studio"
UPSCALER = "upscaler"
MODEL = "demo-model"

IDLE = BusyReport(Busy.IDLE, "its status address reports no work in progress")
WORKING = BusyReport(Busy.BUSY, "its status field running shows work in progress")
UNCLEAR = BusyReport(Busy.UNKNOWN, "its status address did not answer")

# What Docker really prints. The first is Docker Desktop on Windows with the
# engine stopped, the second Linux with the service stopped.
ENGINE_OFF_WINDOWS = (
    "failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine; "
    "check if the path is correct and if the daemon is running: open "
    "//./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified."
)
ENGINE_OFF_LINUX = (
    "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. "
    "Is the docker daemon running?"
)
DENIED_LINUX = (
    "permission denied while trying to connect to the Docker daemon socket at "
    "unix:///var/run/docker.sock"
)
DENIED_WINDOWS = (
    "error during connect: this error may indicate that the docker daemon is not running: "
    "open //./pipe/docker_engine: Access is denied."
)
NO_SUCH = "Error response from daemon: No such container: image-studio"

GOOD_FILE = """
model_server = "http://127.0.0.1:11434/"

[[container]]
name = "image-studio"
busy_url = "http://127.0.0.1:9000/queue"
busy_fields = ["running", "pending"]

[[container]]
name = "upscaler"
"""


# --- stand-ins ----------------------------------------------------------------


class FakeContainers:
    def __init__(self, states: dict[str, ContainerState], log: list[str]) -> None:
        self.states = states
        self.log = log
        self.fail_stop: set[str] = set()
        self.fail_start: set[str] = set()
        self.on_stop: Callable[[str], None] | None = None

    def inspect(self, name: str) -> ContainerInfo:
        state = self.states.get(name, MISSING)
        return ContainerInfo(state, f"it is {state.value}")

    def stop(self, name: str) -> None:
        self.log.append(f"stop {name}")
        if self.on_stop is not None:
            self.on_stop(name)
        if name in self.fail_stop:
            raise ContainerError("it ignored the stop signal")
        self.states[name] = STOPPED

    def start(self, name: str) -> None:
        self.log.append(f"start {name}")
        if name in self.fail_start:
            raise ContainerError("it exited at once")
        self.states[name] = RUNNING

    def running_names(self) -> list[str] | None:
        return [name for name, state in self.states.items() if state is RUNNING]


class FakeModelServer:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.models = [MODEL]
        self.stuck = False
        self.on_unload: Callable[[], None] | None = None

    def loaded(self) -> list[str] | None:
        return list(self.models)

    def unload_all(self) -> list[str]:
        self.log.append("unload")
        if self.on_unload is not None:
            self.on_unload()
        if self.stuck:
            raise ModelServerError(f"still in memory after unloading: {MODEL}")
        names, self.models = self.models, []
        return names


class World:
    """One machine: its containers, its model server, and guards over both."""

    def __init__(self, tmp_path: Path, states: dict[str, ContainerState]) -> None:
        self.log: list[str] = []
        self.containers = FakeContainers(dict(states), self.log)
        self.server = FakeModelServer(self.log)
        self.busy: dict[str, BusyReport] = {}
        self.state_dir = tmp_path / "settings"
        self.config = GuardConfig(containers=tuple(SharedContainer(name=name) for name in states))
        self.clock = FixedClock(datetime(2026, 1, 5, 9, 0, tzinfo=UTC))

    def guard(self) -> GpuGuard:
        """A guard, as each new process would build one."""
        return GpuGuard(
            self.config,
            self.state_dir,
            containers=self.containers,
            model_server=self.server,
            probe=lambda container: self.busy.get(container.name, IDLE),
            clock=self.clock,
        )

    @property
    def record(self) -> Path:
        return self.state_dir / RECORD_NAME


def refuse_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every status call fail the way a closed port does, without the wait."""

    def refused(*_args: object, **_kwargs: object) -> object:
        raise urllib.error.URLError(ConnectionRefusedError())

    monkeypatch.setattr(guard_http._OPENER, "open", refused)


class FakeOllama:
    """Just enough of the model server: what is loaded, and unloading it."""

    def __init__(self, models: Sequence[str], *, lets_go: bool = True) -> None:
        self.models = list(models)
        self.lets_go = lets_go
        self.posts: list[object] = []

    def __call__(self, method: str, path: str, body: bytes) -> tuple[int, bytes]:
        if (method, path) == ("GET", "/api/ps"):
            listing = [{"name": name, "model": name, "size_vram": 1} for name in self.models]
            return 200, json.dumps({"models": listing}).encode()
        if (method, path) == ("POST", "/api/generate"):
            payload = json.loads(body)
            self.posts.append(payload)
            if self.lets_go and payload["model"] in self.models:
                self.models.remove(payload["model"])
            reply = {"model": payload["model"], "response": "", "done_reason": "unload"}
            return 200, json.dumps(reply).encode()
        return 404, b"{}"


# --- the guard file -----------------------------------------------------------


def guard_file(folder: Path, text: str) -> dict[str, str]:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "gpu-guard.toml"
    path.write_text(text, encoding="utf-8")
    return {GUARD_FILE_ENV: str(path)}


def test_the_guard_file_is_read(tmp_path: Path) -> None:
    config = load_guard_config(guard_file(tmp_path, GOOD_FILE))
    assert config is not None
    assert config.model_server == "http://127.0.0.1:11434"
    assert [container.name for container in config.containers] == [STUDIO, UPSCALER]
    assert config.containers[0].busy_fields == ("running", "pending")
    assert config.containers[1].busy_url is None


def test_an_empty_file_is_a_guard_with_nothing_to_stop(tmp_path: Path) -> None:
    config = load_guard_config(guard_file(tmp_path, ""))
    assert config == GuardConfig()
    assert config.containers == ()


def test_no_file_means_no_guard() -> None:
    assert guard_file_path({}).name == "gpu-guard.toml"
    assert not guard_file_path({}).exists()
    assert load_guard_config({}) is None


def test_the_guard_file_sits_in_the_settings_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Undo the pin from conftest for this one test. The mapping below names a
    # temporary folder for every platform, so the real home folder is not used.
    monkeypatch.setattr("hygienebot.gpuguard.settings.default_config_dir", default_config_dir)
    env = {"APPDATA": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path)}
    assert guard_file_path(env) == tmp_path / "hygienebot" / "gpu-guard.toml"
    assert load_guard_config(env) is None


def test_tests_cannot_see_this_machines_guard_file() -> None:
    """A mapping with no folders in it must lead to the empty test folder, not to home."""
    env: dict[str, str]
    for env in ({}, {"PATH": "x"}):
        assert "no-machine-settings" in guard_file_path(env).parts
        assert load_guard_config(env) is None


def test_a_named_file_that_is_missing_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="does not exist"):
        load_guard_config({GUARD_FILE_ENV: str(tmp_path / "nowhere.toml")})


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ('[[container]]\nname = "-rm"\n', "container name"),
        ('[[container]]\nname = "two words"\n', "container name"),
        ('[[container]]\nname = "a"\nbusy_url = "http://127.0.0.1:9000/q"\n', "busy_fields"),
        ('[[container]]\nname = "a"\nbusy_fields = ["running"]\n', "needs busy_url"),
        (
            '[[container]]\nname = "a"\nbusy_url = "file:///etc/hosts"\nbusy_fields = ["x"]\n',
            "http or https",
        ),
        ('[[container]]\nname = "a"\n\n[[container]]\nname = "a"\n', "only once"),
        ('model_server = "ftp://127.0.0.1"\n', "http or https"),
        ('[[container]]\nname = "a"\nforce = true\n', "Extra inputs"),
        ('[[container]\nname = "a"\n', "could not be read"),
    ],
)
def test_a_bad_file_is_an_error_not_a_missing_guard(
    tmp_path: Path, text: str, problem: str
) -> None:
    with pytest.raises(ConfigError, match=problem):
        load_guard_config(guard_file(tmp_path, text))


def test_an_address_may_not_carry_a_login(tmp_path: Path) -> None:
    address = "http://{}@127.0.0.1:9000/q".format("someone:something")
    text = f'[[container]]\nname = "a"\nbusy_url = "{address}"\nbusy_fields = ["x"]\n'
    with pytest.raises(ConfigError, match="user name"):
        load_guard_config(guard_file(tmp_path, text))


def test_a_guard_file_inside_a_repository_is_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    with pytest.raises(ConfigError, match="inside the git repository"):
        load_guard_config(guard_file(repo / "settings", '[[container]]\nname = "a"\n'))


def test_the_settings_folder_is_separate_from_the_data_folder(tmp_path: Path) -> None:
    home = Path.home()
    assert default_config_dir({"APPDATA": str(tmp_path)}, "win32") == tmp_path / "hygienebot"
    assert default_config_dir({}, "win32") == home / "AppData" / "Roaming" / "hygienebot"
    assert default_config_dir({"XDG_CONFIG_HOME": str(tmp_path)}, "linux") == (
        tmp_path / "hygienebot"
    )
    assert default_config_dir({}, "linux") == home / ".config" / "hygienebot"
    assert default_config_dir({}, "darwin") == home / ".config" / "hygienebot"


# --- docker -------------------------------------------------------------------


class ScriptedDocker:
    """Answers `docker` commands from a script, and records what was asked."""

    def __init__(self, answers: dict[str, CommandResult | Exception]) -> None:
        self.answers = answers
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str], timeout: float) -> CommandResult:
        assert timeout > 0
        self.calls.append(list(args[1:]))
        answer = self.answers[args[1]]
        if isinstance(answer, Exception):
            raise answer
        return answer


def docker(answers: dict[str, CommandResult | Exception]) -> DockerCli:
    return DockerCli(executable="docker", run=ScriptedDocker(answers))


def ok(stdout: str = "") -> CommandResult:
    return CommandResult(0, stdout, "")


def failed(stderr: str) -> CommandResult:
    return CommandResult(1, "", stderr)


@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("running", RUNNING),
        ("exited", STOPPED),
        ("created", STOPPED),
        ("dead", STOPPED),
        ("paused", UNKNOWN),
        ("restarting", UNKNOWN),
        ("", UNKNOWN),
    ],
)
def test_docker_status_words(status: str, state: ContainerState) -> None:
    assert docker({"container": ok(f"{status}\n")}).inspect(STUDIO).state is state


@pytest.mark.parametrize(
    ("stderr", "state"),
    [
        (ENGINE_OFF_WINDOWS, ENGINE_OFF),
        (ENGINE_OFF_LINUX, ENGINE_OFF),
        (DENIED_LINUX, UNKNOWN),
        (DENIED_WINDOWS, UNKNOWN),
        (NO_SUCH, MISSING),
        ("something nobody has seen before", UNKNOWN),
        ("", UNKNOWN),
    ],
)
def test_docker_failures_are_told_apart(stderr: str, state: ContainerState) -> None:
    assert classify_failure(stderr).state is state
    assert docker({"container": failed(stderr)}).inspect(STUDIO).state is state


def test_only_a_certain_answer_counts_as_free() -> None:
    assert {state for state in ContainerState if state.free} == {STOPPED, MISSING, ENGINE_OFF}


def test_no_docker_means_nothing_is_running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hygienebot.gpuguard.containers._find_docker", lambda: None)
    info = DockerCli().inspect(STUDIO)
    assert info.state is ENGINE_OFF
    assert "not installed" in info.detail


def test_a_docker_that_hangs_or_cannot_run_is_unknown() -> None:
    hangs = docker({"container": subprocess.TimeoutExpired("docker", 20)})
    assert hangs.inspect(STUDIO).state is UNKNOWN
    broken = docker({"container": PermissionError()})
    assert broken.inspect(STUDIO).state is UNKNOWN


def test_stop_is_a_full_shutdown_and_is_confirmed() -> None:
    script = ScriptedDocker({"stop": ok(STUDIO), "container": ok("exited")})
    DockerCli("docker", script).stop(STUDIO)
    assert script.calls == [
        ["stop", "-t", "30", STUDIO],
        ["container", "inspect", "--format", "{{.State.Status}}", STUDIO],
    ]


def test_a_stop_that_does_not_take_is_an_error() -> None:
    with pytest.raises(ContainerError, match="after the stop command"):
        docker({"stop": ok(STUDIO), "container": ok("running")}).stop(STUDIO)
    with pytest.raises(ContainerError, match="cannot stop"):
        docker({"stop": failed("Error response from daemon: cannot stop it")}).stop(STUDIO)
    with pytest.raises(ContainerError, match="did not answer in time"):
        docker({"stop": subprocess.TimeoutExpired("docker", 90)}).stop(STUDIO)


def test_start_is_confirmed() -> None:
    script = ScriptedDocker({"start": ok(STUDIO), "container": ok("running")})
    DockerCli("docker", script).start(STUDIO)
    assert script.calls[0] == ["start", STUDIO]
    with pytest.raises(ContainerError, match="after the start command"):
        docker({"start": ok(STUDIO), "container": ok("exited")}).start(STUDIO)
    with pytest.raises(ContainerError, match="Docker is not running"):
        docker({"start": failed(ENGINE_OFF_LINUX)}).start(STUDIO)


def test_running_names() -> None:
    assert docker({"ps": ok("one\ntwo\n\n")}).running_names() == ["one", "two"]
    assert docker({"ps": failed(ENGINE_OFF_LINUX)}).running_names() is None


# --- status addresses ---------------------------------------------------------


def container_at(url: str) -> SharedContainer:
    return SharedContainer(name=STUDIO, busy_url=f"{url}/queue", busy_fields=("running", "pending"))


@pytest.mark.parametrize(
    ("reply", "state"),
    [
        ({"running": [], "pending": []}, Busy.IDLE),
        ({"running": [["job"]], "pending": []}, Busy.BUSY),
        ({"running": [], "pending": [1, 2]}, Busy.BUSY),
        ({"running": 0, "pending": 0}, Busy.IDLE),
        ({"running": 2, "pending": 0}, Busy.BUSY),
        ({"running": False, "pending": None}, Busy.IDLE),
        ({"running": True, "pending": None}, Busy.BUSY),
        ({"running": "", "pending": {}}, Busy.IDLE),
        ({"running": []}, Busy.UNKNOWN),
        ([1, 2, 3], Busy.UNKNOWN),
    ],
)
def test_the_busy_check_reads_the_named_fields(reply: object, state: Busy) -> None:
    with serving(answering(reply)) as url:
        assert probe_busy(container_at(url)).state is state


def test_a_status_address_that_fails_is_unknown_never_idle() -> None:
    with serving(answering({}, status=500)) as url:
        assert probe_busy(container_at(url)).state is Busy.UNKNOWN
    with serving(lambda _method, _path, _body: (200, b"<html>")) as url:
        assert probe_busy(container_at(url)).state is Busy.UNKNOWN


def test_a_status_address_where_nothing_listens_is_unknown() -> None:
    # The one test that really connects to a closed port, which is slow on Windows.
    address = closed_address()
    with pytest.raises(NotListening):
        get_json(address, 10)
    assert probe_busy(container_at(address)).state is Busy.UNKNOWN


def test_a_container_without_a_status_address_is_not_checked() -> None:
    assert probe_busy(SharedContainer(name=STUDIO)).state is Busy.NOT_CHECKED


def test_slow_and_broken_replies_are_told_apart() -> None:
    release = threading.Event()

    def slow(_method: str, _path: str, _body: bytes) -> tuple[int, bytes]:
        release.wait(5)
        return 200, b"{}"

    with serving(slow) as url:
        try:
            with pytest.raises(NoAnswer):
                get_json(url, 0.2)
        finally:
            release.set()
    with serving(lambda _method, _path, _body: (200, b"not json")) as url, pytest.raises(BadReply):
        get_json(url, 5)


# --- the model server ---------------------------------------------------------


def test_the_model_server_lists_what_it_holds() -> None:
    with serving(FakeOllama([MODEL, "other"])) as url:
        assert OllamaServer(url).loaded() == [MODEL, "other"]
    with serving(FakeOllama([])) as url:
        assert OllamaServer(url + "/").loaded() == []


def test_unloading_asks_for_each_model_and_waits_until_it_is_gone() -> None:
    fake = FakeOllama([MODEL, "other"])
    with serving(fake) as url:
        assert OllamaServer(url).unload_all() == [MODEL, "other"]
    assert fake.posts == [
        {"model": MODEL, "keep_alive": 0},
        {"model": "other", "keep_alive": 0},
    ]
    assert fake.models == []


def test_a_model_that_stays_in_memory_is_an_error() -> None:
    fake = FakeOllama([MODEL], lets_go=False)
    server_naps: list[float] = []
    with serving(fake) as url:
        server = OllamaServer(url, settle_seconds=0, sleep=server_naps.append)
        with pytest.raises(ModelServerError, match="still in memory"):
            server.unload_all()


def test_a_model_server_that_is_not_running_holds_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refuse_connections(monkeypatch)
    server = OllamaServer("http://127.0.0.1:11434")
    assert server.loaded() is None
    assert server.unload_all() == []


def test_a_model_server_that_answers_badly_is_an_error() -> None:
    for reply in ({"models": "?"}, {"models": [{"nom": MODEL}]}, [MODEL]):
        with serving(answering(reply)) as url, pytest.raises(ModelServerError, match="unreadable"):
            OllamaServer(url).loaded()
    with serving(answering({}, status=503)) as url, pytest.raises(ModelServerError, match="503"):
        OllamaServer(url).loaded()


def test_a_model_server_that_hangs_is_an_error_not_an_empty_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def hangs(*_args: object, **_kwargs: object) -> object:
        raise TimeoutError

    monkeypatch.setattr(guard_http._OPENER, "open", hangs)
    with pytest.raises(ModelServerError, match="did not answer"):
        OllamaServer("http://127.0.0.1:11434").loaded()


# --- taking the GPU and handing it back -----------------------------------------


def test_a_run_stops_what_is_running_and_puts_it_back(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: RUNNING, UPSCALER: STOPPED})
    guard = world.guard()

    claim = guard.claim()
    assert claim.stopped_now == (STUDIO,)
    assert world.containers.states == {STUDIO: STOPPED, UPSCALER: STOPPED}
    assert guard.leftover() == (STUDIO,)

    handback = guard.release(claim)
    assert handback == Handback(unloaded=(MODEL,), started=(STUDIO,), left_stopped=(), problems=())
    # The model lets go before the container comes back, and a container that
    # was not running to begin with is never started.
    assert world.log == [f"stop {STUDIO}", "unload", f"start {STUDIO}"]
    assert world.containers.states == {STUDIO: RUNNING, UPSCALER: STOPPED}
    assert not world.record.exists()


def test_the_record_is_written_before_anything_stops(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: RUNNING})
    seen: list[bool] = []
    world.containers.on_stop = lambda _name: seen.append(world.record.exists())
    guard = world.guard()
    guard.release(guard.claim())
    assert seen == [True]


@pytest.mark.parametrize("report", [WORKING, UNCLEAR])
def test_a_busy_or_unreadable_container_refuses_the_run_and_stops_nothing(
    tmp_path: Path, report: BusyReport
) -> None:
    world = World(tmp_path, {UPSCALER: RUNNING, STUDIO: RUNNING})
    world.busy[STUDIO] = report
    with pytest.raises(GpuBusyError) as caught:
        world.guard().claim()
    assert STUDIO in str(caught.value)
    assert "Nothing was stopped" in caught.value.fix
    assert world.log == []
    assert not world.record.exists()

    # The refusal let go of the lock, so the run works once the container is idle.
    world.busy.clear()
    guard = world.guard()
    assert guard.release(guard.claim()).started == (UPSCALER, STUDIO)


def test_a_container_docker_cannot_describe_refuses_the_run(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: UNKNOWN})
    with pytest.raises(GpuBusyError, match="Could not tell"):
        world.guard().claim()
    assert world.log == []


@pytest.mark.parametrize("state", [STOPPED, MISSING, ENGINE_OFF])
def test_nothing_running_means_nothing_to_stop_or_start(
    tmp_path: Path, state: ContainerState
) -> None:
    world = World(tmp_path, {STUDIO: state})
    guard = world.guard()
    claim = guard.claim()
    assert claim.stopped_now == ()
    assert claim.restore == ()
    handback = guard.release(claim)
    assert handback.started == ()
    assert handback.unloaded == (MODEL,)
    assert world.log == ["unload"]


def test_only_one_guarded_run_at_a_time(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: RUNNING})
    first, second = world.guard(), world.guard()
    assert not second.in_use()
    claim = first.claim()
    assert second.in_use()
    with pytest.raises(GpuBusyError, match="Another guarded run"):
        second.claim()
    with pytest.raises(GpuBusyError, match="right now"):
        second.recover()
    first.release(claim)
    assert not second.in_use()


def test_a_container_that_will_not_stop_undoes_the_claim(tmp_path: Path) -> None:
    world = World(tmp_path, {UPSCALER: RUNNING, STUDIO: RUNNING})
    world.containers.fail_stop.add(STUDIO)
    with pytest.raises(GpuBusyError, match="did not stop"):
        world.guard().claim()
    assert world.log == [f"stop {UPSCALER}", f"stop {STUDIO}", f"start {UPSCALER}"]
    assert world.containers.states[UPSCALER] is RUNNING
    assert not world.record.exists()
    assert not world.guard().in_use()


def test_a_model_that_stays_loaded_keeps_the_containers_stopped(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: RUNNING})
    guard = world.guard()
    claim = guard.claim()
    world.server.stuck = True

    handback = guard.release(claim)
    assert handback.started == ()
    assert handback.left_stopped == (STUDIO,)
    assert "could not be unloaded" in handback.problems[0]
    assert world.containers.states[STUDIO] is STOPPED
    assert f"start {STUDIO}" not in world.log

    # Once the model lets go, `gpu release` finishes the job.
    world.server.stuck = False
    again = world.guard().recover()
    assert again.started == (STUDIO,)
    assert again.problems == ()
    assert not world.record.exists()


def test_an_interrupted_run_is_put_right_by_the_next_one(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: RUNNING})
    killed = world.guard().claim()
    killed.lock.release()  # The process died: its lock goes, its record stays.
    assert world.guard().leftover() == (STUDIO,)

    guard = world.guard()
    claim = guard.claim()
    assert claim.stopped_now == ()
    assert claim.restore == (STUDIO,)
    assert guard.release(claim).started == (STUDIO,)
    assert not world.record.exists()


def test_a_container_that_will_not_start_is_reported_and_remembered(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: RUNNING, UPSCALER: RUNNING})
    guard = world.guard()
    claim = guard.claim()
    world.containers.fail_start.add(STUDIO)

    handback = guard.release(claim)
    assert handback.started == (UPSCALER,)
    assert handback.left_stopped == (STUDIO,)
    assert "did not start" in handback.problems[0]
    assert world.guard().leftover() == (STUDIO,)


def test_a_container_removed_during_the_run_is_reported_and_forgotten(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: RUNNING})
    guard = world.guard()
    claim = guard.claim()
    del world.containers.states[STUDIO]

    handback = guard.release(claim)
    assert handback.started == ()
    assert "no longer exists" in handback.problems[0]
    assert not world.record.exists()


def test_a_container_someone_started_meanwhile_is_left_alone(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: RUNNING})
    guard = world.guard()
    claim = guard.claim()
    world.containers.states[STUDIO] = RUNNING

    handback = guard.release(claim)
    assert handback.started == ()
    assert handback.problems == ()
    assert f"start {STUDIO}" not in world.log
    assert not world.record.exists()


def test_the_check_before_each_model_call(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: STOPPED, UPSCALER: MISSING})
    world.guard().ensure_free()

    world.containers.states[STUDIO] = RUNNING
    with pytest.raises(GpuBusyError, match="is running and shares the GPU") as caught:
        world.guard().ensure_free()
    assert "hygienebot gpu run" in caught.value.fix

    world.containers.states[STUDIO] = UNKNOWN
    with pytest.raises(GpuBusyError, match="Could not tell"):
        world.guard().ensure_free()
    assert world.log == []  # Checking never stops anything.


def test_a_damaged_record_is_ignored(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: STOPPED})
    world.state_dir.mkdir()
    world.record.write_text("{not json", encoding="utf-8")
    assert world.guard().leftover() == ()
    world.record.write_text(json.dumps({"stopped": ["kept", "--rm", 7]}), encoding="utf-8")
    assert world.guard().leftover() == ("kept",)
    world.record.write_text(json.dumps(["kept"]), encoding="utf-8")
    assert world.guard().leftover() == ()


# --- the lock -----------------------------------------------------------------


def test_the_lock_is_exclusive_and_can_be_taken_again(tmp_path: Path) -> None:
    path = tmp_path / "new-folder" / "guard.lock"
    one, two = ClaimLock(path), ClaimLock(path)
    assert one.acquire()
    assert not two.acquire()
    one.release()
    assert two.acquire()
    two.release()
    one.release()  # Releasing twice is harmless.


HOLD_THE_LOCK = """
import sys
from pathlib import Path
from hygienebot.gpuguard.lock import ClaimLock

lock = ClaimLock(Path(sys.argv[1]))
assert lock.acquire()
print("held", flush=True)
sys.stdin.readline()
"""


def test_the_lock_holds_across_processes_and_dies_with_its_owner(tmp_path: Path) -> None:
    path = tmp_path / "guard.lock"
    owner = subprocess.Popen(  # noqa: S603 - this interpreter, running the lines above
        [sys.executable, "-c", HOLD_THE_LOCK, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert owner.stdout is not None
        assert owner.stdout.readline().strip() == "held"
        assert not ClaimLock(path).acquire()
    finally:
        owner.kill()
        owner.communicate()

    # The owner was killed without releasing anything, and the lock went with it.
    lock = ClaimLock(path)
    assert lock.acquire()
    lock.release()


# --- the command line ---------------------------------------------------------


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """A machine with a guard, wired into the command line."""
    world = World(tmp_path, {STUDIO: RUNNING})
    monkeypatch.setattr(cli, "open_guard", lambda: (world.guard(), tmp_path / "gpu-guard.toml"))
    return world


def python(*lines: str) -> list[str]:
    return [sys.executable, "-c", "\n".join(lines)]


def touch(marker: Path) -> list[str]:
    return [
        *python("import pathlib, sys", "pathlib.Path(sys.argv[1]).write_text('ran')"),
        str(marker),
    ]


def test_status_without_a_guard_file(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["gpu", "status"]) == 0
    assert "No GPU guard is set up" in capsys.readouterr().out


def test_run_refuses_without_a_guard_file(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["gpu", "run", "--", *python("pass")]) == 2
    assert "needs one" in capsys.readouterr().err


def test_release_without_a_guard_file(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["gpu", "release"]) == 0
    assert "nothing to hand back" in capsys.readouterr().out


def test_run_needs_a_command(machine: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["gpu", "run"]) == 2
    assert cli.main(["gpu", "run", "--"]) == 2
    assert "give the command" in capsys.readouterr().err
    assert machine.log == []


def test_run_wraps_the_command(
    machine: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = tmp_path / "ran.txt"
    ran_yet: list[bool] = []
    machine.containers.on_stop = lambda _name: ran_yet.append(marker.exists())
    machine.server.on_unload = lambda: ran_yet.append(marker.exists())

    assert cli.main(["gpu", "run", "--", *touch(marker)]) == 0

    # Stopped before the command ran, handed back after it finished.
    assert ran_yet == [False, True]
    assert machine.log == [f"stop {STUDIO}", "unload", f"start {STUDIO}"]
    out = capsys.readouterr().out
    assert f"stopped {STUDIO}" in out
    assert f"unloaded {MODEL}; started {STUDIO}" in out


def test_run_passes_the_exit_code_on_and_still_hands_back(machine: World) -> None:
    assert cli.main(["gpu", "run", "--", *python("raise SystemExit(7)")]) == 7
    assert machine.log == [f"stop {STUDIO}", "unload", f"start {STUDIO}"]


def test_run_does_not_start_the_command_while_the_gpu_is_busy(
    machine: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = tmp_path / "ran.txt"
    machine.busy[STUDIO] = WORKING
    assert cli.main(["gpu", "run", "--", *touch(marker)]) == 3
    assert not marker.exists()
    assert machine.log == []
    err = capsys.readouterr().err
    assert "in the middle of a job" in err
    assert "Nothing was stopped" in err


def test_run_stops_nothing_for_a_command_that_does_not_exist(
    machine: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["gpu", "run", "--", "no-such-command-anywhere"]) == 127
    assert machine.log == []
    assert "was not found" in capsys.readouterr().err


def test_run_says_so_when_it_cannot_hand_back(
    machine: World, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.server.stuck = True
    assert cli.main(["gpu", "run", "--", *python("pass")]) == 4
    err = capsys.readouterr().err
    assert "could not be unloaded" in err
    assert f"left stopped: {STUDIO}" in err
    assert machine.containers.states[STUDIO] is STOPPED

    # The command's own failure is reported ahead of the hand-back problem.
    assert cli.main(["gpu", "run", "--", *python("raise SystemExit(5)")]) == 5

    machine.server.stuck = False
    assert cli.main(["gpu", "release"]) == 0
    assert machine.containers.states[STUDIO] is RUNNING
    assert f"started {STUDIO}" in capsys.readouterr().out


def test_release_waits_for_a_run_in_progress(
    machine: World, capsys: pytest.CaptureFixture[str]
) -> None:
    guard = machine.guard()
    claim = guard.claim()
    try:
        assert cli.main(["gpu", "release"]) == 3
        assert "right now" in capsys.readouterr().err
    finally:
        guard.release(claim)


def test_status_reports_and_changes_nothing(
    machine: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["gpu", "status"]) == 0
    out = capsys.readouterr().out
    assert f"[RUNNING] {STUDIO}" in out
    assert f"with {MODEL} in memory" in out
    assert f"It will stop {STUDIO} first" in out

    machine.busy[STUDIO] = WORKING
    assert cli.main(["gpu", "status"]) == 1
    out = capsys.readouterr().out
    assert "cannot start now" in out
    assert "Wait for it to finish" in out
    assert machine.log == []


def test_status_helps_with_a_misspelled_name(
    machine: World, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.containers.states.clear()
    machine.containers.states["image-studio-1"] = RUNNING
    assert cli.main(["gpu", "status"]) == 0
    out = capsys.readouterr().out
    assert f"[MISSING] {STUDIO}" in out
    assert "Running now: image-studio-1" in out


def test_status_shows_what_an_interrupted_run_left(
    machine: World, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.guard().claim().lock.release()
    assert cli.main(["gpu", "status"]) == 0
    out = capsys.readouterr().out
    assert f"Left stopped by an earlier run: {STUDIO}" in out
    assert "hygienebot gpu release" in out


def test_the_real_wiring_from_file_to_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Everything real except Docker and the model server, which are both absent."""
    env = guard_file(tmp_path, '[[container]]\nname = "image-studio"\n')
    monkeypatch.setenv(GUARD_FILE_ENV, env[GUARD_FILE_ENV])
    monkeypatch.setattr("hygienebot.gpuguard.containers._find_docker", lambda: None)
    refuse_connections(monkeypatch)

    assert cli.main(["gpu", "status"]) == 0
    out = capsys.readouterr().out
    assert f"[STOPPED] {STUDIO}: Docker is not installed" in out
    assert "Local model server at http://127.0.0.1:11434: not running" in out
    assert "Nothing needs to stop" in out

    assert cli.main(["gpu", "run", "--", *python("pass")]) == 0
    assert "nothing was stopped" in capsys.readouterr().out


def test_run_hands_back_even_when_the_command_cannot_start(
    machine: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def cannot_start(_argv: Sequence[str]) -> int:
        raise PermissionError

    monkeypatch.setattr(cli, "run_child", cannot_start)
    assert cli.main(["gpu", "run", "--", *python("pass")]) == 126
    assert "could not be started" in capsys.readouterr().err
    assert machine.log == [f"stop {STUDIO}", "unload", f"start {STUDIO}"]


def test_run_speaks_of_several_containers_as_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path, {STUDIO: RUNNING, UPSCALER: RUNNING})
    monkeypatch.setattr(cli, "open_guard", lambda: (world.guard(), tmp_path / "gpu-guard.toml"))
    assert cli.main(["gpu", "status"]) == 0
    assert f"stop {STUDIO}, {UPSCALER} first and start them again" in capsys.readouterr().out
    assert cli.main(["gpu", "run", "--", *python("pass")]) == 0
    assert "starts them again when it ends" in capsys.readouterr().out


# --- calls to a local model on a guarded machine ----------------------------------


def test_a_local_call_must_be_inside_a_guarded_run(tmp_path: Path) -> None:
    world = World(tmp_path, {STUDIO: STOPPED})
    guard = world.guard()

    with pytest.raises(GpuBusyError, match="not running inside a guarded run") as caught:
        guard.ensure_guarded_run({})
    assert "hygienebot gpu run" in caught.value.fix

    guard.ensure_guarded_run({GUARDED_RUN_ENV: "1"})

    # Inside a guarded run, a container that someone starts is still noticed.
    world.containers.states[STUDIO] = RUNNING
    with pytest.raises(GpuBusyError, match="is running and shares the GPU"):
        guard.ensure_guarded_run({GUARDED_RUN_ENV: "1"})
    assert world.log == []


def test_run_marks_its_command_as_guarded(machine: World, tmp_path: Path) -> None:
    marker = tmp_path / "marker.txt"
    lines = (
        "import os, pathlib, sys",
        f"pathlib.Path(sys.argv[1]).write_text(os.environ.get('{GUARDED_RUN_ENV}', 'unset'))",
    )
    assert os.environ.get(GUARDED_RUN_ENV) is None
    assert cli.main(["gpu", "run", "--", *python(*lines), str(marker)]) == 0
    assert marker.read_text() == "1"
    assert os.environ.get(GUARDED_RUN_ENV) is None  # Only the command is marked.
