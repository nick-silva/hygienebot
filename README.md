# Hygiene Bot

A self-hosted bot for Slack or Discord that keeps Jira in step with what the team actually says.

It listens where status is spoken (standup threads and meeting notes first, commits and builds later), compares that with the tracker and the team's own standards, and sends each owner a ready-to-apply fix by direct message. The owner accepts, edits, rejects with a note, or mutes. Nothing is written to Jira until a person says yes.

> **Status: early.** Milestone M0, the skeleton, is released as 0.1.0. Milestone M1, standup drift, is in progress. Slack is the chat system that has been run for real; the Discord connection is built and has only been run against a stand-in. With `hygienebot serve` the bot follows a team's standup channel in Slack, reads each person's update with a language model, compares it with Jira, and asks each ticket's owner by direct message: one message per person for each update, with Accept and Reject on every ticket in it. Accept moves the ticket, confirms the move and adds a comment naming who agreed. Reject closes the question and takes a note, and a question nobody answers closes after five working days. Status drift is the only gap it finds so far. A person can mute a ticket they do not want to be asked about. Editing a proposal, wider or timed mutes, Accept all and a daily cap are not built yet. All of this has been run against a real model, Jira site and Slack workspace: a post in the channel, one message about two tickets, and a press on each button. Catching up from the channel's history after time off has so far been tried only against stand-ins. The [roadmap](docs/roadmap.md) shows what exists and what comes next. "Hygiene Bot" is a working name.

## Try it in two minutes

You need [uv](https://docs.astral.sh/uv/) and git. Demo mode needs no accounts and no keys, and it makes no network calls.

```sh
git clone https://github.com/nick-silva/hygienebot.git
cd hygienebot
uv sync
uv run hygienebot demo
```

Then open <http://127.0.0.1:8321>. You will see:

- **Connections**: the three required connections (Slack or Discord, Jira and a language model), each with its status, last success and a Test button. In demo mode they are built-in stand-ins.
- **Demo team**: what a sample team said at standup, what their tracker shows, and the answers a correct bot should reach.

To check an install without opening a browser, run `uv run hygienebot demo --check`. The [quick start](docs/quickstart.md) explains each step.

## The problem

Jira drifts from reality because status is spoken in standups and written in commits, and updating tickets is a chore nobody owns. Project owners chase updates and plan from stale data. Reminder bots add noise without doing the work, so people mute them.

Two kinds of gap matter:

- **Drift.** A statement and the tracker disagree. Someone says "done" at standup and the ticket still reads In Progress.
- **Standards.** A ticket breaks the team's own rules. An epic has no target date, or a story is in progress with no estimate.

## How it will work

Every feature is one pass through the same loop.

```mermaid
flowchart LR
    S["Signals<br/>standups, notes,<br/>commits, builds"] --> C["Claims<br/>quote and source"]
    C --> G["Gaps<br/>drift and standards"]
    G --> P["Proposal<br/>DM to the owner"]
    P --> D{"Owner decides"}
    D -- "accept or edit" --> A["Action<br/>apply to Jira,<br/>confirm it landed"]
    D -- "reject with a note, or mute" --> L["Learning"]
    A --> L
    L --> K["Knowledge base"]
    K -. "informs the next pass" .-> C
```

The rules that shape it:

- **Propose, don't nag.** Every message carries a drafted fix and its evidence.
- **A person approves every change.** The bot writes to Jira only after an accept.
- **Rules where possible, a model where needed.** Deterministic rules check standards. The language model reads plain language, and code validates everything it returns.
- **One home for state.** One data directory with one SQLite file. No database server, and a deploy never touches what the team has taught the bot.
- **No inbound network.** Slack and Discord connect over an outbound socket and Jira is polled, so the bot runs behind a firewall.
- **Your own model.** A local model through Ollama, or a hosted provider with your own key.

Commercial products now ship a similar loop. This project is the open, self-hosted version, built to measure how often its proposals are right on a simulated team whose correct answers are known in advance. That measurement arrives with milestone M1. The [landscape notes](docs/prd/landscape.md) cover the prior art.

## Documentation

| Read | To |
| --- | --- |
| [Quick start](docs/quickstart.md) | Run the demo and understand what you are looking at |
| [Architecture](docs/architecture.md) | See how the pieces fit, and what exists today |
| [Security and keys](docs/security.md) | See how keys are kept out of this public repository |
| [Scenarios](docs/scenarios.md) | Write a scenario: a small world with known answers |
| [Detection](docs/detection.md) | See how a gap is found and how accuracy is measured |
| [Connections](docs/connections.md) | Connect a local model and Slack or Discord, and check them |
| [GPU guard](docs/gpu-guard.md) | Run a local model on a machine whose graphics card is shared |
| [Development](docs/development.md) | Set up, run the checks and follow the conventions |
| [Roadmap](docs/roadmap.md) | See the milestones and what is done |
| [Decision log](docs/decisions.md) | See what was decided, and why |
| [Product requirements](docs/prd/prd.md) | Read the full plan the project is built from |

## Built in the open

This project is also a demonstration of building team tooling with agentic coding. It is written with [Claude Code](https://claude.com/claude-code) from the published product requirements, with a decision log, scenario files whose answers are written before the feature they test, and a public history.

Because the repository is public from the start, [every commit is scanned](docs/security.md) for keys and personal details before it is made, before it is pushed, and again in CI.

## License

[Apache-2.0](LICENSE).
