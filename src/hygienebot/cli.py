"""Command line: `hygienebot demo`, `doctor`, `connect`, `hello`, `slack`, `discord`, `gpu`.

The `demo` and `doctor` reports are written to be pasted into a bug report: they
pass through the redactor, show a secret only by its source, and write a home
folder as ~. `new-key` is the exception. Its whole purpose is to print a secret.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

from hygienebot import __version__
from hygienebot.chatkinds import CHAT_KINDS, SLACK, ChatKind
from hygienebot.config import DEFAULT_HOST, DEFAULT_PORT, ConfigError, Settings, display_path
from hygienebot.connectors.base import Category, Connector, HealthStatus
from hygienebot.connectors.factory import (
    BUILDERS,
    Misconfigured,
    build_one,
    described_in_env,
    secrets_from_env,
    settings_from_env,
)
from hygienebot.connectors.registry import default_registry
from hygienebot.connectors.slack_manifest import (
    DEFAULT_NAME,
    build_manifest,
    create_app_url,
    manifest_yaml,
)
from hygienebot.datahome.migrate import head_revision
from hygienebot.datahome.secrets import SecretKeyError, generate_key
from hygienebot.demo import DEFAULT_SCENARIO, open_demo_runtime, start_demo
from hygienebot.detection import Proposal, score
from hygienebot.detection.drift import FROM_A_COMMAND
from hygienebot.detection.run import detect_in_scenario
from hygienebot.gpuguard import (
    GUARDED_RUN_ENV,
    Claim,
    GpuBusyError,
    GpuGuard,
    Handback,
    ModelServerError,
    blockers,
    guard_file_path,
    load_guard_config,
)
from hygienebot.gpuguard.containers import ContainerState
from hygienebot.ports import ChatListener, ChatPort, ModelPort, PortError, TrackerPort
from hygienebot.redaction import REDACTOR, configure_logging, redact
from hygienebot.runtime import Runtime, open_runtime
from hygienebot.scenarios import ScenarioError, builtin_scenarios, get_builtin
from hygienebot.scenarios.schema import Scenario
from hygienebot.services.connections import ConnectionView
from hygienebot.services.flow import (
    ACCEPT,
    CHOOSE,
    MUTE,
    REJECT,
    REJECT_NOTE,
    UNMUTE,
    ProposalFlow,
)
from hygienebot.services.proposals import ProposalError
from hygienebot.services.standup import StandupReader, notes_summary
from hygienebot.services.team import (
    DEFAULT_QUIET_SECONDS,
    LONGEST_QUIET_SECONDS,
    Person,
    Team,
    go_live_announcement,
)

STATUS_MARKS = {
    HealthStatus.OK: "[OK]     ",
    HealthStatus.FAILING: "[FAILING]",
    HealthStatus.NOT_CONFIGURED: "[MISSING]",
}

GPU_MARKS = {
    ContainerState.RUNNING: "[RUNNING]",
    ContainerState.STOPPED: "[STOPPED]",
    ContainerState.MISSING: "[MISSING]",
    ContainerState.ENGINE_OFF: "[STOPPED]",
    ContainerState.UNKNOWN: "[UNKNOWN]",
}


def hello_text(kind: ChatKind) -> str:
    return (
        f"Hello from Hygiene Bot. This is a test message. If you can read it, the {kind.name} "
        "connection works."
    )


HELLO_TEXT = hello_text(SLACK)


def member_id_kinds(text: str) -> list[ChatKind]:
    """The chat systems this could be a member ID of."""
    return [kind for kind in CHAT_KINDS if kind.member_id.fullmatch(text)]


EXIT_USAGE = 2
EXIT_GPU_BUSY = 3
EXIT_HANDBACK = 4
EXIT_NOT_STARTED = 126
EXIT_NOT_FOUND = 127
INTERRUPT_GRACE_SECONDS = 30
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
TICK_SECONDS = 2.0


def say(text: str = "") -> None:
    # Flushed so the report appears at once in container logs and when piped.
    print(redact(text), flush=True)


def chat_connection(runtime: Runtime) -> tuple[str, Connector] | None:
    """This install's chat connection, with the kind it is stored under. None when there is none."""
    for spec in default_registry().specs():
        if spec.category is Category.CHAT and spec.kind in runtime.connectors:
            return spec.kind, runtime.connectors[spec.kind]
    return None


def kind_of(chat: object) -> ChatKind:
    kind = getattr(chat, "kind", None)
    return kind if isinstance(kind, ChatKind) else SLACK


def report(runtime: Runtime, views: Sequence[ConnectionView], data_note: str) -> bool:
    """Print the state of one install. Returns True when every required connection works."""
    mode = " (demo mode)" if runtime.demo is not None else ""
    say(f"Hygiene Bot {__version__}{mode}")
    say(f"Python {platform.python_version()} on {sys.platform}")
    say(f"Data directory: {display_path(runtime.home.root)} ({data_note})")
    say(f"Database schema: {runtime.migration.current} (current)")
    say(f"Secret key: {runtime.key_source}")
    say()
    say("Connections")
    for view in views:
        need = "required" if view.required else "optional"
        say(f"  {STATUS_MARKS[view.status]} {view.title} ({need}): {view.summary}")
        if view.fix:
            say(f"            Fix: {view.fix}")
    say()
    healthy = all(view.status is HealthStatus.OK for view in views if view.required)
    if healthy:
        say("Result: every required connection works.")
    else:
        say("Result: at least one required connection needs attention.")
    return healthy


