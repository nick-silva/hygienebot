# Changelog

What changed, newest first. Dates are in UTC.

## Unreleased

Milestone M1 (standup drift), in progress.

### Changed

- The parts of the bot that only Slack's connector knew are now behind the chat port: how presses, forms and messages arrive, how text is made safe and marked bold, and what a member ID looks like. Slack behaves as before. This prepares a second chat system (decision D-039). `hygienebot hello` now checks the member ID against the connected chat system.

### Added

- Discord as the chat system, in place of Slack. `hygienebot discord setup` prints the steps that create the Discord app, `hygienebot connect discord` takes the bot token, and `hygienebot discord invite` prints the link that adds the bot to a server. `hygienebot doctor` checks the token, that the bot may read message content, that it is in a server and that the gateway connects, and names the fix for each. Questions, buttons, the Reject form, notes by direct message, the go-live announcement and catching up after a stop all work through the same port as Slack. A message holds four questions in Discord, and a Reject whose form cannot be shown within about two seconds counts without a note. An install talks to Slack or Discord, not both, and the Connections list shows the one that is set up. Run against a stand-in only, not yet against Discord itself.
- The guard and the log redactor know the shape of a Discord bot token.
- Status-drift detection: the model reads one person's standup update next to their unfinished tickets and any ticket the update names by key, and code checks every answer before it counts.
- `hygienebot eval` measures detection on scenarios with known answers, using the connected model.
- Proposals are stored, with a state for each step from found to applied. The same ticket and change is never raised twice, including after a no. An existing database is upgraded on start, after a snapshot.
- The Jira client can move an issue to a status its workflow allows, and confirms the move landed. It can also create an issue, for setting up a test team.
- Each ticket's owner is asked by direct message. Everything one update raises for a person comes in one message, each ticket with its own Accept and Reject buttons, and an answer changes only its own ticket in the message. Accept moves the ticket in Jira, confirms it, and adds a comment there that says who accepted and quotes the words. Reject closes the question for good. A ticket nobody is assigned goes to the project owner, and the message and the comment name the teammate who wrote the words. `hygienebot team set`, `standup` and `serve` run this by hand against real connections. An existing database gains two columns for this on start, after a snapshot.
- Shadow mode. A team saved for the first time starts in shadow: the bot reads the last three days of the channel and everything after, records on the Activity page what it would have asked, and messages nobody. `hygienebot team live` switches the asking on and tells the team in the standup channel what the bot reads, where the words go, what it sends and how to mute it. `hygienebot team shadow` goes back. A team saved earlier stays live. Not yet run against Slack.
- A clarifying question. When the model is only half sure which status a person's words mean, the question says so and offers a button for each status the ticket can move to, in place of Accept. Picking one moves the ticket there. Not yet run against Slack.
- The note written with a Reject is read. When it names another status for the same ticket, the bot asks about that move in a new message that quotes the note, even if the change was asked about before.
- Notes from a standup held in person can be handed to the bot: by direct message from someone on the team list, or with `hygienebot notes FILE`. Each person's lines start with their name. Who said a line is decided by rule, lines under no known name are read for nobody, and the sender is told which lines those were. A question raised from notes says whose notes the words come from, and so does the comment on a moved ticket.
- The Slack app asks for one more permission, `im:history`, and the `message.im` event. An app created earlier keeps working, and the health check says that notes by direct message are off until the app is updated from `hygienebot slack manifest`.
- The demo page and the quick start no longer say that detection is still to come.
- An Activity page lists every proposal, newest first: the ticket, the change, who was asked, the outcome and how long the answer took. A row opens to the person's words, their note and each step with its time. The page shows the newest 200.
- `hygienebot web` serves a real install's pages, Connections and Activity. They have no sign-in yet, so it serves this machine only and refuses any other address.
- A press on Accept takes the buttons away at once, with a line that says the change is on its way. They used to stay until Jira had answered, which could take seconds and invited a second press.
- Reject opens a small form that asks what the real status is. The note is optional, is kept with the proposal, and is shown in the message. Closing the form leaves the question open. If the form cannot be shown, the Reject counts without a note.
- Each ticket in a message has a Mute button. It stops the bot asking that person about that ticket until they press Unmute, which opens the questions again. An existing database gains a table for this on start, after a snapshot.
- A question nobody answers within five working days closes by itself. Its buttons disappear, nothing changes in Jira, and the same change is not asked about again. An answer and the question closing at the same moment cannot both take effect.
- `hygienebot serve` follows the team's standup channel. It stores what people on the team list write, and reads each person's messages together, as one update, once that person has written nothing new for a quiet period of five minutes. An edit or a deletion before then counts. Slack's markup for mentions, channels and links is read as plain text. `hygienebot team set --quiet-seconds` changes the period, and `hygienebot serve --quiet-seconds` changes it for one run.
- Stopping the bot loses nothing. On start, and every 15 minutes while it runs, it takes in what it missed from the channel's history. When the model, Jira or Slack cannot be reached, it keeps what was written, says what is wrong once, and tries again by itself. A question that could not be sent is sent later.
- Reading updates and sending questions now wait out trouble separately. A question that cannot be sent, for instance to someone who has left the workspace, no longer stops the bot from reading every later update. A question that could not be sent within three days is given up: nothing changes in Jira, and the same change is not raised again.
- The words of a channel message are deleted 90 days after it was written, and a message that could not be read within three days is given up. An existing database gains a table for this on start, after a snapshot.
- The Slack app manifest now switches on interactivity, which buttons need, and asks to read the channels the bot was added to. An app created from an earlier manifest has to be updated, and the health check names what is missing until it is.
- A second scenario, a standup thread that is mostly chatter. It led to a rule in code: only a ticket's assignee can move it by what they say.
- A local model gets a context of 8,192 tokens on every call, where the model server's default could be smaller than the prompt and cut it short without a word. `HYGIENEBOT_LLM_CONTEXT_TOKENS`, or `hygienebot connect llm`, sets another size. Half of the context, up to 4,096 tokens, is kept for the reply. A prompt that might not fit is not sent, and `hygienebot doctor` names the context size next to how much of the model is on the GPU.
- An answer from the model that cannot be used is asked for once more, with a note saying what was wrong. When the second answer cannot be used either, or the prompt is too long, the update is dropped, and `serve`, `standup` and `eval` say which update and why.
- A reasoning model's thinking is skipped when a server leaves it in front of the answer. A reply cut off while the model was still reasoning is reported as cut off, not as empty.

