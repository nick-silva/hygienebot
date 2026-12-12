# Roadmap

Seven milestones take the bot from an empty repository to a public v1.0. Each ends in something that runs, and each adds scenarios and republishes the accuracy scorecard. Standup drift comes first because it is the riskiest and most distinctive part.

A ticked box is a work package that has landed. "Maintainer's part" lists what only a person can do, such as creating accounts.

**Now:** M0 is built and released as 0.1.0. M1 is in progress. Detection, proposals and their expiry, one direct message per person with Accept and Reject on each ticket, a note with Reject, a mute for one ticket, the Jira write-back, reading the standup channel, notes from a standup held in person, a follow-up to a reject note, the clarifying question, shadow mode with its go-live announcement and the Activity page are built, and on 2026-12-09 the loop ran end to end against the sandbox: a post in the standup channel, a direct message about two tickets, and a press on each button. A box is ticked once its package is whole and has been seen working there.

## M0 Skeleton

The bot starts, connects to all three services and says hello.

**Builds**

- [x] Repository: Python project with uv, lint, type checks, tests, CI, Apache-2.0 license and a decision log
- [x] Secret safety: a guard on every commit, push and CI run, with keys kept outside the repository
- [x] Data home: SQLite in WAL mode, first tables, migrations, encrypted secrets, a snapshot before each migration
- [x] Connector framework: declaration, settings schema, health check, Connections page, `doctor` command
- [x] Test foundations: in-memory stand-ins for Slack, Jira and the model, and scenario file format v0
- [x] Demo mode v0: boots on stand-ins and one seed scenario, with no credentials
- [x] Documentation: quick start, reference pages and the published product requirements
- [x] Container: one Docker image, one data volume, a Compose file
- [x] Slack connector: manifest generator, Socket Mode connection, test DM
- [x] Jira connector: thin client with login check, project list, issue read, search and transition metadata
- [x] Model connector, local: a model through Ollama, with a schema test call and a GPU guard check before every call
- [x] Model connector, hosted: Anthropic, OpenAI, Google and any OpenAI-compatible endpoint, each with a schema test call. None has been run against a paid API yet
- [x] Setup from the terminal: `hygienebot connect` for each connection, with secrets hidden and stored encrypted
- [x] GPU guard: a local-model run stops the listed containers that share the GPU, refuses while one is busy, then unloads the model and starts them again

**Maintainer's part**

- [x] Create the free Slack workspace and its Slack app. A second app for CI comes with M1's nightly run
- [x] Create the free Jira Cloud site, a bot account and its API token
- [x] Create the public repository

**Done when** a clean machine reaches a test DM in under 15 minutes, demo mode starts with no credentials, and CI is green.

## M1 Standup drift

The core loop works end to end and its accuracy is measured.

**Builds**

- [ ] Team setup: a team is a Slack channel plus a Jira scope, with member import and identity matching
- [ ] Jira sync: incremental polling, a local issue cache, change history
- [ ] Standup capture: configured channel, settle timer, pasted and DM'd notes with attribution
- [ ] Claim extraction: schema, prompts sized for a local model, evidence quotes
- [ ] Issue matching: candidate sets, keys first, confidence, clarifying question
- [x] Status-drift detection, with a re-read of Jira before sending
- [ ] Proposal pipeline: states, repeat prevention, expiry
- [x] Slack DM: digest with evidence, Accept, Reject with a note, a basic mute
- [x] Jira write-back: transition, a comment naming who accepted, confirmation before reporting success
- [x] Activity page: every proposal and its outcome
- [ ] Shadow mode and the go-live announcement
- [ ] Discord as a second chat system behind the chat port, added on 2026-12-12 at the maintainer's request (decision D-039). Built on 2026-12-12 and run against a stand-in only
- [ ] Simulator v1: five personas, a two-week story, and commands to seed, play a day and reset
- [ ] Evaluation harness, and the first published accuracy scorecard
- [ ] Model bake-off: the scenario set on two or three local models, to choose the test model
- [ ] Nightly sandbox run in CI on recorded model output, with the real-model evaluation as a local command

**Maintainer's part**

- [ ] Create five alias accounts in Slack and Jira, and authorize the simulator once as each persona
- [ ] Write 10 to 15 hard cases from experience
- [ ] Play the two-week story as an engineer and judge every proposal
- [ ] Create a Discord app and a test server, and run the loop there once

**Done when** precision is 90% or more and recall 70% or more on the drift scenarios with the local model, the story has been played hands-on, and the scorecard is published.

## M2 Standards and quiet

