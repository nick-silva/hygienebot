# Hygiene Bot: product requirements

Draft v0.1 · 2026-11-30 · Nick Silva

> This is the document the project is being built from. It describes the whole plan, most of which is not
> built yet. The [roadmap](../roadmap.md) tracks what exists today, and the [decision log](../decisions.md)
> records what has been settled since. "Hygiene Bot" is a working name.

## Summary

This bot closes the gap between what a team says and what Jira shows. It listens where status is spoken (standup threads, meeting notes, commits, builds), compares that with the tracker and the team's own standards, and sends each owner a ready-to-apply fix by Slack DM. The owner accepts, edits, rejects with a note, or mutes.

Commercial products now ship a similar loop. This project is the open, self-hosted version, built to measure how often its proposals are right.

It is written from scratch and published as open source. Four things shape the design:

- **Setup is a product feature.** One container, a setup wizard, and three required connections: Slack, Jira and an LLM. Target: first proposal within 15 minutes of starting the container.
- **Connections are tiered.** Required connections make the bot work. Optional ones (documents, GitHub, build pipelines) each unlock named features and can be added later.
- **Knowledge has one home.** Team knowledge lives in a data directory beside the bot, not inside the deploy. People edit it in a built-in web interface and the bot learns into the same store, so there is nothing to synchronize. No database server is needed.
- **Project managers can see what the bot does.** The same web interface logs every proposal and its outcome, and reports how often suggestions land.

The project has two audiences: teams who might run it, and people interested in how it was built. It ships with a simulated team, so anyone can watch it work without connecting anything.

## Decisions

These decisions were settled by November 30, 2026, and positioning is a working assumption. The [decision log](../decisions.md) continues from here.

| Decision | Outcome | Status |
| --- | --- | --- |
| 1. Storage | One embedded SQLite file in the data directory. It runs inside the bot's own process, with no separate server and no network hop. | Decided |
| 2. Language | Python. The maintainer knows it best, and server-rendered pages remove the one-language argument for TypeScript. | Decided |
| 3. What ships first | Standup drift. Standards, learning, insights and code signals follow on the roadmap. | Decided |
| 4. Who writes to Jira | A dedicated bot account. Per-user OAuth may be offered later as an option, never as the default. | Decided |
| 5. Team-wide memory | Open to the whole team and active at once. The project owner is notified of every change and can undo it, and the author is told when that happens. | Decided |
| 6. Test team | A simulated team in a free sandbox, with the correct answers known in advance. | Decided |
| 7. Positioning | The open, self-hosted, measured version of a loop that vendors now ship. The landscape notes name the closest products. | Working assumption |
| 8. Persona accounts | Five alias accounts in Slack and Jira, created once by hand. | Decided |
| 9. Test model | A local model through Ollama for all development and testing. The published product also accepts an API key for hosted models. | Decided |
| 10. Commit reading | Through a GitHub connector in M5. An MCP server stays optional. | Decided |
| 11. Competitor comparison | A simple comparison from public documentation at the v1.0 release. No hands-on trials of other products. | Decided |
| 12. Sharing the GPU | A local-model run gets the GPU to itself. Containers listed as sharing it are stopped first and started again afterwards, the run is refused while one of them is in the middle of a job, and the model is unloaded when the run ends. | Decided |
| 13. Repository | Public from the first commit. Every commit is treated as public: keys live outside the repository, and commits, pushes and CI are scanned for secrets and personal details. | Decided |
| 14. Documentation | A quick start, reference documentation and this document live in the repository and are updated with the code. | Decided |

## Problem and landscape

Jira drifts from reality because status is spoken in standups and written in commits, and updating tickets is a chore nobody owns.

The cost lands on project owners. They chase updates, plan from stale data, and report status they cannot fully trust. Reminder bots add noise without doing the work, so people mute them.

Two kinds of gap matter:

- **Drift.** A statement and the tracker disagree. Someone says "done" in standup and the ticket still reads In Progress.
- **Standards.** A ticket breaks the team's own rules. An epic has no target date, or a story is in progress with no estimate.

**Landscape.** The proposal loop is already on sale, so it cannot be this project's contribution. Research on November 30, 2026 found three products that propose changes to existing Jira issues from what a team said. Descriptions are vendor claims, and nothing was tested hands-on.