## 0.1.0, 2026-12-01

Milestone M0, the skeleton: the bot starts, connects to Slack, Jira and a model, and says hello.

### Added

- Demo mode: `hygienebot demo` runs the bot on a built-in sample team with no credentials and no network.
- `hygienebot doctor` checks an install and every connection. Its report shows no secret values and is written to be pasted into a bug report.
- `hygienebot new-key` prints a key for encrypting stored secrets.
- Data home: one directory with a SQLite file in write-ahead-logging mode, automatic migrations, and a snapshot before any migration of an existing database.
- Encrypted secret storage, with the key from an environment variable or a key file.
- Connector framework: each connector declares what it needs, provides and unlocks, and checks its own health with a plain-language fix.
- In-memory stand-ins for Slack, Jira and the model, behind the same interfaces real connectors will use.
- Scenario file format v0, with strict validation, and the first scenario.
- Web shell: a Connections page and a Demo team page, server-rendered, with strict security headers.
- A guard that scans every commit, commit message, push and CI run for keys, email addresses, personal paths, workspace addresses and risky files, and refuses to pass when it cannot run.
- A log redactor that removes secrets, credential-shaped text, email addresses and the home folder from logs, warnings and uncaught errors.
- Documentation: quick start, architecture, security, scenarios, development guide, roadmap, decision log and the product requirements.
- GPU guard: `hygienebot gpu run -- COMMAND` gives a local-model run the graphics card to itself. It stops the containers listed in a per-machine guard file, refuses while one is in the middle of a job, and afterwards unloads the model and starts them again. `hygienebot gpu status` shows what shares the card, and `hygienebot gpu release` finishes a run that was interrupted.
- A connector for a local model through Ollama. Setting `HYGIENEBOT_LLM_MODEL` connects it, and `hygienebot doctor` checks it with one call that must come back in a fixed structure, then reports how long the model took and how much of it is on the GPU.
- Connection settings can come from environment variables named `HYGIENEBOT_<CONNECTION>_<SETTING>`, until the setup wizard exists.
- On a machine with a GPU guard file, a local model is called only inside `hygienebot gpu run`.
- A container image and a Compose file. The image runs as an ordinary user with a read-only file system, and keeps everything in one volume at `/data`. CI builds it and runs the demo check inside it.
- The Jira Cloud connection: a small read-only client that signs in with an API token, lists projects, reads and searches issues, and reads the statuses an issue may move to. Run against a real site.
- Anthropic, through its own SDK, and Google, through its OpenAI-style endpoint, as model providers. Neither has been run against the real API.
- Models with an API key: OpenAI, and any endpoint that speaks the OpenAI-style interface. The bot asks for strict structured output with a JSON schema. Checked live against a local server that speaks the interface, not yet against a paid hosted API.
- The Slack connection. `hygienebot slack manifest` prints the link and the manifest that create the Slack app. `hygienebot doctor` checks the bot token and the app's permissions, then opens a Socket Mode connection and waits for Slack's greeting. `hygienebot hello --to MEMBER_ID` sends a test message. The checks have been run against a real workspace.
- `hygienebot connect KIND` sets a connection up from the terminal. It hides each secret as it is pasted, saves it encrypted in the data directory, and runs the check. `hygienebot disconnect KIND` removes what was saved. A value from the environment wins over a saved one.
- Secrets can come from environment variables, such as `HYGIENEBOT_SLACK_BOT_TOKEN`. Each one is hidden from every log line and report from the moment it is read.

### Changed

- Reports no longer include the HTTP client's request log, which named the address of each service called.

### Fixed

- The commit guard no longer mistakes a dotted name with a private member, such as a patch target in a test, for a secret.
