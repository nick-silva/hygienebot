"""Command line: `hygienebot demo`, `hygienebot doctor`, `hygienebot new-key`.

The `demo` and `doctor` reports are written to be pasted into a bug report: they
pass through the redactor, show a secret only by its source, and write a home
folder as ~. `new-key` is the exception. Its whole purpose is to print a secret.
"""

from __future__ import annotations

import argparse
import asyncio
import platform
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from hygienebot import __version__
from hygienebot.config import DEFAULT_HOST, DEFAULT_PORT, ConfigError, Settings, display_path
from hygienebot.connectors.base import HealthStatus
from hygienebot.datahome.migrate import head_revision
from hygienebot.datahome.secrets import SecretKeyError, generate_key
from hygienebot.demo import DEFAULT_SCENARIO, open_demo_runtime, start_demo
from hygienebot.redaction import configure_logging, redact
from hygienebot.runtime import Runtime, open_runtime
from hygienebot.scenarios import ScenarioError
from hygienebot.services.connections import ConnectionView

STATUS_MARKS = {
    HealthStatus.OK: "[OK]     ",
    HealthStatus.FAILING: "[FAILING]",
    HealthStatus.NOT_CONFIGURED: "[MISSING]",
}


def say(text: str = "") -> None:
    # Flushed so the report appears at once in container logs and when piped.
    print(redact(text), flush=True)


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
            say(f"Open http://{settings.host}:{settings.port} to look around. Ctrl+C stops it.")
            uvicorn.run(
                create_app(runtime), host=settings.host, port=settings.port, log_config=None
            )
            return 0
        finally:
            runtime.close()


def run_doctor(args: argparse.Namespace) -> int:
    if args.demo:
        args.check = True
        args.host, args.port, args.scenario = DEFAULT_HOST, DEFAULT_PORT, DEFAULT_SCENARIO
        return run_demo(args)

    settings = Settings.from_env()
    if not settings.data_dir.exists():
        say(f"Hygiene Bot {__version__}")
        say(f"Data directory: {display_path(settings.data_dir)} (not created yet)")
        say(f"Database schema: none yet (this build expects {head_revision()})")
        say()
        say("Nothing is set up yet. Run `hygienebot demo` to see the bot on a sample team.")
        say("The setup wizard for real connections is the next part of milestone M0.")
        return 1

    runtime = open_runtime(settings)
    try:
        views = asyncio.run(runtime.connections.check_all(actor="doctor"))
        return 0 if report(runtime, views, "kept between runs") else 1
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

    new_key = commands.add_parser(
        "new-key", help="print a new secret key for HYGIENEBOT_SECRET_KEY"
    )
    new_key.set_defaults(handler=run_new_key)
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
