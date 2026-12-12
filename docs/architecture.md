# Architecture

The bot is designed as one process: a chat connection, a web server, a scheduler and a detection engine, sharing one data directory. Today the data layer, the connection framework, the stand-ins, the web shell, the connectors for Slack, Jira and a model, the first kind of detection and the listener that ties them together exist. The scheduler does not yet, and the web server shows only demo mode. This page describes what exists, and the full design is in the [product requirements](prd/prd.md).

## What exists today

```mermaid
flowchart TB
    cli["Command line<br/>demo, doctor, connect, serve"] --> runtime
    web["Web shell<br/>Connections, Demo team, /healthz"] --> runtime
    runtime["Runtime<br/>opens everything in order"] --> services["Services<br/>the one write path"]
    services --> datahome[("Data home<br/>SQLite file, snapshots, secret key")]
    services --> connectors["Connectors<br/>declaration and health check"]
    connectors --> ports["Ports<br/>chat, tracker, model"]
    ports --> fakes["Stand-ins<br/>in-memory chat, tracker, model"]
    scenarios["Scenarios<br/>known answers"] --> fakes
```

| Part | Where | What it does |
| --- | --- | --- |
| Settings | `src/hygienebot/config.py` | Reads the environment, picks the data directory, and refuses one inside a git work tree. |
| Data home | `src/hygienebot/datahome/` | One directory holding the SQLite file, snapshots and the secret key. Migrations run at start-up, and an existing database is snapshotted before it is migrated. |
| Secret store | `src/hygienebot/datahome/secrets.py` | Encrypts tokens before they reach the database. The key comes from an environment variable or a key file in the data directory. |
| Redaction | `src/hygienebot/redaction.py` | Removes known secrets and credential-shaped text from logs and command output. |
| Connectors | `src/hygienebot/connectors/` | Each connector declares its category, whether it is required, how it authenticates, its settings, its secrets, what it provides and what that unlocks. Each can check its own health. |
| Ports | `src/hygienebot/ports.py` | The interfaces the bot's logic depends on: chat, tracker and model. |
| Chat kinds | `src/hygienebot/chatkinds.py` | What differs between chat systems that logic has to know: the name, the shape of a member ID, how text is made safe and marked bold, and how many questions fit in one message. Logic asks the kind and writes no markup itself. |
| Stand-ins | `src/hygienebot/fakes/` | In-memory implementations of the ports, used by tests and demo mode. |
| Scenarios | `src/hygienebot/scenarios/` | Files that describe a small world and the proposals a correct bot would make. |
| Services | `src/hygienebot/services/` | The only code that changes stored state. |
| Web shell | `src/hygienebot/web/` | Server-rendered pages with strict security headers. |
| Detection | `src/hygienebot/detection/` | Finds a gap between what someone said and what the tracker shows, and scores the result against a scenario. |
| Command line | `src/hygienebot/cli.py` | Every command, from `demo` and `doctor` to `connect` and `serve`. |

## Rules the code follows

**One data directory.** The database, snapshots and the secret key live under one path. The code never writes anywhere else. A deploy replaces code and leaves this directory alone, so nothing the team has taught the bot is lost in an upgrade.

**One write path.** The web pages, the command line and the listener all change state through the same services, and secrets through the secret store. Nothing else writes to the database, so there is no second copy of anything to reconcile.

**Append history.** The `events` table is an append-only record of what happened, by whom and when. Today it records connection checks, saved settings, messages sent, each step of a proposal and each standup update read. It holds no message text. Later milestones add every knowledge edit, and build undo, audit and insights on it.

**Ports, not services.** Detection and the listener talk to the chat, tracker and model ports, never to Slack or Jira directly. A real connector and its stand-in implement the same port, so one scenario can drive a unit test, the demo and a live sandbox.

**Health checks say how to fix things.** A check returns a status, one plain sentence, and the fix when there is one. A check that crashes is reported as failing without repeating the error text, which could quote something sensitive.

**Time is a dependency.** Code asks a clock for the time. Tests set and advance it, so staleness and expiry rules run without waiting.

**The model is never trusted.** A model call returns output validated against a schema or raises an error. The model never chooses who receives a message and never writes to the tracker.

## Storage

One SQLite file in write-ahead-logging mode, through SQLAlchemy, with Alembic migrations. A test compares the migrations with the models, so a schema change cannot ship without its migration.