def run_demo(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory(prefix="hygienebot-demo-", ignore_cleanup_errors=True) as tmp:
        settings = Settings(data_dir=Path(tmp), host=args.host, port=args.port)
        runtime = open_demo_runtime(settings, args.scenario)
        try:
            views = asyncio.run(start_demo(runtime))
            healthy = report(runtime, views, "temporary, removed on exit")
            assert runtime.demo is not None  # noqa: S101 - set by open_demo_runtime
            for sent in runtime.demo.chat.outbox:
                recipient = runtime.demo.scenario.member(sent.to_user_id).name
                say()
                say(f"Direct message to {recipient}: {sent.text}")
            if args.check:
                return 0 if healthy else 1

            import uvicorn

            from hygienebot.web import create_app

            say()
            # Listening on every address, as in a container, is reached as localhost.
            shown = "localhost" if settings.host == "0.0.0.0" else settings.host  # noqa: S104
            say(f"Open http://{shown}:{settings.port} to look around. Ctrl+C stops it.")
            uvicorn.run(
                create_app(runtime), host=settings.host, port=settings.port, log_config=None
            )
            return 0
        finally:
            runtime.close()


def run_web(args: argparse.Namespace) -> int:
    """Serve this install's pages: its connections, and every proposal and its outcome."""
    import uvicorn

    from hygienebot.web import create_app

    base = Settings.from_env()
    settings = replace(base, host=args.host or base.host, port=args.port or base.port)
    if settings.host not in LOOPBACK:
        say(
            f"These pages have no sign-in yet, so they are served to this machine only, "
            f"not on {settings.host}. Leave the address unset, or use 127.0.0.1."
        )
        return EXIT_USAGE
    runtime = open_runtime(settings)
    try:
        say(f"Open http://{settings.host}:{settings.port} to look around. Ctrl+C stops it.")
        say("These pages have no sign-in. They can be reached from this machine only.")
        uvicorn.run(create_app(runtime), host=settings.host, port=settings.port, log_config=None)
        return 0
    finally:
        runtime.close()


def run_doctor(args: argparse.Namespace) -> int:
    if args.demo:
        args.check = True
        args.host, args.port, args.scenario = DEFAULT_HOST, DEFAULT_PORT, DEFAULT_SCENARIO
        return run_demo(args)

    settings = Settings.from_env()
    if not settings.data_dir.exists() and not described_in_env(default_registry(), os.environ):
        say(f"Hygiene Bot {__version__}")
        say(f"Data directory: {display_path(settings.data_dir)} (not created yet)")
        say(f"Database schema: none yet (this build expects {head_revision()})")
        say()
        say("Nothing is set up yet. Run `hygienebot demo` to see the bot on a sample team.")
        say("docs/connections.md shows how to connect Slack and a local model today. The")
        say("Jira connection and the setup wizard are later parts of milestone M0.")
        return 1

    runtime = open_runtime(settings)
    try:
        views = asyncio.run(runtime.connections.check_all(actor="doctor"))
        return 0 if report(runtime, views, "kept between runs") else 1
    finally:
        runtime.close()


def has_terminal() -> bool:
    return sys.stdin.isatty()


def ask(prompt: str) -> str:
    return input(prompt)


def ask_hidden(prompt: str) -> str:
    return getpass.getpass(prompt)


def show_check(view: ConnectionView) -> None:
    say(f"{STATUS_MARKS[view.status]} {view.title}: {view.summary}")
    if view.fix:
        say(f"          Fix: {view.fix}")


def run_connect(args: argparse.Namespace) -> int:
    spec = default_registry().get(args.kind)
    if spec.kind not in BUILDERS:
        say(f"{spec.title} cannot be connected yet. That part of the bot is not built.")
        say("The roadmap in docs/roadmap.md shows when it arrives.")
        return 1
    if not has_terminal():
        complain(
            "hygienebot: `connect` needs a terminal, so that what you paste stays hidden. "
            "To set a connection up without one, use the environment variables in "
            "docs/connections.md."
        )
        return EXIT_USAGE

    say(f"Connect {spec.title}")
    say(f"This unlocks: {spec.unlocks}")
    say()
    settings: dict[str, str] = {}
    for name, field in spec.config_model.model_fields.items():
        label = field.title or name
        default = "" if field.is_required() or field.default is None else str(field.default)
        say(f"{label}. {field.description or ''}".rstrip())
        suffix = f" [{default}]" if default else ("" if field.is_required() else " (optional)")
        answer = ask(f"  {label}{suffix}: ").strip()
        if answer:
            settings[name] = answer
    secrets: dict[str, str] = {}
    for secret in spec.secret_fields:
        say(f"{secret.label}. {secret.help}")
        skip = "" if secret.required else ", Enter to skip"
        value = ask_hidden(f"  {secret.label} (hidden{skip}): ").strip()
        if value:
            REDACTOR.register(value)
            secrets[secret.name] = value
    say()

    # Try the answers before anything is stored, so a mistake leaves no trace.
    candidate = build_one(spec, settings, secrets, {})
    if isinstance(candidate, Misconfigured):
        say(f"Nothing was saved. {candidate.summary}")
        say(f"Fix: {candidate.fix}")
        return 1

    runtime = open_runtime(Settings.from_env())
    try:
        runtime.connections.save_settings(spec.kind, settings, list(secrets), actor="connect")
        for secret in spec.secret_fields:
            store_name = secret.store_name(spec.kind)
            if secret.name in secrets:
                runtime.secrets.put(store_name, secrets[secret.name])
            else:
                runtime.secrets.delete(store_name)
    finally:
        runtime.close()
    say(f"Saved in {display_path(Settings.from_env().data_dir)}. Secrets are stored encrypted.")
    if settings_from_env(spec, os.environ) or secrets_from_env(spec, os.environ):
        say("Note: environment variables for this connection are set, and they take")
        say("precedence over what was just saved.")

    # A fresh start builds the connection from what was saved, as the next run will.
    runtime = open_runtime(Settings.from_env())
    try:
        view = asyncio.run(runtime.connections.check(spec.kind, actor="connect"))
    finally:
        runtime.close()
    show_check(view)
    return 0 if view.status is HealthStatus.OK else 1


def run_disconnect(args: argparse.Namespace) -> int:
    spec = default_registry().get(args.kind)
    settings = Settings.from_env()
    if not settings.data_dir.exists():
        say("Nothing is stored yet, so there is nothing to remove.")
        return 0
    runtime = open_runtime(settings, env={})
    try:
        removed = sum(
            runtime.secrets.delete(secret.store_name(spec.kind)) for secret in spec.secret_fields
        )
        runtime.connections.forget(spec.kind, actor="disconnect")
    finally:
        runtime.close()
    say(f"Removed the saved {spec.title} settings and {removed} stored secret(s).")
    if settings_from_env(spec, os.environ) or secrets_from_env(spec, os.environ):
        say("Its environment variables are still set, and they still connect it.")
    return 0


def run_slack_manifest(args: argparse.Namespace) -> int:
    try:
        manifest = build_manifest(args.name)
    except ValueError as error:
        raise ConfigError(str(error)) from error
    # The link and the manifest are printed as they are. They hold no secret, and
    # the redactor would mistake the encoded link for one.
    if args.format == "link":
        print(create_app_url(manifest), flush=True)
    elif args.format == "yaml":
        print(manifest_yaml(manifest), end="", flush=True)
    else:
        say("Create the Slack app")
        say()
        say("1. Open this link in a browser where you are signed in to Slack. Choose the")
        say("   workspace and press Create.")
        say()
        print(create_app_url(manifest), flush=True)
        say()
        say("2. If the form does not arrive filled in, choose From a manifest on")
        say("   https://api.slack.com/apps and paste this:")
        say()
        print(manifest_yaml(manifest), flush=True)
        say("3. Install the app and collect its two tokens. docs/connections.md has the steps.")
    return 0


DISCORD_SETUP = """Create the Discord app

1. Open https://discord.com/developers/applications?new_application=true in a
   browser where you are signed in to Discord. Give the app a name, such as
   Hygiene Bot, and press Create.

2. Open the Bot page from the menu on the left.
   - Under Privileged Gateway Intents, switch on Message Content Intent, and
     save. Without it the bot receives messages with no words in them.
   - Under Token, press Reset Token and copy the token. Discord shows it once.

3. Give the bot the token, in your own terminal:

   hygienebot connect discord

   The check will say the bot is in no server yet. That is the next step.

4. Add the bot to your server. This prints the link, with the three
   permissions the bot needs (View Channels, Send Messages, Read Message
   History):

   hygienebot discord invite

   Open the link, choose the server, and press Authorize. You need the
   Manage Server permission there.

5. Check it:

   hygienebot doctor

6. Collect the IDs the team needs. In Discord, open User Settings, Advanced,
   and switch on Developer Mode. Then right-click the standup channel and
   choose Copy Channel ID, and right-click each person and choose Copy User ID.

docs/connections.md has the same steps with more detail.
"""


def run_discord_setup(_args: argparse.Namespace) -> int:
    # Printed as it is. It holds no secret, and the redactor has nothing to do here.
    print(DISCORD_SETUP, end="", flush=True)
    return 0


def run_discord_invite(_args: argparse.Namespace) -> int:
    runtime = open_runtime(Settings.from_env())
    try:
        invite = getattr(runtime.connectors.get("discord"), "invite_url", None)
        if invite is None:
            say("Discord is not connected yet. Run `hygienebot connect discord` first.")
            return 1
        try:
            link = asyncio.run(invite())
        except PortError as error:
            say(f"The link could not be made. {error}")
            if error.fix:
                say(f"Fix: {error.fix}")
            return 1
        say("Open this link, choose your server, and press Authorize:")
        say()
        # The link holds the app's public ID and no secret. The redactor would
        # mistake the long number for one.
        print(link, flush=True)
        return 0
    finally:
        runtime.close()


async def send_hello(runtime: Runtime, member_id: str) -> int:
    connected = chat_connection(runtime)
    stored_as, chat = connected if connected is not None else ("slack", None)
    kind = kind_of(chat)
    view = await runtime.connections.check(stored_as, actor="hello")
    if view.status is not HealthStatus.OK or chat is None:
        say(f"{kind.name} is not ready, so no message was sent. {view.summary}")
        if view.fix:
            say(f"Fix: {view.fix}")
        return 1
    if not kind.member_id.fullmatch(member_id):
        say(f"No message was sent. A {kind.name} member ID looks like {kind.member_id_looks}.")
        say(f"Fix: {kind.member_id_help}")
        return 1
    try:
        await runtime.messages.send_direct(
            chat,  # type: ignore[arg-type]  # a connector that passes its check is a chat port
            member_id,
            hello_text(kind),
            actor="hello",
            purpose="test message",
        )
    except PortError as error:
        say(f"The message was not sent. {error}")
        if error.fix:
            say(f"Fix: {error.fix}")
        return 1
    say(f"Sent a test message to {member_id}. {kind.where_messages_are}")
    return 0


def run_hello(args: argparse.Namespace) -> int:
    if not member_id_kinds(args.to):
        complain("hygienebot: --to takes a member ID.")
        for kind in CHAT_KINDS:
            complain(f"            In {kind.name} it looks like {kind.member_id_looks}.")
            complain(f"            {kind.member_id_help}")
        return EXIT_USAGE
    runtime = open_runtime(Settings.from_env())
    try:
        return asyncio.run(send_hello(runtime, args.to))
    finally:
        runtime.close()


async def evaluate_one(
    scenario: Scenario, model: ModelPort
) -> tuple[list[Proposal], list[tuple[str, PortError]]]:
    """What the detector proposes for one scenario, and whose updates it could not read."""
    dropped: list[tuple[str, PortError]] = []
    proposals = await detect_in_scenario(
        scenario,
        model,
        on_dropped=lambda statement, error: dropped.append((statement.author_id, error)),
    )
    return proposals, dropped


def run_eval(args: argparse.Namespace) -> int:
    """Run the detector on scenarios with known answers, using the connected model."""
    scenarios = [get_builtin(args.scenario)] if args.scenario else builtin_scenarios()
    runtime = open_runtime(Settings.from_env())
    try:
        model = runtime.connectors.get("llm")
        if model is None or not hasattr(model, "complete"):
            say("No usable model is connected, so there is nothing to evaluate with.")
            say("Run `hygienebot connect llm` first. docs/connections.md has the steps.")
            return 1
        label = getattr(model, "label", "the connected model")
        say(f"Evaluating status-drift detection with {label}")
        say()
        expected = correct = proposed = 0
        perfect = True
        for scenario in scenarios:
            try:
                proposals, dropped = asyncio.run(evaluate_one(scenario, cast(ModelPort, model)))
            except PortError as error:
                say(f"{scenario.id}: stopped. {error}")
                if error.fix:
                    say(f"  Fix: {error.fix}")
                return 1
            result = score(scenario, proposals)
            expected, correct = expected + result.expected, correct + result.correct
            proposed += result.proposed
            # An update that was not read was not measured, even where nothing was missed.
            perfect = perfect and result.perfect and not dropped
            say(f"{scenario.id}: {result.correct} of {result.expected} expected proposals found")
            for author, problem in dropped:
                say(f"  NOT READ: the update from {author}. {problem}")
            for proposal in proposals:
                say(
                    f"  proposed to {proposal.to}: {proposal.issue} {proposal.from_value} -> "
                    f'{proposal.to_value}, because they said "{proposal.evidence}"'
                )
            for issue, person, before, after in result.missed:
                say(f"  MISSED: {issue} {before} -> {after}, for {person}")
            for issue, person, before, after in result.wrong:
                say(f"  WRONG: {issue} {before} -> {after}, to {person}")
        say()
        precision = correct / proposed if proposed else 1.0
        recall = correct / expected if expected else 1.0
        say(f"Precision {precision:.0%} ({correct} of {proposed} proposals were right)")
        say(f"Recall {recall:.0%} ({correct} of {expected} expected proposals were found)")
        return 0 if perfect else 1
    finally:
        runtime.close()


def quiet_seconds(text: str) -> int:
    """The quiet period as typed on the command line."""
    try:
        seconds = int(text)
    except ValueError:
        seconds = -1
    if not 0 <= seconds <= LONGEST_QUIET_SECONDS:
        raise argparse.ArgumentTypeError(
            f"give a number of seconds from 0 to {LONGEST_QUIET_SECONDS}, not {text}"
        )
    return seconds


def run_team_set(args: argparse.Namespace) -> int:
    """Save the team: its project, its channel, and who is who in chat and Jira."""
    runtime = open_runtime(Settings.from_env())
    try:
        jira = runtime.connectors.get("jira")
        find = getattr(jira, "find_user", None)
        if find is None:
            say("Jira is not connected, so people cannot be looked up there.")
            return 1
        people = []
        for entry in args.member:
            chat_id, _, name = entry.partition("=")
            if not member_id_kinds(chat_id) or not name:
                complain(f"hygienebot: write each member as MEMBER_ID=Name in Jira, not {entry}")
                return EXIT_USAGE
            found = asyncio.run(find(name))
            if found is None:
                say(f"Jira has no single person named {name}. Nothing was saved.")
                return 1
            people.append(Person(name=name, chat_id=chat_id, tracker_id=found.account_id))
        before = runtime.team.get()
        team = Team(
            project=args.project,
            channel=args.channel,
            owner_chat_id=args.owner,
            people=tuple(people),
            quiet_seconds=args.quiet_seconds,
            # A new team starts in shadow. One that exists keeps the mode it has.
            mode="shadow" if before is None else before.mode,
        )
        runtime.team.save(team, actor="team set")
        say(f"Saved: project {team.project}, {len(people)} person(s) matched in Jira.")
        say(MODE_LINE[team.mode])
        return 0
    except PortError as error:
        say(f"Nothing was saved. {error}")
        return 1
    finally:
        runtime.close()


MODE_LINE = {
    "shadow": "The team is in shadow mode: the bot reads and records what it would ask, and "
    "messages nobody. The Activity page shows what it found. `hygienebot team live` "
    "switches the asking on.",
    "live": "The team is live: the bot asks people about what it finds.",
}


def run_team_mode(args: argparse.Namespace) -> int:
    """Switch the team between shadow, where nobody is messaged, and live."""
    runtime = open_runtime(Settings.from_env())
    try:
        team = runtime.team.get()
        if team is None:
            say("No team is set up yet. Run `hygienebot team set` first.")
            return 1
        if team.mode == args.mode:
            say(f"Nothing to change. {MODE_LINE[team.mode]}")
            return 0
        if args.mode == "live" and not args.no_announce:
            connected = chat_connection(runtime)
            post = getattr(connected[1] if connected else None, "post_in_channel", None)
            if post is None:
                say(
                    "No chat connection is set up, so the team cannot be told. "
                    "The team stays in shadow."
                )
                return 1
            label = getattr(runtime.connectors.get("llm"), "label", None)
            try:
                said = go_live_announcement(label, kind_of(connected[1] if connected else None))
                asyncio.run(post(team.channel, said))
            except PortError as error:
                say(f"The team could not be told, so it stays in shadow. {error}")
                if error.fix:
                    say(f"Fix: {error.fix}")
                return 1
            say("Told the team in the standup channel what the bot reads and sends.")
        runtime.team.save(team.model_copy(update={"mode": args.mode}), actor=f"team {args.mode}")
        say(MODE_LINE[args.mode])
        say("If `hygienebot serve` is running, stop it and start it again for this to count.")
        return 0
    finally:
        runtime.close()


@dataclass(frozen=True)
class Live:
    """What a real install needs to read updates and act on answers."""

    team: Team
    chat: ChatPort
    flow: ProposalFlow
    reader: StandupReader


def live_parts(runtime: Runtime, *, quiet: int | None = None) -> Live | None:
    """The team, the flow and the reader for a real install, or None with the reason printed.

    `quiet` replaces the team's quiet period, in seconds, for this run only.
    """
    team = runtime.team.get()
    connected = chat_connection(runtime)
    chat, tracker = (connected[1] if connected else None), runtime.connectors.get("jira")
    if team is None:
        say("No team is set up yet. Run `hygienebot team set` first.")
        return None
    if not hasattr(chat, "update_message") or not hasattr(tracker, "move_issue"):
        say(
            "A chat connection and Jira must both be connected. "
            "Run `hygienebot doctor` to see what is missing."
        )
        return None
    model = runtime.connectors.get("llm")
    flow = ProposalFlow(
        runtime.proposals,
        cast(ChatPort, chat),
        cast(TrackerPort, tracker),
        runtime.mutes,
        name_of=team.name_of,
    )
    reader = StandupReader(
        team,
        runtime.capture,
        runtime.proposals,
        flow,
        cast(TrackerPort, tracker),
        cast(ModelPort, model) if hasattr(model, "complete") else None,
        runtime.clock,
        quiet=timedelta(seconds=team.quiet_seconds if quiet is None else quiet),
        report=say,
    )
    return Live(team=team, chat=cast(ChatPort, chat), flow=flow, reader=reader)


def run_standup(args: argparse.Namespace) -> int:
    """Take one person's standup update, find what Jira is missing, and ask its owner."""
    runtime = open_runtime(Settings.from_env())
    try:
        live = live_parts(runtime)
        if live is None:
            return 1
        asyncio.run(live.reader.read(args.speaker, args.text))
        return 0
    except PortError as error:
        say(f"Stopped. {error}")
        if error.fix:
            say(f"Fix: {error.fix}")
        return 1
    finally:
        runtime.close()


def run_notes(args: argparse.Namespace) -> int:
    """Take notes someone took at a standup, and ask each owner about what they show."""
    try:
        if args.file == "-":
            text = sys.stdin.read()
        else:
            text = Path(args.file).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        say(f"The notes could not be read ({type(error).__name__}).")
        return EXIT_USAGE
    runtime = open_runtime(Settings.from_env())
    try:
        live = live_parts(runtime)
        if live is None:
            return 1
        read = asyncio.run(live.reader.read_notes(FROM_A_COMMAND, text))
        say()
        say(notes_summary(read, live.team, chat=None))
        return 0
    except PortError as error:
        say(f"Stopped. {error}")
        if error.fix:
            say(f"Fix: {error.fix}")
        return 1
    finally:
        runtime.close()


async def follow(reader: StandupReader, chat: ChatPort, *, pause: float = TICK_SECONDS) -> None:
    """Do the bot's standing work, round after round, until it is stopped."""
    while True:
        await reader.tick(chat)
        await asyncio.sleep(pause)


def run_serve(args: argparse.Namespace) -> int:
    """Stay connected to chat: read the standup channel, and act on each answer."""
    runtime = open_runtime(Settings.from_env())
    try:
        live = live_parts(runtime, quiet=args.quiet_seconds)
        if live is None:
            return 1
        flow = live.flow

        def answer(
            value: str, what: str, user_id: str, work: Coroutine[Any, Any, str | None]
        ) -> None:
            try:
                outcome = asyncio.run(work)
            except (ProposalError, PortError) as error:
                outcome = f"not carried out. {error}"
            say(f"Proposal {value}, {what} by {user_id}: {outcome or 'asked for a note.'}")

        def on_action(action_id: str, value: str, user_id: str, trigger: str) -> None:
            if action_id.startswith(CHOOSE):
                number, _, status = value.partition("|")
                if number.isdigit() and status:
                    answer(number, "choose", user_id, flow.choose(int(number), user_id, status))
                return
            if not value.isdigit():
                return
            if action_id == ACCEPT:
                answer(value, "accept", user_id, flow.decide(int(value), user_id, accept=True))
            elif action_id == REJECT:
                answer(value, "reject", user_id, flow.ask_why(int(value), user_id, trigger))
            elif action_id == MUTE:
                answer(value, "mute", user_id, flow.mute(int(value), user_id))
            elif action_id == UNMUTE:
                answer(value, "unmute", user_id, flow.unmute(int(value), user_id))

        def on_form(form_id: str, value: str, user_id: str, written: str) -> None:
            if form_id != REJECT_NOTE or not value.isdigit():
                return
            rejected = flow.decide(int(value), user_id, accept=False, note=written)
            answer(value, "reject", user_id, rejected)

        # Listen first and catch up second, so nothing falls between the two.
        socket = cast(ChatListener, live.chat).listen(on_action, live.reader.heard, on_form)
        say(
            f"Listening to the standup channel and for answers in {live.chat.kind.name}. "
            "Ctrl+C stops it."
        )
        if live.team.shadow:
            say(MODE_LINE["shadow"])
        try:
            asyncio.run(follow(live.reader, live.chat))
        except KeyboardInterrupt:
            say("Stopped.")
        finally:
            socket.close()
        return 0
    finally:
        runtime.close()


def run_new_key(_args: argparse.Namespace) -> int:
    # Printed on purpose and exactly once: the person running this needs the value
    # to set HYGIENEBOT_SECRET_KEY. It is not stored or logged anywhere. The note
    # goes to stderr so the key alone can be piped somewhere safe.
    print(generate_key(), flush=True)
    print(
        "This is a secret. Store it somewhere safe and never paste it into an issue or a chat.",
        file=sys.stderr,
    )
    return 0


def complain(text: str) -> None:
    print(redact(text), file=sys.stderr, flush=True)


def open_guard() -> tuple[GpuGuard | None, Path]:
    """The guard for this machine, or None when no guard file exists."""
    path = guard_file_path()
    config = load_guard_config()
    return (None if config is None else GpuGuard(config, path.parent)), path


def join_names(names: Sequence[str]) -> str:
    return ", ".join(names)


def it_or_them(names: Sequence[str]) -> str:
    return "it" if len(names) == 1 else "them"


def run_gpu_status(_args: argparse.Namespace) -> int:
    guard, path = open_guard()
    if guard is None:
        say(f"GPU guard file: {display_path(path)} (not there)")
        say()
        say("No GPU guard is set up on this machine, so nothing is checked or stopped")
        say("before a local-model run. docs/gpu-guard.md describes the file.")
        return 0

    say(f"GPU guard file: {display_path(path)}")
    say()
    statuses = guard.survey()
    say("Containers that share the GPU")
    if not statuses:
        say("  none listed")
    for status in statuses:
        line = f"  {GPU_MARKS[status.state]} {status.name}: {status.detail}"
        if status.busy is not None:
            line += f"; {status.busy.detail}"
        say(line)
        if status.state is ContainerState.MISSING:
            running = guard.running_names()
            if running is not None:
                say(f"            Running now: {join_names(running) or 'no containers'}")
    say()

    server_ok = True
    try:
        loaded = guard.loaded_models()
    except ModelServerError as error:
        server_ok = False
        say(f"Local model server at {guard.config.model_server}: {error}")
    else:
        if loaded is None:
            state = "not running"
        elif loaded:
            state = f"running, with {join_names(loaded)} in memory"
        else:
            state = "running, with no model in memory"
        say(f"Local model server at {guard.config.model_server}: {state}")

    leftover = guard.leftover()
    if leftover:
        say(f"Left stopped by an earlier run: {join_names(leftover)}")
        say("  `hygienebot gpu release` starts them again.")
    in_use = guard.in_use()
    if in_use:
        say("A guarded run is using the GPU right now.")
    say()

    blocked = blockers(statuses)
    if blocked or in_use or not server_ok:
        say("Result: a guarded run cannot start now.")
        for blocker in blocked:
            say(f"  {blocker.message}")
            say(f"  Fix: {blocker.fix}")
        return 1
    to_stop = [status.name for status in statuses if status.state is ContainerState.RUNNING]
    if to_stop:
        say(
            f"Result: a guarded run can start. It will stop {join_names(to_stop)} first "
            f"and start {it_or_them(to_stop)} again afterwards."
        )
    else:
        say("Result: a guarded run can start now. Nothing needs to stop.")
    return 0


def announce_claim(claim: Claim) -> None:
    if claim.stopped_now:
        say(
            f"GPU guard: stopped {join_names(claim.stopped_now)}. This command starts "
            f"{it_or_them(claim.stopped_now)} again when it ends."
        )
    else:
        say("GPU guard: no listed container is running, so nothing was stopped.")
    earlier = [name for name in claim.restore if name not in claim.stopped_now]
    if earlier:
        say(
            f"GPU guard: an earlier run left {join_names(earlier)} stopped. This command "
            f"starts {it_or_them(earlier)} again too."
        )


def announce_handback(handback: Handback) -> None:
    done = []
    if handback.unloaded:
        done.append(f"unloaded {join_names(handback.unloaded)}")
    if handback.started:
        done.append(f"started {join_names(handback.started)}")
    say(f"GPU guard: {'; '.join(done) if done else 'no model was in memory, nothing to start'}.")
    for problem in handback.problems:
        complain(f"GPU guard: {problem}")
    if handback.left_stopped:
        complain(
            f"GPU guard: left stopped: {join_names(handback.left_stopped)}. "
            f"Run `hygienebot gpu release` once the problem is fixed."
        )


def run_child(argv: Sequence[str]) -> int:
    # This is the command the person typed after `--`, run as typed with no shell.
    # The marker tells it, and anything it starts, that it is inside a guarded run.
    process = subprocess.Popen(argv, env={**os.environ, GUARDED_RUN_ENV: "1"})  # noqa: S603
    try:
        return process.wait()
    except KeyboardInterrupt:
        # Ctrl+C reaches the command as well. Wait for it to wind down, so the GPU
        # is handed back only once the command has really stopped using it.
        try:
            return process.wait(timeout=INTERRUPT_GRACE_SECONDS)
        except (KeyboardInterrupt, subprocess.TimeoutExpired):
            process.kill()
            return process.wait()


def run_gpu_run(args: argparse.Namespace) -> int:
    command = list(args.argv)
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        complain("hygienebot: give the command after `--`, as in: hygienebot gpu run -- COMMAND")
        return EXIT_USAGE

    guard, path = open_guard()
    if guard is None:
        raise ConfigError(
            f"There is no GPU guard file at {display_path(path)}. `hygienebot gpu run` "
            f"needs one, so that a missing file can never pass for a free GPU. A file "
            f"with no containers is enough when nothing shares the GPU. "
            f"docs/gpu-guard.md describes it."
        )
    executable = shutil.which(command[0])
    if executable is None:
        complain(f"hygienebot: the command {command[0]} was not found.")
        return EXIT_NOT_FOUND

    try:
        claim = guard.claim()
    except GpuBusyError as error:
        complain(f"hygienebot: {error}")
        complain(f"            Fix: {error.fix}")
        return EXIT_GPU_BUSY
    announce_claim(claim)
    try:
        code = run_child([executable, *command[1:]])
    except OSError as error:
        complain(f"hygienebot: the command could not be started ({type(error).__name__}).")
        code = EXIT_NOT_STARTED
    finally:
        handback = guard.release(claim)
        announce_handback(handback)
    if code == 0 and handback.problems:
        return EXIT_HANDBACK
    return code


def run_gpu_release(_args: argparse.Namespace) -> int:
    guard, _path = open_guard()
    if guard is None:
        say("No GPU guard is set up on this machine, so there is nothing to hand back.")
        return 0
    try:
        handback = guard.recover()
    except GpuBusyError as error:
        complain(f"hygienebot: {error}")
        complain(f"            Fix: {error.fix}")
        return EXIT_GPU_BUSY
    announce_handback(handback)
    return EXIT_HANDBACK if handback.problems else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hygienebot",
        description="Keeps the tracker in step with what the team says.",
    )
    parser.add_argument("--version", action="version", version=f"hygienebot {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    demo = commands.add_parser(
        "demo", help="run on a built-in sample team, with no credentials and no network"
    )
    demo.add_argument("--host", default=DEFAULT_HOST, help=f"address (default {DEFAULT_HOST})")
    demo.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port ({DEFAULT_PORT})")
    demo.add_argument("--scenario", default=DEFAULT_SCENARIO, help="built-in scenario to load")
    demo.add_argument(
        "--check", action="store_true", help="start, verify every connection, then exit"
    )
    demo.set_defaults(handler=run_demo)

    doctor = commands.add_parser("doctor", help="check the install and every connection")
    doctor.add_argument("--demo", action="store_true", help="check the built-in demo instead")
    doctor.set_defaults(handler=run_doctor)

    kinds = [spec.kind for spec in default_registry().specs()]
    connect = commands.add_parser(
        "connect", help="set up one connection, asking for its secrets without showing them"
    )
    connect.add_argument("kind", choices=kinds, help="the connection to set up")
    connect.set_defaults(handler=run_connect)
    disconnect = commands.add_parser(
        "disconnect", help="remove one connection's saved settings and secrets"
    )
    disconnect.add_argument("kind", choices=kinds, help="the connection to remove")
    disconnect.set_defaults(handler=run_disconnect)

    evaluate = commands.add_parser(
        "eval", help="measure detection on scenarios with known answers, using the connected model"
    )
    evaluate.add_argument("--scenario", help="one built-in scenario (default: all of them)")
    evaluate.set_defaults(handler=run_eval)

    team = commands.add_parser("team", help="say who is on the team")
    team_commands = team.add_subparsers(dest="team_command", required=True)
    team_set = team_commands.add_parser("set", help="save the team's project, channel and people")
    team_set.add_argument("--project", required=True, help="the Jira project key")
    team_set.add_argument("--channel", required=True, help="the standup channel's ID")
    team_set.add_argument("--owner", help="the project owner's member ID in chat")
    team_set.add_argument(
        "--member",
        action="append",
        default=[],
        metavar="MEMBER_ID=NAME",
        help="a person: their member ID in chat, then their name in Jira. Repeat for each",
    )
    team_set.add_argument(
        "--quiet-seconds",
        type=quiet_seconds,
        default=DEFAULT_QUIET_SECONDS,
        metavar="SECONDS",
        help="how long a person must have written nothing new before their update is "
        f"read (default {DEFAULT_QUIET_SECONDS})",
    )
    team_set.set_defaults(handler=run_team_set)
    team_live = team_commands.add_parser(
        "live", help="start asking people, and tell the team in the standup channel"
    )
    team_live.add_argument(
        "--no-announce", action="store_true", help="do not write to the standup channel"
    )
    team_live.set_defaults(handler=run_team_mode, mode="live")
    team_shadow = team_commands.add_parser(
        "shadow", help="go back to reading and recording only, and message nobody"
    )
    team_shadow.set_defaults(handler=run_team_mode, mode="shadow", no_announce=True)

    standup = commands.add_parser(
        "standup", help="check one person's standup update against Jira and ask the owner"
    )
    standup.add_argument("--as", dest="speaker", required=True, metavar="MEMBER_ID")
    standup.add_argument("--text", required=True, help="what they said")
    standup.set_defaults(handler=run_standup)

    web = commands.add_parser(
        "web", help="show this install's pages: connections, and every proposal and its outcome"
    )
    web.add_argument("--host", help=f"address on this machine (default {DEFAULT_HOST})")
    web.add_argument("--port", type=int, help=f"port (default {DEFAULT_PORT}, or HYGIENEBOT_PORT)")
    web.set_defaults(handler=run_web)

    notes = commands.add_parser(
        "notes", help="check notes taken at a standup against Jira and ask each owner"
    )
    notes.add_argument(
        "file", help="a text file where each person's lines start with their name, or - to paste"
    )
    notes.set_defaults(handler=run_notes)

    serve = commands.add_parser("serve", help="stay connected to chat and act on each answer")
    serve.add_argument(
        "--quiet-seconds",
        type=quiet_seconds,
        metavar="SECONDS",
        help="for this run only, read an update after this long without a new message, "
        "instead of the team's own setting",
    )
    serve.set_defaults(handler=run_serve)

    hello = commands.add_parser("hello", help="send yourself a test message in chat")
    hello.add_argument("--to", required=True, metavar="MEMBER_ID", help="your member ID in chat")
    hello.set_defaults(handler=run_hello)

    slack = commands.add_parser("slack", help="help with the Slack connection")
    slack_commands = slack.add_subparsers(dest="slack_command", required=True)
    slack_manifest = slack_commands.add_parser(
        "manifest", help="print the link and the manifest that create the Slack app"
    )
    slack_manifest.add_argument("--name", default=DEFAULT_NAME, help="the app's name in Slack")
    slack_manifest.add_argument(
        "--format",
        choices=("guide", "link", "yaml"),
        default="guide",
        help="the steps with both (default), only the link, or only the manifest",
    )
    slack_manifest.set_defaults(handler=run_slack_manifest)

    discord = commands.add_parser("discord", help="help with the Discord connection")
    discord_commands = discord.add_subparsers(dest="discord_command", required=True)
    discord_setup = discord_commands.add_parser(
        "setup", help="print the steps that create the Discord app"
    )
    discord_setup.set_defaults(handler=run_discord_setup)
    discord_invite = discord_commands.add_parser(
        "invite", help="print the link that adds the bot to a server"
    )
    discord_invite.set_defaults(handler=run_discord_invite)

    new_key = commands.add_parser(
        "new-key", help="print a new secret key for HYGIENEBOT_SECRET_KEY"
    )
    new_key.set_defaults(handler=run_new_key)

    gpu = commands.add_parser("gpu", help="give a local-model run the GPU to itself")
    gpu_commands = gpu.add_subparsers(dest="gpu_command", required=True)
    gpu_status = gpu_commands.add_parser(
        "status", help="show what shares the GPU and whether a guarded run can start"
    )
    gpu_status.set_defaults(handler=run_gpu_status)
    gpu_run = gpu_commands.add_parser(
        "run",
        help="stop the listed containers, run a command, then put everything back",
        usage="hygienebot gpu run -- COMMAND [ARGUMENT ...]",
    )
    gpu_run.add_argument("argv", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    gpu_run.set_defaults(handler=run_gpu_run)
    gpu_release = gpu_commands.add_parser(
        "release",
        help="unload the local model and start containers an interrupted run left stopped",
    )
    gpu_release.set_defaults(handler=run_gpu_release)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging()
    try:
        result: int = args.handler(args)
    except (ConfigError, SecretKeyError, ScenarioError) as error:
        print(f"hygienebot: {redact(str(error))}", file=sys.stderr)
        return 2
    return result