The bot checks the team's own rules and stays out of the way.

**Builds**

- [ ] Rules engine: required fields, freshness and consistency, with rule IDs, versions, modes and exceptions
- [ ] Field and workflow discovery, with required fields drafted into each proposal
- [ ] Standards page: templates, plain-English authoring, a preview of failing issues
- [ ] Drafted values for missing fields
- [ ] Remaining drift types: blocker, date or scope slip, ownership change, untracked work
- [ ] Edit modal, and mute scopes, durations and reasons
- [ ] Setup wizard in the browser: first-run setup code, the three connection steps, sign-in by Slack link. Moved here from M0 (decision D-025)
- [ ] Accept all, working hours, daily cap, team pause. The digest that updates in place moved to M1 (decision D-030)
- [ ] App Home tab, flagged-message shortcut, self-report by DM
- [ ] Simulator v2: rule-violation scenarios, time control, and a scorecard by rule

**Maintainer's part**

- [ ] Write the sandbox team's 5 to 10 starter standards
- [ ] Play a deliberately noisy week, then tune the caps and mutes

**Done when** required-field and stale checks produce one-click fixes, and mute and cap behavior pass their tests.

## M3 Knowledge and learning

The bot remembers, the team can correct it, and the owner can undo.

**Builds**

- [ ] Project briefs with revisions, aliases and a glossary, on a Projects page
- [ ] Sources: upload and paste first, then Confluence
- [ ] Memory layer: kinds, scopes, sources and expiry, on a Memory page
- [ ] Open team memory: anyone writes, the owner gets a digest, Undo, and the author is told
- [ ] Reject-note iteration: revised proposals and replies in the thread. A first part was built in M1 on 2026-12-09: a note that names another status for the same ticket brings a new question
- [ ] Project-level proposals to owners: project drift and uncovered requirements
- [ ] Weekly consolidation proposals
- [ ] Export and import as Markdown and YAML, and nightly snapshots
- [ ] Upgrade test: a migration that keeps every brief and memory

**Maintainer's part**

- [ ] Play the project owner: read the digests, undo a change, and check the author is told

**Done when** an upgrade keeps everything, export then import loses nothing, and an undo reaches its author.

## M4 Insights

A project owner can see what the bot did and whether it helped.

**Builds**

- [ ] Activity detail: evidence, before and after, the knowledge used, filters and CSV export
- [ ] The twelve measures, with daily aggregates and breakdowns
- [ ] Insights page with trends
- [ ] Accuracy scorecard shown in the interface
- [ ] Weekly owner summary by DM, and a model usage report

**Maintainer's part**

- [ ] Answer "what was proposed last week and what happened" using only the dashboard

**Done when** that question can be answered unaided.

## M5 Code signals

Commits, pull requests and builds become evidence.

**Builds**

- [ ] GitHub connector: commits, pull requests and check runs, polled
- [ ] Identity matching for GitHub accounts
- [ ] Matching commits and pull requests to issues, keys first and then content
- [ ] Code-drift proposals under the conservative rule
- [ ] Untracked-work detection from commits
- [ ] Build and deploy signals from GitHub Actions
- [ ] Simulator v3: persona commits and pull requests in a sandbox repository
- [ ] Optional: a small MCP server that exposes proposals and rules to other agents

**Maintainer's part**

- [ ] Review code-drift proposals across a simulated week

**Done when** merged-work proposals reach the same precision bar as standup proposals.

## M6 Public showcase, v1.0

A stranger can run it, understand it and see the evidence.

**Builds**

- [ ] Setup guide and deploy templates
- [ ] Demo mode polish: the five-minute reviewer path
- [ ] Security review: secrets, sessions and injected-instruction tests
- [ ] Provider check: local models tested live, API-key providers checked against recorded responses
- [ ] Final scorecard across every gap type
- [ ] A simple feature comparison from public documentation
- [ ] Write-up: how it was built, what was measured, and what a simulation cannot show

**Maintainer's part**

- [ ] Record the demo video
- [ ] Ask two or three outside readers to try the README

**Done when** a reviewer reaches a first proposal in demo mode within five minutes from the README alone, and v1.0 is tagged.

## In every milestone

- New scenarios are added and the scorecard is republished.
- Demo mode keeps working.
- The quick start and the reference pages are updated to match.
- Decisions are recorded in the [decision log](decisions.md).
- The milestone ends with a tagged release.

## Order and dependencies

M2 to M5 all build on M1's proposal pipeline. M4 and M5 do not depend on M3, so either can move earlier.
