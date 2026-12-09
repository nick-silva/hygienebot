# Quick start

This gets the bot running in demo mode in about two minutes. Demo mode uses a built-in sample team, so you need no Slack workspace, no Jira site, no model and no keys.

Slack, Jira and a model can each be connected today, as [Connections](connections.md) describes.

## 1. Install

You need git and [uv](https://docs.astral.sh/uv/getting-started/installation/). uv installs the right Python version and every dependency into a folder inside the project.

```sh
git clone https://github.com/nick-silva/hygienebot.git
cd hygienebot
uv sync
```

## 2. Start the demo

```sh
uv run hygienebot demo
```

The bot prints a short report and starts a web page on your own machine. The version, platform and folder will differ on yours:

```text
Hygiene Bot 0.1.0 (demo mode)
Python 3.14.0 on linux
Data directory: /tmp/hygienebot-demo-k3v9x2ab (temporary, removed on exit)
Database schema: 0002 (current)
Secret key: new key file

Connections
  [OK]      Slack (required): Connected to Example Workspace as Hygiene Bot. 4 member(s) visible.
  [OK]      Jira Cloud (required): Signed in as Hygiene Bot. 1 project(s) visible.
  [OK]      Language model (required): The stand-in model returned valid structured output.

Result: every required connection works.

Direct message to You: Hello from Hygiene Bot. All three connections work: chat, tracker and model. This is demo mode, so they are built-in stand-ins and nothing has left this machine.

Open http://127.0.0.1:8321 to look around. Ctrl+C stops it.
```

Open <http://127.0.0.1:8321> in a browser. Press Ctrl+C in the terminal to stop.

## 3. Look around

**Connections** lists the three connections the bot cannot work without: a chat workspace, an issue tracker and a language model. Each card shows:

- whether the connection works right now, in one plain sentence;
- how to fix it when it does not;
- what the connection unlocks;
- when it was last checked and when it last worked;
- a Test button that runs the check again.

In demo mode all three are stand-ins held in memory. They behave like the real services as far as the bot can tell, which is what lets the same code run in tests, in the demo and against a live workspace.

**Activity** lists every proposal the bot has made, newest first: the ticket, the change, who was asked, the outcome and how long the answer took. Each row opens to the words the person wrote, any note they gave, and each step with its time. In the demo it starts empty.

**Demo team** shows the sample scenario:

- what three teammates said in their standup channel;
- what their tracker shows;
- the answers the scenario expects: which owner a correct bot would ask, about which ticket, quoting which words;
- what the bot has sent so far, which in the demo is one hello message.

The demo does not work out the expected answers. Its model is a stand-in, and detection needs a real one. Detection is built, and runs against a real Slack workspace, Jira site and model: [Detection](detection.md) follows an update from the standup channel to a moved ticket, and [Connections](connections.md) covers the setup. What the demo shows is the foundation: the data directory, migrations, the connection framework, health checks, the scenario format and the pages.

## In a container

With Docker, nothing else needs installing:

```sh
docker compose up --build
```

Then open <http://localhost:8321>. The Compose file publishes the page to this machine only, because the web interface has no sign-in yet. Everything the bot remembers lives in one volume, mounted at `/data`.

Today the container runs the demo. Its connections to real services are set up with environment variables, as [Connections](connections.md) describes, and the long-running mode for them is `hygienebot serve`, which has not yet been tried in a container. The [GPU guard](gpu-guard.md) does not work from inside a container.

## Other commands

| Command | What it does |
| --- | --- |
| `uv run hygienebot demo --check` | Starts the demo, checks every connection, prints the report and exits. Exit code 0 means all three work. |
| `uv run hygienebot demo --port 9000` | Uses another port. |
| `uv run hygienebot doctor` | Checks a real install: data directory, database schema, secret key and each connection. If the data directory exists but is empty, this sets it up. |
| `uv run hygienebot doctor --demo` | The same report for the built-in demo. |
| `uv run hygienebot web` | Shows a real install's pages, Connections and Activity, at <http://127.0.0.1:8321>. They have no sign-in yet, so the command serves this machine only. `--port` picks another port. |
| `uv run hygienebot connect slack` | Sets up a connection from the terminal, hiding each secret as you paste it. `connect llm` does the same for a local model. See [Connections](connections.md). |
| `uv run hygienebot new-key` | Prints a new secret key for the `HYGIENEBOT_SECRET_KEY` environment variable. Its output is a secret. |

The `demo` and `doctor` reports are written to be pasted into a bug report. They show a secret only by its source, never its value, and write a home folder as `~`.

## Common problems

**The port is in use.** Start the demo on another port: `uv run hygienebot demo --port 9000`.

**"The data directory ... is inside the git repository."** The bot refuses to keep its data inside a git work tree, because that data includes tokens and this repository is public. Leave `HYGIENEBOT_DATA_DIR` unset, or point it at a folder outside any repository. Demo mode always uses a temporary folder.

**The page loads without styling.** The page allows resources only from itself. If a browser extension rewrites pages, try a private window.

## What comes next

To run the bot against your own workspace, start with [Connections](connections.md), then [Detection](detection.md). Milestone M1, reading standup updates and proposing status changes, is in progress, and the [roadmap](roadmap.md) shows what is built.