| Tool | Kind | What it does | What it leaves open |
| --- | --- | --- | --- |
| [Troopr](https://www.troopr.ai/ai-scrum-assistant) | Hosted, free for 10 seats | Proposes status, assignee, due-date and link changes to the issue's owner, who confirms in one tap. Keeps a memory users can review. | No mute, per-issue-type standards, outcomes dashboard or own LLM key is documented. Self-hosting is Enterprise only. |
| [Telos](https://telos-ai.org) | Hosted, $250 a month for 15 users | Reads meetings and Slack, then sends a batch of proposed changes with a before and after view | Proposals go to one reviewer in a batch, as far as its pages show. No free tier. |
| [Atlassian](https://support.atlassian.com/loom/docs/get-ai-suggested-work-item-updates-from-loom-meetings-in-jira/) | Built into Jira | Suggests issue updates after a Loom-recorded meeting, with accept and discard. Flags stale work through scheduled rules and agents. | Loom recordings only, shown inside Jira. Nothing asks each owner in Slack. AI usage is metered from December 3, 2026. |
| [Spinach AI](https://www.spinach.ai/blog/best-ai-jira-automation-from-calls) | Hosted | Creates tickets from meetings on five call platforms | Its page says it links an existing ticket when a spoken ticket ID is detected. |
| [mySlackAgent](https://github.com/omerm55/mySlackAgent) | Public repository | Polls JQL triggers and DMs the owner with Yes, No and Reply | It has no license file, so it cannot be reused. It needs Postgres. |

**Where this project is still alone.** No product or open-source project found documents these five together:

1. Team standards and what the owner said, joined in one drafted change.
2. Accept, edit, reject with a note, and mute in one DM.
3. A record of every proposal and its outcome.
4. Open source and self-hosted, in one file, on the team's own LLM key.
5. A team memory with history and undo.

**Measured accuracy.** No vendor found publishes how often its proposals are right. A simulated team with known answers can score every proposal, so measured accuracy is this project's most distinctive output.

The full comparison, the mechanisms to borrow and the component review are in the [landscape notes](landscape.md).

## Goals, non-goals and success metrics

The goal is a tracker that matches reality without anyone being nagged: owners approve fixes the bot has already drafted.

**Goals**

1. Detect drift between what was said and what Jira shows, and violations of the team's own standards.
2. Route each gap to its owner: the assignee for a task, the project owner for anything project-level.
3. Make the fix one click. Every proposal carries its evidence and applies itself on accept.
4. Stay quiet. Batch, respect mutes, and hold back low-confidence guesses.
5. Reach a first proposal within 15 minutes of starting the container.
6. Learn from corrections, with people able to see and undo what was learned.
7. Show project managers what was proposed and what happened to it.
8. Work on any Jira Cloud site, with its own fields and workflows, and with any major LLM provider.
9. Stand as a public demonstration of team tooling built with agentic coding. A reviewer can watch it work on a simulated team within five minutes, with no credentials.
10. Measure and publish accuracy. Every proposal on the simulated team is scored against known answers, by gap type.

**Non-goals for v1**

- A hosted service. Each install is self-hosted and serves one Slack workspace.
- Changes without consent. Nothing is written to Jira until a person accepts it.
- A standup tool or meeting recorder. The bot reads standups; it does not run or transcribe them.
- Individual performance tracking. Reporting is by team and project.
- A question-answering chatbot over Jira.
- Other trackers and chat tools. Jira Cloud and Slack only, behind interfaces that leave room for more.
- Jira Data Center. Atlassian [ended sales](https://www.atlassian.com/blog/announcements/atlassian-ascend) to new customers on March 30, 2026 and ends the product on March 28, 2029.
- Matching commercial products on breadth. This is a focused, working demonstration first.

**Success metrics.** Quality is measured on the simulated team, using the local test model. Targets are starting points to calibrate.

| Metric | Target | Measured by |
| --- | --- | --- |
| Time to first proposal, real connections | 15 minutes or less from a clean machine | Timed setup run |
| Time to first proposal, demo mode | 5 minutes or less, with no credentials | Timed run |
| Precision | 90% or more of proposals on the scenario set are correct | Evaluation run |
| Recall | 70% or more of planted gaps are found | Evaluation run |
| Wrong-ticket rate | Under 5% of proposals name the wrong issue | Evaluation run |
| Hands-on acceptance | 70% or more accepted or edited by the maintainer across a two-week simulated story | Proposal log |
| Regression safety | The scenario set runs on every prompt or model change | CI history |

If a real team adopts the bot, the field measures under Insights apply: acceptance, response, mute rate, drift latency and standards compliance.

## Users and roles

Three roles use the bot, and one person often holds two of them. A fourth, the reviewer, only evaluates it. Members of a live install sign in with their Slack identity, so there are no separate accounts to manage.

| Role | Typically | What they do | Where |
| --- | --- | --- | --- |
| Admin | Whoever runs the container: a tech lead, engineering manager or IT | Connects Slack, Jira and the LLM. Creates teams. Manages connections, budget and backups. | Setup wizard, web interface |
| Project owner | Product manager or lead who owns a project or epic | Keeps the project brief and standards current. Receives project-level proposals. Watches knowledge changes. Reads activity and insights. | Web interface, Slack DM |
| Engineer | Assignee of tasks, stories and bugs | Receives task-level proposals. Accepts, edits, rejects with a note, or mutes. Adds to team memory. Sets personal preferences. | Slack DM, App Home tab |
| Reviewer | An engineering lead, a peer, or a team weighing the idea | Runs demo mode, watches the simulated team, and reads how the project was built | Demo mode, README |

Permissions follow the roles. An admin sees everything. A project owner manages the brief, standards and activity for their own teams. Any team member can add or change team-wide memory, and the owner is told. Every member sees their own proposals, their own mutes, and what the bot has learned about them.

## Product principles

These ten rules settle the trade-offs in every section below.

1. **Propose, don't nag.** Every message carries a drafted fix. The bot never sends a bare complaint.
2. **A person approves every change.** In v1 the bot writes to Jira only after an accept.
3. **Evidence with every claim.** A proposal quotes the statement, links its source, and shows the current Jira value.
4. **Attention is the scarce resource.** Batch, respect mutes, and drop low-confidence guesses. A muted bot has failed.
5. **Route to the owner.** Task gaps go to the assignee. Project gaps go to the project owner.
6. **Jira and Slack stay the source of truth for what they already know.** The knowledge base stores only what they do not: standards, project context, aliases, preferences and learned facts.
7. **One home for state, one write path.** A deploy ships code and never touches knowledge.
8. **No inbound network.** Slack connects over an outbound socket, and Jira and GitHub are polled, so the bot runs behind a firewall. Only teammates need to reach the web interface.
9. **Rules where possible, a model where needed.** Deterministic rules check standards. The LLM handles language, and code validates its output against a schema and live Jira state.
10. **Memory is transparent.** Everything learned is visible, sourced, editable and removable.

## Core loop

Every feature is one pass through the same loop: hear a statement, find the gap, draft the fix, let the owner decide, apply it, and learn from the answer.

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

Read from Signals. An accept or an edit applies the change, a reject note goes straight to learning, and what is learned informs the next pass.

Each stage makes a guarantee the next one relies on:

- **Claims carry evidence.** A claim without a quote and a source link is dropped.
- **Issues are matched, not guessed.** Candidates are the speaker's own issues, recently active issues in the team's projects, and keys named outright. Below a confidence threshold the bot asks which issue was meant.
- **Jira is re-read twice.** Once before sending and once before applying. If the gap has already closed, the proposal resolves itself.
- **Nothing repeats.** A fingerprint of issue, gap type and suggested change stops the same proposal being sent again, including after a reject.
- **Output is typed.** The LLM returns a proposal in a fixed schema. Code checks every field and transition against what Jira allows before a person sees it.

## Connections

Three connections are required and everything else is optional. The bot is fully useful with only Slack, Jira and an LLM key.

**Required**

| Connection | The admin provides | Why this method |
| --- | --- | --- |
| Slack | A Slack app created from a prefilled [manifest link](https://docs.slack.dev/app-manifests/configuring-apps-with-app-manifests), then its bot token and app-level token | [Socket Mode](https://docs.slack.dev/apis/events-api/using-socket-mode/) delivers events and button clicks without a public URL. |
| Jira Cloud | Site URL, account email and [API token](https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account/), ideally for a dedicated bot account | Three fields and no app registration. Token traffic sits outside the [points-based quotas](https://developer.atlassian.com/cloud/jira/platform/rate-limiting) applied to OAuth apps since March 2, 2026. |
| LLM | Provider, API key and model | Anthropic, OpenAI, Google, Amazon Bedrock, Azure, or any OpenAI-compatible endpoint, which covers local models. The one hard requirement is schema-constrained output. |

Three platform facts shape these choices:

- **Each workspace creates its own Slack app.** Slack [cut history reads](https://docs.slack.dev/changelog/2025/05/29/rate-limit-changes-for-non-marketplace-apps) to 1 request per minute for commercially distributed apps outside its Marketplace, and exempted internal customer-built apps. Slack's page does not define that term, so this reading is unconfirmed. The bot is event-driven either way and reads history only to catch up.
- **Jira API tokens expire within 365 days.** The bot records the expiry date, warns the admin 30 days ahead, and reports a dead token plainly instead of going quiet.
- **Service accounts use a different address.** Atlassian [service accounts](https://support.atlassian.com/user-management/docs/manage-api-tokens-for-service-accounts/) (five free per organization) hold scoped tokens that must call `api.atlassian.com/ex/jira/{cloudId}`. The connector supports both address forms.

**Other ways to connect Jira.** The API token is the default. Three alternatives are worth knowing.

| Method | Setup | Changes appear in Jira as | Status |
| --- | --- | --- | --- |
| API token on a bot account | 3 fields | The bot, with a comment naming who accepted | v1 default |
| Service account with a scoped token | An organization admin creates the account | The service account | v1, same connector |
| OAuth 2.0 per user | The install registers an OAuth app and each user connects once | The person who accepted | Possible later as an option, never the default. |
| [Atlassian Rovo MCP server](https://github.com/atlassian/atlassian-mcp-server) | OAuth 2.1, or an API token if an organization admin enables it | Depends on the credential | Not for the core path. It is built for interactive clients and gives less control over polling and typed writes. |

**Optional.** Each one unlocks named features and can be added at any time.

| Connection | Unlocks | Method |
| --- | --- | --- |
| Confluence | Project documents as knowledge sources | The same Atlassian credential |
| Google Drive | Project documents and meeting-notes documents | An OAuth client or service account the admin creates |
| Notion | Project documents | Integration token |
| GitHub | Commit and pull-request signals, and work that has no ticket | Fine-grained token or GitHub App, polled |
| Build pipelines | Build and deploy signals, GitHub Actions first | The GitHub credential |
| Any MCP server | Long-tail knowledge sources | Per server |

File upload and pasted text need no connection and are always available.

**Connector model**

- A connector declares its category, whether it is required, its auth methods, a config schema, the capabilities it provides, and a health check.
- The setup form for each connector is generated from its config schema.
- Features declare the capabilities they need. The interface shows what each missing connection would unlock.
- A failing optional connection disables only its own features and alerts the admin.
- The Connections page shows status, last success, a Test button, and the exact fix for common failures such as a missing Slack scope.
- Every connector works by polling or outbound socket. Webhooks are an optional speed-up where a public URL exists.

## Setup and onboarding

Setup is one command and a short wizard, and the target is a first proposal within 15 minutes.

1. **Start the container.** One `docker run` with one volume for data. The log prints the wizard's address and a one-time setup code.
2. **Connect Slack.** The wizard builds the app manifest and opens Slack's create-app page with it prefilled. The admin installs the app and pastes two tokens. The wizard checks the scopes and opens the socket.
3. **Connect Jira.** Site URL, email and token. The wizard checks the login and the bot's permissions on the projects chosen in step 5.
4. **Connect an LLM.** Pick a provider, paste a key, keep or change the default model. The wizard runs a test call that must return valid structured output.
5. **Describe the first team by pointing, not typing.** Pick the team's Slack channel and its Jira project or board. The bot imports members, matches Slack and Jira identities, reads issue types, fields and workflows, and drafts starter standards from how the team already works.
6. **Run in shadow mode.** The bot analyzes recent days and shows what it would have sent. Nobody is messaged. The admin tunes the result, then switches the team live.

**Requirements**

- **Environment variables work too.** Any required secret can be supplied as an environment variable, and the wizard skips that step. This supports deploy templates and infrastructure as code.
- **Deploy targets.** Docker Compose first. Templates follow for hosts that offer a persistent volume. A `doctor` command re-runs every connection check from the command line.
- **Identity matching has a fallback.** Matching is by email. Where Jira hides emails, unmatched people appear in a short list to match by hand, and the bot can ask each person by DM to confirm their Jira account.
- **Standards start from evidence.** The wizard proposes rules the team already mostly follows. For example: "Most of your epics have a target date. Require it?"
- **Going live is announced.** The bot posts once in the team channel: what it reads, what it will send, and how to mute it.
- **Demo mode.** A built-in sample team with fake Jira and Slack data lets anyone try the product, and lets contributors develop without credentials.
- **The wizard is honest about Slack.** Creating the app is the longest step, and some workspaces require an admin to approve it. The wizard says so up front.

## Knowledge base and intake

The knowledge base holds only what Jira and Slack cannot tell the bot, and people edit all of it in the web interface.

| It holds | Example | First filled by |
| --- | --- | --- |
| Teams and people | Members, roles, Slack-to-Jira identity, working hours | Import from the Slack channel and Jira |
| Projects | Owner, Jira scope, brief, milestones, aliases such as "the auth migration" for PROJ-123 | Jira import, plus a brief the bot drafts |
| Standards | Required fields by issue type, freshness limits, conventions | Templates and the team's current practice |
| Notes | Standup notes and thread captures by team and date | Slack threads, paste, upload or DM |
| Sources | A linked file, URL or Confluence page | The project owner |
| Memory | Learned facts with their source and scope | The bot, with people in control |

Membership, issue ownership, field definitions and workflows are not stored as knowledge. The bot reads them from Slack and Jira and caches them.

**Project brief.** Each project has a one-page living brief: goals, requirements, scope, milestones, owners, decisions and glossary. The bot drafts it from Jira and linked sources, and the owner edits it. When a source changes, the bot proposes an edit to the brief and never rewrites it silently.

**Standards in plain English.** The owner writes "Epics need an owner, a target date and a description." The bot turns that into a structured rule and shows which current issues would fail before the rule is saved. A v1 rule can express:

- Scope: project, issue type, status, or a JQL filter.
- Required fields, using the site's own field names as discovered from Jira.
- Freshness: no update for a set number of days in a given status.
- Consistency: an open child under a closed parent, or work in progress with no assignee.
- Routing: assignee or project owner, and whether the bot drafts a value or only asks.
- Exceptions, such as "spikes need no estimate."
- A mode: report only, or propose. New rules start in report-only mode.
- An ID and a version, so every proposal names the rule behind it.

A team starts with 5 to 10 rules, the range Swarmia advises for working agreements.

**Intake.** Information enters five ways: import from Jira and Slack, paste or upload, a linked source, telling the bot in Slack to remember something, and reject notes.

**Pages**

| Page | Purpose | Used by |
| --- | --- | --- |
| Connections | Status, test and fix for every connection | Admin |
| Teams | Members, identity matches, hours, and whether the team is in shadow, live or paused | Admin, owners |
| Projects | Brief, scope, owners, aliases, sources | Owners |
| Standards | Rules, templates and the failing-issues preview | Owners |
| Notes | Standup notes by date, with what the bot extracted | Owners, members |
| Memory | Learned facts to approve, edit, expire or delete | Owners; members for their own |
| Activity | Every proposal, its evidence and its outcome | Owners; members for their own |
| Insights | Rates and trends | Owners |
| Settings | Models, budget, quiet hours, retention, backup and export | Admin |

Every edit is versioned with who, when and what changed, and can be reverted.

## Signals

A signal is any place where someone states the status of work. The first release reads Slack standup threads and submitted notes; commits and builds come later.

| Signal | How it arrives | What the bot takes from it | Milestone |
| --- | --- | --- | --- |
| Async standup thread | Slack events from the team's standup channel | Each person's update, split into claims | M1 |
| In-person standup notes | Pasted or uploaded on the Notes page, or sent to the bot by DM | Claims attributed to named people | M1 |
| Jira change history | Polling | Proof that a gap closed, and staleness | M1 |
| A flagged message | A message shortcut, "Check this against Jira," on any Slack message | One-off claims | M2 |
| A DM to the bot | "PROJ-123 is done and the SSO date moved to Friday" | Self-reported claims, proposed back at once | M2 |
| Commits and pull requests | GitHub, polled | Issue keys, merged work, and work that matches no ticket | M5 |
| Build and deploy results | GitHub Actions first | A failing main branch, or a deploy that contains an issue | M5 |

**Requirements**

- **Standup detection is configured, not guessed.** Each team names its standup channel and says whether updates are replies under a daily post or top-level messages.
- **Analysis waits for the standup to settle.** The bot processes a thread after a quiet period or at a set time. Each person gets one digest, not a message per sentence.
- **Notes need attribution.** The bot maps names in pasted notes to people. Lines it cannot attribute go back to the submitter to fix.
- **Downtime loses nothing.** On restart the bot reads channel history from its last saved position.
- **Reading is opt-in.** The bot reads only channels it was invited to and configured for, and its own DMs.
- **Raw text expires.** Raw notes are kept 90 days by default. Extracted claims and proposals are kept. Both periods are configurable.
- **Commits match by key first.** Commit and pull-request text is matched to issues by key, then by content under the same confidence threshold as speech.
- **Builds raise project-level gaps.** A main branch that stays red past a threshold with no ticket goes to the project owner. A deploy that contains an issue prompts its release status.

## Gap detection

Two detectors feed one proposal queue. Deterministic rules catch standards gaps, and the LLM catches drift between statements and Jira.

| Gap | Example | Detector | Goes to | Suggested fix |
| --- | --- | --- | --- | --- |
| Status drift | Said "done"; the ticket reads In Progress | LLM | Assignee | Transition the issue |
| Untracked work | Said "spent yesterday on the flaky deploy"; no ticket exists | LLM | Speaker | Create a prefilled issue, or link an existing one |
| Unrecorded blocker | Said "blocked on vendor keys"; nothing in Jira | LLM | Assignee | Flag the issue and add a comment |
| Date or scope slip | Said "slipping to next sprint"; due date unchanged | LLM | Assignee, or owner for an epic | New date or sprint |
| Ownership change | Said "Sam is taking this over"; assignee is Priya | LLM | Current assignee | Reassign |
| Missing required field | Story in progress with no estimate | Rule | Assignee | A drafted value where one can be inferred, otherwise a prompt |
| Stale issue | In Progress, untouched for 10 days, never mentioned | Rule | Assignee | Confirm status or transition |
| Inconsistent hierarchy | Every child done; the epic is still open | Rule | Project owner | Close the epic |
| Project drift | Brief says launch December 15; epic target is January 10 | LLM | Project owner | Change the date in Jira, or edit the brief |
| Uncovered requirement | Brief lists single sign-on for launch; no epic or story covers it | LLM | Project owner | Create the epic or story, or mark it out of scope |
| Code drift | Pull request merged for PROJ-123; ticket still In Progress | Rule, then LLM | Assignee | Transition the issue |

**Requirements**

- **Rules need no LLM.** They run on a daily sweep and when Jira changes. They are cheap, predictable and explainable.
- **The LLM has three jobs.** It extracts claims from text, matches claims to issues, and drafts the wording and values of a fix. It never chooses recipients and never writes to Jira.
- **Confidence gates every drift proposal.** Below the threshold the bot asks a clarifying question or stays silent. Thresholds are set per team and start conservative.
- **Jira's own rules are respected.** The bot proposes only transitions the workflow allows from the current status, and only fields the issue lets it edit. It drafts any field a transition requires into the proposal, so Accept cannot fail on a missing field.
- **Applied means confirmed.** The bot reports a change as applied only after Jira confirms it.
- **Custom fields are discovered.** The bot reads field definitions per project and issue type, so rules name fields the way the team does.
- **Every gap has an owner.** An unassigned issue goes to the project owner.
- **Contradictions are shown, not resolved.** When two statements disagree, the proposal quotes both and asks.
- **Code signals are conservative.** A commit or pull request prompts a status change only when its author is the assignee and the issue was recently in progress.
- **An evaluation set guards quality.** A fixed set of standups, Jira states and expected proposals runs on every prompt or model change. A release ships only if precision on that set holds.
- **Spend is capped.** A fast model extracts and a stronger model drafts. Each team has a daily token budget. When it runs out, rules keep working and drift analysis pauses with an alert.

## Proposals in Slack

A proposal is one DM that shows what was said, what Jira shows, and the exact change, with four choices: accept, edit, reject with a note, or mute.

> **Hygiene Bot** `APP` 9:42 AM
>
> **ATL-12 may be done**
>
> You said in #standup this morning: *"ATL-12 is done and merged."*
> Jira shows: **In Progress**
> Suggested change: move ATL-12 to **Done**
>
> `Accept` `Edit` `Reject with a note` `Mute`

The message leads with the evidence, shows one change, and keeps every choice one click away.

| Action | What happens | Then |
| --- | --- | --- |
| Accept | The bot re-reads the issue, applies the change, and comments in Jira with the source and who accepted | The DM updates to show the result. If Jira refuses, the bot explains why and asks for any missing field. |
| Edit | A modal opens with the proposed values, which the owner changes before applying | Logged as accepted with edits |
| Reject with a note | A modal asks for the real status | The bot replies in the thread with a revised proposal or a question. A note that states a general rule becomes a memory candidate. |
| Mute | The owner picks a duration (1 day, 3 days, 1 week, a custom number of days, or forever) and a scope (this issue, this kind of suggestion, this project, or everything) | The mute appears in the App Home tab with an unmute button |

The owner can also reply in the DM thread in plain language, such as "it's in review, and move the date to Friday." The bot answers with a revised proposal to confirm.

**Staying out of the way**

- **Digest by default.** After a standup each person gets one message listing their suggestions, each with its own buttons, plus Accept all. The message updates in place as items are answered.
- **Silence when nothing is due.** No message is sent to say there is nothing to do.
- **Working hours only.** Sending follows the person's Slack time zone and Do Not Disturb setting.
- **A daily cap.** No more than two proactive messages per person per day by default. The rest roll into the next digest.
- **No reminders by default.** An unanswered proposal expires after five working days. A team can opt in to a short reminder ladder that stops on its own.
- **Mutes belong to the person.** Admins cannot override a personal mute and see only counts. A mute can carry a reason, which feeds the reject-reasons report.
- **No echo.** The bot stays quiet about changes the official Jira app for Slack already announces.
- **Team pause.** An admin can pause a whole team for holidays or a release freeze.
- **App Home tab.** Open suggestions, active mutes and personal preferences live there.

**Project-level proposals** go to the project owner in the same format. Where the target is a document outside Jira, v1 offers the suggested text to copy. It applies changes directly only to Jira and to the project brief.

**Proposal states**

| State | Meaning | Counts as |
| --- | --- | --- |
| Drafted | Detected and waiting for the next send window | Not yet sent |
| Sent | Delivered and unanswered | Open |
| Applied | Accepted, with or without edits, and written to Jira | Success |
| Self-resolved | The owner fixed Jira directly after the DM | Success |
| Rejected | Declined, with or without a note | Miss, and a learning input |
| Muted | Silenced by scope and duration | A health signal for the bot |
| Expired | No answer within the window | No response |
| Failed | Accepted, but Jira refused the write | Error |

## Learning and memory

The bot learns by adding sourced facts to a separate memory layer that people can see and overrule. It never edits curated knowledge on its own.

| Kind | Example | Scope | Lifetime |
| --- | --- | --- | --- |
| Alias | "The importer" means PROJ-204 | Project | Until the issue closes |
| Convention | "Done" at standup means code complete, so move to In Review | Team | Until changed |
| Routing | Dana owns the epics in PLAT, whatever the reporter field says | Project | Until changed |
| Exception | Spikes need no estimate | Team | Until promoted to a standards rule |
| Fact | Launch moved to January 15, decided at standup on November 28 | Project | Until superseded |
| Preference | Alex wants one digest at 4 pm | Person | Until changed |
| Availability | Sam is out December 1 to 5 | Person | Expires on its end date |

**How a memory is created**

1. **From a reject note or DM reply.** The bot restates what it understood and asks: remember for me, remember for the team, or don't remember.
2. **From an instruction.** Someone tells the bot "remember that..." in a DM or through a message shortcut.
3. **From a pattern.** After three rejections for the same reason, the bot proposes a convention or an exception.
4. **From the web interface.** An owner adds it directly.

**Who can write.** Team-wide memory is open to the whole team. Anyone can add or change one, in Slack or on the Memory page, and the change is active at once. A personal memory belongs to its person and notifies nobody.

**Owner oversight**

- The project owner is told of every change to team knowledge: who made it, what it said before and after, and where it came from.
- By default these arrive as one digest a day per project. The owner can switch to immediate notices.
- Every entry carries an Undo button, and one click restores the previous version.
- When a change is undone, the bot tells its author who undid it, with the owner's note if there is one.
- Authors can undo their own changes.

**Rules**

- **Every memory has a source.** It records the statement, kind, scope, a link to where it came from, who wrote it, and an optional expiry.
- **People outrank the bot.** Where a memory conflicts with a brief or a standard, the curated text wins. The conflict appears on the Memory page for an owner to settle.
- **Memory is a layer, not an edit.** To change a brief or a standard, the bot proposes the edit and an owner accepts it.
- **The bot's guesses need a person.** A memory the bot infers becomes active only when a team member confirms it.
- **Consolidation keeps it small.** Each week the bot proposes folding settled memories into a brief or a standards rule. Accepted ones are marked consolidated.
- **Everything is reversible.** Any memory can be edited, expired or deleted, and every version is kept. The Activity page shows which memories shaped each proposal.
- **Personal stays personal.** Preferences and availability are visible to that person and used only for their own proposals.

**How memory is used.** For one person's update on one project, the prompt carries the team's conventions, the project brief with its active memories, and that person's preferences. At team scale this fits in the prompt, so no vector index is needed. Full-text search covers long source documents.

## Insights for project managers

Project managers get two views: an activity log of every proposal, and insights that show whether suggestions land.

**Activity**

- One row per proposal: when, team, project, issue, gap type, recipient, state and time to answer.
- Each row opens to the quoted statement and its source, the Jira values before and after, any reject note, and the thread that followed.
- Each row also shows what the bot knew when it proposed: the brief version and the memories it used.
- Filters cover team, project, person, gap type, state and date. Rows export to CSV.

**Insights**

| Measure | Definition | It answers |
| --- | --- | --- |
| Accuracy on the scenario set | Precision and recall by gap type, from the latest evaluation run | Is the bot right, against known answers? |
| Acceptance rate | Applied, divided by applied plus rejected | Do people agree with suggestions? |
| Rubber-stamp check | Share of accepts made within seconds of delivery, or through Accept all | Are people reading before they accept? |
| Response rate | Answered, divided by sent | Is the bot being read? |
| Time to answer | Median time from sent to answered | Is answering easy? |
| Self-resolved share | Self-resolved, divided by sent | Do nudges work without a click? |
| Mute rate | People with an active mute, divided by recipients, by scope | Is the bot annoying? |
| Standards compliance | Issues passing every rule, divided by issues in scope, per project over time | Is hygiene improving? |
| Drift latency | Median time from a statement to the matching Jira change | Does Jira track reality? |
| Open gaps | Current gaps by project and type, sent or not | What is out of date now? |
| Reject reasons | Reject and mute notes grouped by theme | What should change in standards or memory? |
| LLM spend | Tokens and estimated cost by team and day | Is it within budget? |

Every measure breaks down by team, project, gap type and week.

**Weekly summary.** A project owner can opt in to one DM a week with the counts for their projects and the open project-level gaps.

**Privacy default.** Insights aggregate by team and project. The activity log names recipients so owners can follow up, but there is no per-person ranking, and personal rates are shown only to that person.

## Storage without a database server

The bot learns and remembers without a database server. It needs one durable data directory, one embedded SQLite file inside it, and a rule that deploys never carry knowledge.

**Why file-based designs get fragile.** A common first design keeps knowledge in two places with two lifecycles. Each deploy rebuilds a JSON file from source documents, while the running bot learns into its own copy. Every deploy then forces a merge between them. The fix is one copy, not better synchronization.

```mermaid
flowchart TB
    subgraph before["Two copies, two lifecycles"]
        direction LR
        docs["Source documents"] -- "rebuilt on every deploy" --> json["JSON file inside the deploy"]
        bot["Running bot"] -- "learns into" --> copy["Its own copy"]
        json <-. "merged on every release" .-> copy
    end
    subgraph after["One copy, one write path"]
        direction LR
        web["Web interface"] --> svc["One service layer"]
        chat["Slack handlers"] --> svc
        learn["Learning step"] --> svc
        svc --> db[("One SQLite file<br/>in the data directory")]
        image["Container image:<br/>code only"] -. "never touches" .-> db
    end
```

With two copies, each deploy rebuilds one while the running bot writes another, so every release needs a merge. With one, the image holds only code, and every writer goes through one path into one file.

**What has to be stored.** Five kinds of state, with different needs:

| State | Examples | Writes | Needs |
| --- | --- | --- | --- |
| Curated knowledge | Briefs, standards, identity matches | A few a week | History, readable text, portability |
| Learned memory | Aliases, conventions, facts | A few a day | Source, approval, expiry |
| Operational state | Proposals, mutes, repeat-prevention fingerprints, sync positions, job queue | Many a day | Transactions. Nothing lost, nothing sent twice. |
| Raw signals | Notes, thread captures, Jira cache | Append-only | Retention and search |
| Activity history | Every proposal event | Append-only | Aggregate queries for insights |

The first two could live in plain files. The last three are what break file-based designs: a lost mute or a proposal sent twice is a product failure.

**Options considered**

| Option | Setup cost | Good at | Breaks down when | Verdict |
| --- | --- | --- | --- | --- |
| Plain files in the data directory | None | Readable, diffable knowledge | Operational state needs atomic updates and queries, and you end up writing a database | Export format, not the store |
| A git repository as the store | A remote and a credential | History and review by pull request | Every button click becomes a commit, and a failed push is the old sync problem again | Optional mirror, later |
| Object storage with JSON files | A bucket and a key | Function-style hosting | There are no queries, and concurrent writes need care | Backup target only |
| State kept in Jira or Slack | None | Nothing to host | Rate limits, size limits and permission coupling get in the way | No |
| **Embedded SQLite, one file** | A mounted volume | Transactions, queries, full-text search, one unit to back up | More than one bot instance must write at once | **Recommended** |
| A database server such as Postgres | Provisioning, credentials, cost | Several instances and very large installs | It is the setup cost this project exists to avoid | Optional adapter, later |

SQLite is a database, but not one anybody sets up. It is a library inside the bot that writes one file. Its authors [put it this way](https://sqlite.org/whentouse.html): "SQLite does not compete with client/server databases. SQLite competes with fopen()."

**Design rules**

1. **Store less.** Membership, ownership, fields and workflows are read live from Slack and Jira. Most of what a hand-built knowledge file would hold never needs to be stored.
2. **One data directory.** The SQLite file, uploaded originals, snapshots and the secret key live under one mounted path. The container image holds code only.
3. **One write path.** The web interface, the Slack handlers and the learning step all write through the same service layer. There is no second copy to reconcile.
4. **Three layers, never merged in place.** People write curated knowledge. The bot writes memory, with approval. The system writes operational state. Reads combine them, and curated text wins a conflict.
5. **Prose where the model reads, structure where code acts.** Briefs, notes and memories are Markdown with light metadata. Identity matches, rules, proposals and mutes are typed rows.
6. **Append history.** Every knowledge edit and proposal event is kept as a revision. That gives undo, audit and the insights data without extra work.
7. **Seed, don't sync.** Optional seed files load on first run or by command. They never overwrite what the store already holds.
8. **Export is a feature.** One command writes all knowledge as a folder of Markdown and YAML, and reads it back. That folder is the git-friendly backup and the migration path.
9. **Backups are built in.** A nightly snapshot, an optional copy to S3-compatible storage, and a download button. [Litestream](https://litestream.io/) is the documented route to continuous replication.
10. **Storage sits behind an interface.** A Postgres adapter can follow for installs that want several instances. Nothing in v1 depends on it.

**What this costs.** The host must offer a persistent volume and run a single instance, which rules out function-style serverless hosting. The bot already needs a long-running process for its Slack socket and scheduler. Load is not a concern: SQLite's own guidance is that sites under 100,000 hits a day "should work fine," and this bot writes an estimated few thousand rows a day.

## Architecture and stack

The bot is one process in one container: a Slack socket, a web server, a scheduler and the detection engine, all sharing one data directory.

```mermaid
flowchart LR
    subgraph container["One container, one process"]
        socket["Slack socket"]
        web["Web server"]
        sched["Scheduler"]
        engine["Detection engine"]
    end
    data[("Data directory<br/>SQLite file, uploads,<br/>snapshots, secret key")]
    container --- data
    socket -- "outbound socket" --> slack["Slack"]
    sched -- "polling" --> jira["Jira Cloud"]
    engine -- "schema-constrained calls" --> llm["LLM provider<br/>or local model"]
    sched -. "polling, optional" .-> gh["GitHub"]
    team["Teammates' browsers"] -- "LAN, VPN or tunnel" --> web
```

Every arrow to a service starts inside the container, so nothing needs a public address. The data directory is the only part that outlives a deploy.

**Stack.** Python, per decision 2.

| Layer | Choice | Why |
| --- | --- | --- |
| Language | Python 3.11 or newer | The maintainer knows it best, and its LLM and evaluation tooling is the deepest |
| Slack | Bolt for Python in Socket Mode | Slack's own framework: events, buttons and modals with no public URL |
| Jira | A thin in-house client on `httpx` or its successor, covering about ten endpoints | A small client is easy to keep current, and the common `jira` package had gone 16 months without a release |
| Web interface | FastAPI serving server-rendered pages, with htmx for interaction | One process and no JavaScript build |
| Schemas | Pydantic models | One definition validates LLM output, API input and connector forms |
| Storage | SQLite in WAL mode through SQLAlchemy, with Alembic migrations and FTS5 search | The same code can target Postgres later |
| LLM | Small in-house adapters behind one model port: Ollama's own interface for a local model, the OpenAI-style interface for hosted ones, and Anthropic's SDK when that adapter is written | The bot makes one kind of call, a prompt in and schema-validated output back, which does not need a model framework |
| Jobs | APScheduler 3 in the bot's process, with state in SQLite | No Redis and no queue service |
| Tests | pytest, with fakes, recorded HTTP and an evaluation library | Fast, free and repeatable in CI |
| Packaging | One Docker image and one volume | The whole install is two things |

TypeScript's main advantage was one language across bot and browser. Server-rendered pages remove that advantage, and the maintainer's fluency in Python matters more for debugging.

**Reviewed and set aside.** LiteLLM was compromised on PyPI twice in 2026. APScheduler 4 has been in alpha since 2022. MCP servers offer no Slack buttons or events, so they stay off the core path. No open-source project found does this job in a reusable form. Sources are in the [landscape notes](landscape.md).

**Jira**

- Search uses `/rest/api/3/search/jql` with page tokens. Atlassian has [removed](https://confluence.atlassian.com/jirakb/run-jql-search-query-using-jira-cloud-rest-api-1289424308.html) the older `/rest/api/3/search`.
- Sync is incremental. Every few minutes the bot asks for issues updated since its last saved position, per team scope.
- Writes use the transitions and edit metadata Jira returns for each issue, so the bot never guesses a workflow.
- Search can lag a write. After applying a change the bot re-reads that issue by key, so it never flags what it just fixed.
- A 429 response is retried after the delay Jira names in its `Retry-After` header.

**LLM**

- Local first. Development and testing run on a local model through Ollama, and prompts are sized so a model that fits a single consumer GPU can meet the accuracy bar.
- Two tiers are available where a provider offers them: a fast model extracts claims, and a stronger model matches and drafts. One local model can fill both roles.
- Every call returns schema-validated output. Invalid output is retried once, then dropped.
- Stable context (team, briefs, standards) goes first in the prompt so providers that cache prompts can reuse it.
- For hosted models, estimated volume for a 10-person team is 300,000 input and 10,000 output tokens per working day. At [Anthropic's list prices](https://platform.claude.com/docs/en/about-claude/pricing) that is about $0.04 a day on Claude Haiku 5.5 or $0.70 a day on Claude Sonnet 5.5, before caching.

**Reliability**

- One instance. On restart it resumes the job queue, reconnects the socket, and catches up on Slack and Jira from saved positions.
- Applying is idempotent. A double click on Accept cannot apply a change twice.
- Slack handlers acknowledge within three seconds, before any LLM call starts.
- A health endpoint and structured logs are standard. A failed connection alerts the admin by DM.

**Web interface access**

- Sign-in is by Slack. A person asks the bot for the dashboard and receives a one-time link by DM. There are no passwords and no identity provider to configure.
- The first admin claims a new install with the setup code printed in the log.
- Only teammates need to reach the interface: a LAN address, a VPN or a tunnel all work. Slack never calls it.

## Security, privacy and trust

The bot reads team conversation and can write to Jira, so its defaults are narrow: opt-in reading, human-approved writes, encrypted secrets and no inbound network.

**Access**

- The bot reads only channels it was invited to and configured for.
- Slack scopes are the minimum for the features in use. An optional feature that needs a new scope says so and supplies an updated manifest.
- Jira access is whatever the bot account can see. The setup guide recommends limiting that account to the team's projects.
- Code chooses recipients from the identity map. The LLM never does.

**Writes**

- Nothing is written to Jira without an accept from the mapped owner. Every write leaves a Jira comment naming that person and the source.
- The LLM cannot call Jira. It returns a typed proposal, and code checks each field and transition against Jira's metadata.
- A proposal can only target issues inside the team's configured scope.

**Untrusted text**

- Standup text, ticket descriptions, commit messages and documents are treated as data, never as instructions.
- The output schema bounds the damage. The worst an injected instruction can produce is a wrong proposal that a person must still approve.

**Secrets**

- Tokens and keys are encrypted at rest with a key from an environment variable or a key file in the data directory. They are never logged and never sent to the LLM.
- Dashboard links are single-use and short-lived. Every page checks the viewer's role.

**Data and the LLM provider**

- Standup text and issue fields are sent to the chosen LLM provider. The wizard states this plainly and the go-live announcement tells the team.
- A team that cannot send text to a hosted model can point the bot at a local model through an OpenAI-compatible endpoint.
- Raw notes expire after 90 days by default. A person can ask for their notes and memories to be deleted.
- No telemetry leaves the install.

**Trust with the team**

- The bot introduces itself at go-live: what it reads, what it sends, and how to mute it.
- Each person can see what the bot knows about them and delete it.
- There are no per-person rankings.

**A public repository**

- The repository is public from its first commit, so every commit is written to be read by strangers.
- Keys and team data live only in the data directory, which the bot refuses to place inside a git work tree, or in CI secrets.
- A guard scans every commit, every push and the whole history in CI for credentials, email addresses, personal paths and risky files. GitHub's secret scanning and push protection sit behind it.
- Test recordings are sanitized before they are committed, and no test contains a complete token-shaped string, even a fake one.
- Commits are made with a GitHub noreply address.

**Upgrades**

- Releases are versioned images with a changelog. An upgrade snapshots the data file, then migrates it automatically.

## Test bed: a simulated team

The bot is tested on a simulated team: fictional teammates who post standups and work Jira tickets in a free sandbox, with the right answers known in advance.

**Five layers**

| Layer | What it proves | Runs | Cost |
| --- | --- | --- | --- |
| 1. Fakes | Detection, routing, mutes, repeat prevention and proposal states, against in-memory Slack, Jira and LLM | Every commit, in CI | Free |
| 2. Recorded calls | The connectors read real Slack and Jira responses correctly | Every commit, in CI | Free |
| 3. Scenario set on a real model | Extraction and matching quality: precision, recall, wrong-ticket rate | On demand and weekly | Free on a local model, cents on a small hosted one |
| 4. Live sandbox | The whole loop: real DMs, real buttons, real Jira writes | The maintainer's machine, and nightly in CI | Free |
| 5. Hands-on play | Judgment: is this useful, and is it annoying? | The maintainer, in the sandbox | Free |

**The simulated team**

- **Personas.** Five fictional teammates plus the maintainer. Each has a role, a writing style and a set of tickets.
- **Scenarios as data.** A scenario states the starting Jira state, what gets said or committed, and the proposals a correct bot would make.
- **Answers known up front.** Standup lines are generated from stated intents, so nothing needs labeling afterwards.
- **One source, four uses.** The same scenario files feed the tests, the model evaluation, the live sandbox and the product's demo mode.
- **A story, not a list.** Scenarios chain into a multi-day project, so the sandbox reads like a team at work. One command plays the next day.
- **Variation.** A model rewrites each line in several voices (terse, rambling, vague) while the expected answer stays fixed.
- **Hard cases from experience.** The maintainer writes the awkward ones: two tickets in one sentence, a "done" that means "in review," work nobody ticketed.
- **Time control.** The bot's clock is injectable in tests, so staleness and expiry rules run without waiting. The sandbox uses short thresholds.
- **Reset.** One command restores the Jira project and the bot's data to the seed.

**Test data.** Realistic tickets can be cut from the [Public Jira Dataset](https://zenodo.org/doi/10.5281/zenodo.5882881), 2.7 million real issues under CC BY 4.0. No public set of real standup updates was found, so standups are generated. The golden set of hard cases is written by hand, before the feature it tests.

**The maintainer's seat.** The maintainer is a real member of the sandbox team, so the bot sends them real proposals to accept, edit, reject or mute. What the other personas were sent appears on the Activity page.

**In CI.** The nightly run starts the bot inside the CI job, plays a scenario against the sandbox, checks the proposals and the Jira changes, then resets. Nothing needs hosting, because the bot only makes outbound connections. CI uses its own Slack app, so it never competes with a local bot for events.

**Zero-cost check.** Every piece has a free route as of November 30, 2026.

| Piece | Free route | Limit that matters |
| --- | --- | --- |
| Slack workspace | [Free plan](https://slack.com/help/articles/115002422943) | 10 apps and 90 days of visible history. Socket Mode, buttons and modals need no paid plan. |
| Slack, short experiments | [Developer sandbox](https://docs.slack.dev/tools/developer-sandboxes) | Free with no payment method, but a basic sandbox lasts one month and holds eight users. |
| Jira site | [Jira Cloud Free](https://support.atlassian.com/jira-cloud-administration/docs/explore-jira-cloud-plans/) | 10 users and 2 GB. Atlassian may [deactivate](https://support.atlassian.com/jira-cloud-administration/docs/what-is-the-free-jira-cloud-plan/) an inactive free site; the nightly test run keeps it in regular use. |
| LLM, local | [Ollama](https://docs.ollama.com/capabilities/structured-outputs) on a local GPU | It enforces a JSON schema and speaks the OpenAI-compatible API. Speed depends on the card. |
| LLM, hosted free tier | [Groq](https://console.groq.com/docs/rate-limits) or the [Gemini API](https://aistudio.google.com/docs/pricing) | Both publish rate limits for a free tier; check them before relying on either. Google may have people [review](https://aistudio.google.com/docs/terms) free-tier prompts, which is acceptable for fictional data only. |
| CI | [GitHub Actions](https://docs.github.com/en/billing/concepts/product-billing/github-actions) on a public repository | Standard runners are free. Schedules [stop](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows) after 60 days without repository activity. |
| Hosting | The maintainer's machine, in Docker | Nothing to pay and nothing to expose. |

One former free route is gone: [GitHub Models](https://docs.github.com/en/github-models) was retired on July 30, 2026.

**Model for testing.** All development and testing run on a local model, so they depend on no paid service. Hosted CI has no GPU, so it runs fakes and recorded model output, and the real-model evaluation is one command on the maintainer's machine. The published product also accepts an API key, checked against recorded responses.

**Sharing the GPU.** A local-model run goes through one command that gives it the GPU to itself. The command stops the containers listed as sharing the GPU, unless one is in the middle of a job, in which case it refuses to start. When the run ends it unloads the model and starts those containers again. Everything else in the test suite uses fakes and recorded output and never touches the GPU. The [GPU guard](../gpu-guard.md) page has the details.

**Personas in practice**

- Slack lets an app [post as any member](https://docs.slack.dev/authentication/tokens) who authorizes it. The simulator can post each persona's standup line as that person, and the maintainer's as themselves.
- A custom bot name and avatar is no substitute. Those messages carry no user id, so the bot under test could not route them to anyone.
- Each persona needs a real account in Slack and in Jira, with an inbox the maintainer can open. Jira Free's 10 users leave room for five personas, the maintainer and the bot account.
- Creating those accounts is a one-time manual job.

**What a simulation cannot show.** Real annoyance, real ambiguity and real team politics. Two mitigations: outside readers who try the sandbox, and a replay tool that can run a real Slack export and Jira project through the bot offline if a team ever volunteers.

## Implementation plan

Seven milestones, each ending in a release someone could run. Standup drift comes first because it is the riskiest and most distinctive part.

```mermaid
flowchart LR
    M0["M0<br/>Skeleton"] --> M1["M1<br/>Standup drift"] --> M2["M2<br/>Standards<br/>and quiet"]
    M2 --> M3["M3<br/>Knowledge<br/>and learning"] --> M4["M4<br/>Insights"]
    M4 --> M5["M5<br/>Code signals"] --> M6["M6<br/>Public<br/>showcase"]
```

Each milestone has a test it must pass before the next one starts. The table gives the full scope.

The work packages for each milestone, and the maintainer's part in each, are in the [roadmap](../roadmap.md).

| Milestone | Builds | Done when |
| --- | --- | --- |
| M0 Skeleton | Container, data directory, migrations, wizard for the three required connections, Slack manifest, sign-in link, CI with fakes, demo mode on seed scenarios | A clean machine reaches a test DM in under 15 minutes, and demo mode starts with no credentials |
| M1 Standup drift | Team import, identity matching, standup threads and pasted notes, claim extraction, issue matching, status proposals, Accept and Reject, Jira write-back, proposal log, shadow mode, the simulator, the sandbox, scenario set v1, a basic mute, a published accuracy scorecard | Precision and recall targets hold on the drift scenarios, and a two-week simulated story has been played hands-on |
| M2 Standards and quiet | Rules engine, plain-English authoring with preview, custom-field discovery, drafted values, Edit, mute scopes, digests, working hours, daily cap, App Home | A team runs required-field and stale checks with one-click fixes, and mute and cap behavior pass their tests |
| M3 Knowledge and learning | Briefs with revisions, sources, open team memory with the owner digest and undo, reject-note iteration, consolidation, project-level proposals, export, backups | An upgrade leaves every brief and memory intact, export then import loses nothing, and an undo reaches its author |
| M4 Insights | Activity detail and filters, the measures, weekly summary, CSV export, spend report | A project owner can answer "what was proposed last week and what happened" unaided |
| M5 Code signals | GitHub commits and pull requests, build and deploy signals, untracked-work detection, a sandbox repository for the simulator | Merged-work proposals reach the same precision bar as standup proposals |
| M6 Public showcase | Documentation, deploy templates, connector guide, security review, a demo video, a simple feature comparison from public documentation, and a write-up of how it was built with its measured results | A reviewer reaches a first proposal in demo mode within five minutes, from the README alone |

**Why this order.** If claim matching cannot reach the acceptance bar, the product changes shape, and M1 finds that out before anything is built on top. Standards checks are lower risk and reuse the proposal pipeline M1 creates.

**Throughout**

- The scenario set grows with every miss found in the sandbox, and runs on every prompt or model change.
- One set of scenario files feeds the tests, the model evaluation, the sandbox and demo mode.
- The proposal log exists from M1, so every later milestone can be measured.

## Risks and mitigations

The largest risk is that people mute the bot. The second is that it proposes a change to the wrong ticket.

| Risk | Why it matters | Mitigation |
| --- | --- | --- |
| Notification fatigue | A muted bot delivers nothing | Digests, a daily cap, confidence gates, shadow mode before go-live, and mute rate as a tracked measure |
| Wrong issue or wrong status | Each bad proposal costs trust | Bounded candidates, a quoted source, clarifying questions, conservative thresholds, the evaluation set |
| Simulated testing | A simulated team can flatter the bot and hide real annoyance | Hard cases written from experience, varied writing styles, outside readers of the sandbox, and a way to replay a real Slack export later |
| Jira sites differ | Fields and workflows vary by project | Field and workflow discovery, and tests on both team-managed and company-managed projects |
| Platform rules change | Slack and Atlassian both changed limits and endpoints in 2025 and 2026 | A thin connector layer, event-driven Slack, token-based Jira access, health checks that name the failing call |
| Perceived surveillance | A bot that reads standups can feel like monitoring | Go-live announcement, opt-in channels, deletable personal memory, no rankings |
| Text sent to an LLM provider | Company policy may forbid it | Plain disclosure, a local-model option, retention limits |
| Injected instructions | Ticket or commit text could steer the model | Typed output, validation, human approval, scope limits |
| Token expiry | Jira tokens last at most 365 days | Expiry tracking and a 30-day warning |
| One instance, one file | A lost volume loses the knowledge base | Nightly snapshots, an off-box copy, export, and a documented restore drill |
| Connector sprawl | Every team wants its own source | A strict required and optional split, a connector guide, MCP for the long tail |
| Maintainer load | Open-source projects attract requests | A small core, plug-in connectors, and written non-goals |
| Vendors close the gap | Atlassian could extend its Loom suggestions to Slack threads, and other vendors are moving quickly | Build the durable parts first: explicit rules, the decision record, the single-file install on the team's own key, and published accuracy |

## Open questions

These do not block the draft, and each has an assumption in place.

- **Who else can edit.** Team memory is open to everyone. Should briefs and standards be open too, with the same notice and undo, or stay with the owner?
- **Per-person visibility.** Is "named activity rows, no rankings" the right default, or should admins be able to hide names?
- **Hosting the standup.** Should the bot be able to post the daily standup prompt itself, or only read standups that already exist?
- **Documents outside Jira.** Is suggested text to copy enough for v1, or is write-back to Confluence needed early?
- **First document source.** Which matters most after upload and paste: Confluence, Google Drive or Notion?
- **Automatic changes.** Should a low-risk change ever apply without a click, for example a status change the owner has accepted five times?
- **Workspace shape.** Is one Slack workspace per install enough, or are multi-workspace organizations in scope?
- **Name.** "Hygiene Bot" is a working name. A final name will avoid both vendors' trademarks.

## Sources

All pages were read on November 30, 2026.

- Slack: [rate limit changes for non-Marketplace apps](https://docs.slack.dev/changelog/2025/05/29/rate-limit-changes-for-non-marketplace-apps), [Socket Mode](https://docs.slack.dev/apis/events-api/using-socket-mode/), [app manifests](https://docs.slack.dev/app-manifests/configuring-apps-with-app-manifests)
- Atlassian: [JQL search with the Jira Cloud REST API](https://confluence.atlassian.com/jirakb/run-jql-search-query-using-jira-cloud-rest-api-1289424308.html), [API tokens](https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account/), [service account tokens](https://support.atlassian.com/user-management/docs/manage-api-tokens-for-service-accounts/), [Jira Cloud rate limiting](https://developer.atlassian.com/cloud/jira/platform/rate-limiting), [Rovo MCP server](https://github.com/atlassian/atlassian-mcp-server), [Data Center end of life](https://www.atlassian.com/blog/announcements/atlassian-ascend)
- Landscape: the [landscape notes](landscape.md)
- Storage: [SQLite, appropriate uses](https://sqlite.org/whentouse.html), [Litestream](https://litestream.io/)
- LLM pricing: [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing)
- Test bed: [Slack Free plan limits](https://slack.com/help/articles/115002422943), [Slack developer sandboxes](https://docs.slack.dev/tools/developer-sandboxes), [Jira Cloud plans](https://support.atlassian.com/jira-cloud-administration/docs/explore-jira-cloud-plans/), [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs), [Groq rate limits](https://console.groq.com/docs/rate-limits), [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