| Table | Holds |
| --- | --- |
| `meta` | Small facts about the install |
| `connections` | Each connection's settings and the result of its last health check |
| `secrets` | Encrypted tokens and keys |
| `events` | Append-only history |
| `proposals` | Each change put to a person, and what became of it |
| `channel_messages` | What the team wrote in the standup channel, notes sent to the bot directly, and the note written with a Reject, until read and for 90 days after they were written |

Datetimes are stored in UTC and always come back timezone-aware. A naive datetime is refused.

## The web shell

Pages are rendered on the server with no JavaScript. Every response carries a content security policy that allows resources only from the bot itself, and headers that forbid framing and sniffing. The Host header is checked against an allow-list, and a form post from another site is refused. The interface binds to `127.0.0.1` unless told otherwise.

Sign-in and roles arrive with the setup wizard. Until then the web shell runs only in demo mode, where there is nothing private to protect.

## The local model

The first real connector calls a local model through Ollama's own HTTP interface. Each call passes a JSON schema that the server enforces while the model writes, and the reply is validated again before anything uses it. The connector's health check makes one such call and reports the speed and how much of the model is on the GPU. A second adapter speaks the OpenAI-style interface, for OpenAI itself and for any endpoint compatible with it, hosted or local. Both adapters sit behind the same model port, so nothing else in the bot knows which one is in use. [Connections](connections.md) has the details.

## Saved connections

A connection's settings live in the `connections` table and its secrets in the `secrets` table, encrypted. `hygienebot connect` writes both through the same service and secret store the setup wizard will use, and the history records the names of what was saved, never a value. At start-up the bot builds each connector from what was saved, with environment variables on top. Settings that cannot work become a failing check that says what to correct, so a bad value never stops the bot from starting.

## Slack

The Slack connector uses Slack's own Python library for the Web API. It can say who the bot is, send a direct message, and check both of the app's tokens and its permissions. The app itself is created from a manifest the bot generates, so each workspace owns its app and its tokens. Its health check opens a Socket Mode connection, waits for Slack's greeting and closes it, which proves the path events will later travel. The checks have been run against a real workspace, and the automated tests use a stand-in for Slack's Web API. The connector can also hold a Socket Mode connection open, pass on what arrives over it, and read a channel's recent history. [Connections](connections.md) has the setup steps.

## Discord

The Discord connector fills the same chat port. It calls Discord's HTTP API with the HTTP client the bot already has, and holds one connection to Discord's gateway on a thread of its own: a greeting, a sign-in, a heartbeat, and a resume when the connection has to be replaced. A connection that stops answering heartbeats is taken for dead and replaced. The connector asks for messages in servers, direct messages and message content, and for nothing else.

A message is built from parts, each a text followed by its buttons in rows of five. A button's id and value travel in the one name Discord keeps for a button. Discord takes one answer to a press, within three seconds, so the connector gives each press to a worker thread and answers it itself: with the form, if the bot asks for one within about two seconds, and with a plain acknowledgement otherwise. It has been run against a stand-in and a local WebSocket server, not against Discord.

An install has one chat connection. The chat place is required, and whichever of Slack and Discord is set up fills it; the other is left out of the Connections list.

## The listener

`hygienebot serve` is the bot at work. It has two halves that share the database and nothing else.

The chat connection, Socket Mode for Slack or the gateway for Discord, runs on its own threads. Each event is acknowledged to the chat system first. A message, an edit or a deletion in the standup channel is then written to `channel_messages` and nothing more, so taking a message in never waits on a model. A pressed button is carried out there and then, because it needs only the chat system and Jira.

The main thread does the standing work in rounds, a few seconds apart: compare the channel's history with what is stored, send any question that could not be sent earlier, and read the update of each person who has gone quiet. Reading is where the model is called, one update at a time. A failure in a round is reported once and retried later, with a longer wait after each failure in a row. [Detection](detection.md) describes the rules.

## The GPU guard

A local model and another GPU workload cannot share one graphics card. The guard in `gpuguard/` stops the containers a person has listed, runs a command, unloads the model and starts the containers again, in that order. It talks to the `docker` command and to the model server's HTTP interface, uses only the standard library, and takes an operating-system lock so two guarded runs cannot overlap. When it cannot confirm something it refuses, or leaves a container stopped and says so. On a machine with a guard file, the local-model connector makes a call only inside a guarded run. The [GPU guard](gpu-guard.md) page describes it.

## What comes next

Milestone M0 is built and M1 is in progress. The setup wizard in the browser moved to milestone M2. The [roadmap](roadmap.md) lists every work package.
