# Scenarios

A scenario is a small world with known answers. It states where the tracker starts, what people say, and the proposals a correct bot would make. Because the answers are written down first, every run can be scored.

The same scenario files are meant to feed four things. The tests and demo mode use them today. The model evaluation and the live sandbox follow in milestone M1.

Built-in scenarios live in `src/hygienebot/scenarios/data/`. The file name is the scenario's id.

## Format, version 0

```yaml
format: 0
id: standup-done-not-moved
title: Said "done" at standup, but the ticket never moved
summary: >-
  One or two sentences that say what happens and what a correct bot does.

team:
  name: Atlas team
  workspace: Example Workspace
  channel: standup
  members:
    - {id: you, name: You, role: project_owner, viewer: true}
    - {id: priya, name: Priya, role: engineer}

tracker:
  project: {key: ATL, name: Atlas}
  workflow:
    To Do: [In Progress]
    In Progress: [In Review, Done, To Do]
    In Review: [Done, In Progress]
    Done: [In Progress]
  issues:
    - key: ATL-12
      type: Story
      summary: Retry failed imports automatically
      status: In Progress
      assignee: priya

chat:
  messages:
    - author: priya
      text: Finished the retry logic, ATL-12 is done and merged.

expected:
  proposals:
    - issue: ATL-12
      gap: status_drift
      to: priya
      change: {field: status, from: In Progress, to: Done}
      evidence: ATL-12 is done and merged
  quiet: []
```

| Field | Meaning |
| --- | --- |
| `format` | The format version. This page describes version 0. |
| `team.members` | The people in the scenario. Exactly one has `viewer: true`: the seat of the person trying the demo. Roles are `engineer`, `project_owner` and `admin`. |
| `tracker.workflow` | Each status, and the statuses an issue may move to from it. |
| `tracker.issues` | The starting state of the tracker. `assignee` is a member id, or left out. |
| `chat.messages` | What gets said in the team's channel, in order. `day` defaults to 1. |
| `expected.proposals` | What a correct bot proposes: the issue, the kind of gap, who is asked, the change, and the words that justify it. |
| `expected.quiet` | Issues that are mentioned but must draw no proposal. A good scenario has at least one. |

Gap kinds are listed in `src/hygienebot/scenarios/schema.py`. Version 0 can express status changes. Other kinds of change are added as the detectors that produce them arrive.

## What is checked when a scenario loads

The format is strict on purpose. A typo must not turn into a test that silently proves nothing. A scenario is rejected when:

- a message is written by someone who is not a member;
- an issue is assigned to someone who is not a member, has a status the workflow does not know, or belongs to another project;
- an expected proposal names an unknown issue or person;
- an expected change starts from a status the issue is not in, or makes a move the workflow does not allow;
- the evidence is not a word-for-word quote from one of the messages;
- an issue appears in both the proposals and the quiet list;
- there is not exactly one viewer;
- there is a field the format does not know.

The error names the file and the reason.

## Writing a good scenario

- **Use invented people and projects.** First names only, and nothing that could be a real person, company or ticket.
- **Write the answers before the feature.** A scenario is a promise about behavior.
- **Include a decoy.** One update that matches the tracker, so the bot is tested on staying quiet as well as on speaking up.
- **Write the awkward cases.** Two tickets in one sentence, a "done" that means "in review", work nobody ticketed. These are where a bot earns or loses trust.
- **Quote exactly.** The evidence must appear in a message character for character.

Run `uv run pytest tests/test_scenarios.py` after adding one. Every built-in scenario is loaded and checked there.
