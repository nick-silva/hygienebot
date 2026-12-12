# Development

## Set up

You need git and [uv](https://docs.astral.sh/uv/). uv installs Python and every dependency.

```sh
git clone https://github.com/nick-silva/hygienebot.git
cd hygienebot
uv sync
git config core.hooksPath .githooks
```

The last line turns on the hooks that scan each commit and push. This repository is public, so do not skip it. Read [Security and keys](security.md) before your first commit.

## Commands

| Command | What it does |
| --- | --- |
| `uv run pytest` | Runs the tests. They need no network and no keys. |
| `uv run ruff format .` | Formats the code. |
| `uv run ruff check .` | Lints. |
| `uv run mypy` | Type-checks in strict mode. |
| `uv run hygienebot demo` | Runs the bot on the built-in sample team. |
| `uv run hygienebot demo --check` | Boots the demo, checks every connection and exits. |
| `uv run hygienebot eval` | Measures detection on the built-in scenarios with the connected model. |
| `docker compose up --build` | Builds the image and runs the demo in a container. |
| `uv run hygienebot slack manifest` | Prints the link and the manifest that create the Slack app. |
| `uv run hygienebot gpu run -- COMMAND` | Runs a command that loads a local model, with the graphics card to itself. See [GPU guard](gpu-guard.md). |
| `python scripts/public_guard.py --all --history` | Scans every tracked file and every commit, as CI does. |

CI runs all of these on Linux and Windows, on the oldest and newest supported Python.

## Layout

```text
src/hygienebot/
  config.py        settings and the data directory
  clock.py         time as a dependency
  redaction.py     keeps secrets out of logs and output
  datahome/        database, migrations, snapshots, encrypted secrets
  migrations/      Alembic revisions
  connectors/      connector declarations, registry, health probes, and the Slack and local-model connectors
  ports.py         the chat, tracker and model interfaces
  fakes/           in-memory stand-ins for the three ports
  scenarios/       scenario format, loader and built-in scenarios
  detection/       finding gaps between what was said and the tracker, and scoring the result
  gpuguard/        gives a local-model run the graphics card to itself
  services/        the one write path
  web/             server-rendered pages
  cli.py           demo, doctor, connect, disconnect, team, standup, serve, eval, hello, slack, gpu, new-key
scripts/
  public_guard.py  the scanner behind the hooks and CI
tests/             one test module per part
docs/              this documentation, the roadmap, decisions and the PRD
```

## Conventions

**Change state only through a service.** Pages, commands and handlers call `services/`, and secrets go through the secret store. Nothing else writes to the database.

**Depend on ports.** Logic takes a `ChatPort`, `TrackerPort` or `ModelPort`. It never imports a vendor library.

**Ask the clock.** Take a `Clock` and call `now()`. Never call `datetime.now()` in logic. Datetimes are timezone-aware UTC everywhere.

**A schema change needs a migration.** Add a revision under `src/hygienebot/migrations/versions/`. `tests/test_datahome.py` fails if the models and the migrations disagree.

**A health check explains itself.** Return `Health.ok`, `Health.failing` with a fix, or `Health.not_configured`. The summary is one plain sentence a non-engineer can act on.

**Messages are for people.** Errors say what happened and what to do next. They never include a secret, and never repeat text from a remote system without need.

**No token-shaped literals.** Not in code, tests, docs or commit messages, not even fake ones. Build samples at run time, as `tests/samples.py` does.

**Docs move with code.** A change that alters behavior updates the quick start and the reference pages in the same commit, and adds a line to the changelog.

**A local model runs through the guard.** Start anything that loads a local model with `uv run hygienebot gpu run -- COMMAND`, as [GPU guard](gpu-guard.md) describes. The ordinary test suite loads no model.

**Tests stay off the machine's own settings.** A fixture in `tests/conftest.py` points every test at an empty settings folder and makes the real `docker` command unreachable, so a test can never find a developer's guard file and stop a real container.

## Dependencies

Each dependency is a supply-chain risk and a setup cost, so the list is short.

| Package | Why it is here |
| --- | --- |
| SQLAlchemy, Alembic | The SQLite store and its migrations, with a path to Postgres later |
| cryptography | Encrypting stored tokens |
| FastAPI, Jinja2, uvicorn | Server-rendered web pages in the bot's own process |
| Pydantic | One definition validates settings, scenario files and model output |
| Anthropic SDK | Anthropic's own client, used only by the adapter for Claude models |
| Slack SDK | Slack's own client for its Web API and Socket Mode. Pure Python, with no dependencies of its own |
| httpx2 | One HTTP client for the model server and, later, the tracker: separate time limits for connecting and answering, cancellation, and a test transport. It is the maintained successor to httpx, which the web test client used to need. Its `ws` extra adds wsproto, a small pure-Python WebSocket library, for the connection to Discord's gateway. A Discord library would have brought a second HTTP stack (decision D-039) |
| PyYAML | Scenario files that are pleasant to write by hand |

Development adds pytest, ruff and mypy.

Rules:

- `uv.lock` pins every version, and it is committed.
- The resolver ignores releases younger than seven days (`exclude-newer` in `pyproject.toml`).
- Prefer the standard library. The command line uses `argparse`, and the guard script uses nothing else.
- Before adding a package, check that it is maintained, permissively licensed and has had a recent release. The [landscape notes](prd/landscape.md) list packages that were reviewed and set aside.

## Adding a scenario

See [Scenarios](scenarios.md). Add the file under `src/hygienebot/scenarios/data/` and run `uv run pytest tests/test_scenarios.py`.

## Working with a coding agent

This project is built with Claude Code. [CLAUDE.md](../CLAUDE.md) holds the rules an agent must follow here, which are the same rules a person follows: the repository is public, state changes go through services, and docs move with code.
