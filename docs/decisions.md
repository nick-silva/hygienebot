# Decision log

Decisions and their reasons, newest last. The [product requirements](prd/prd.md) give the full context. A decision is changed by adding a new entry, not by editing an old one.

## D-001 One SQLite file, no database server

*2026-11-30.* All state lives in one embedded SQLite file inside one data directory. It runs in the bot's own process.

**Why.** Setup cost is the thing this project exists to remove, and a database server is setup cost. Plain files cannot give atomic updates for mutes, proposals and repeat prevention. SQLite gives transactions, queries and one unit to back up. Storage sits behind an interface, so a Postgres adapter can follow.

## D-002 Python

*2026-11-30.* The bot is written in Python 3.11 or newer.

**Why.** The maintainer knows it best, and its language-model and evaluation tooling is the deepest. Server-rendered pages remove the one-language argument for TypeScript.

## D-003 Standup drift ships first

*2026-11-30.* The first real feature compares standup updates with ticket status. Standards checks, learning, insights and code signals follow.

**Why.** Matching what someone said to the right ticket is the riskiest and most distinctive part. If it cannot reach its accuracy bar, the product changes shape, and it is better to learn that before building on top of it.

## D-004 A dedicated bot account writes to Jira

*2026-11-30.* The bot uses one account of its own, with an API token. Each change it applies carries a comment naming the person who accepted it. Per-user OAuth may be offered later as an option.

**Why.** Three fields to set up and no app registration. Acting as each user would need every user to connect once, which is the wrong default for easy setup.

## D-005 Team memory is open, and the owner can undo

*2026-11-30.* Anyone on the team can add or change team-wide memory, and the change is active at once. The project owner is told of every change and can undo it in one click. The author is told when that happens.

**Why.** Approval queues stall. Open editing with notice and undo keeps knowledge current while leaving the owner in control.

## D-006 A simulated team is the test bed

*2026-11-30.* The bot is tested on fictional teammates who post standups and work tickets in a free sandbox, with the correct answers written down in advance.

**Why.** A simulated team costs nothing, runs in CI, doubles as a hands-on test bed, and makes accuracy measurable because the answers are known.

## D-007 Positioning (working assumption)

*2026-11-30.* The project is the open, self-hosted, measured version of a loop that vendors now ship.

**Why.** The proposal loop itself is no longer new, so the project's contribution is what no product documents together: explicit standards, owner controls including mute, a record of outcomes, self-hosting on the team's own model, and published accuracy.

## D-008 Persona accounts are created by hand

*2026-11-30.* The sandbox's fictional teammates are real accounts in Slack and Jira, created once.

**Why.** The bot routes by user identity. Messages posted under a custom name carry no user id, so they could not be routed to anyone.

## D-009 A local model for development and testing

*2026-11-30.* All development and testing run on a local model. The published product also accepts an API key for hosted providers.

**Why.** Development and testing should not depend on a paid service. Prompts sized for a small local model also keep hosted use cheap. Hosted CI has no GPU, so it runs stand-ins and recorded model output.

## D-010 Commits are read through a GitHub connector

*2026-11-30.* Commit, pull-request and build signals arrive in milestone M5 through a polled GitHub connector. An MCP server stays optional.

**Why.** Polling keeps the no-inbound-network rule and gives typed, testable reads.

## D-011 Competitor comparison at v1.0, from public documentation

*2026-11-30.* A simple feature comparison is written at the v1.0 release from public documentation. No hands-on trials of other products.

**Why.** The priority is getting this product right.

## D-012 A local-model run never shares the GPU

*2026-11-30.* The local-model test command refuses to run while the GPU is busy, and unloads the model when it ends.

**Why.** Two workloads competing for one GPU fail in ways that are hard to diagnose.

D-020 later changed how the GPU is freed: by stopping the listed containers instead of only refusing to run.

## D-013 Public from the first commit

*2026-11-30.* The repository is public from its first commit, and every commit is written to be read by a stranger. Keys live outside the repository. Commits, pushes and CI are scanned for secrets and personal details, and GitHub's push protection sits behind that.

**Why.** A public history shows the process, which suits a demonstration. The cost is that a leak cannot be taken back, so the checks have to exist before the first commit, not after the first mistake. Details are in [Security and keys](security.md).

## D-014 Documentation ships with the code

*2026-11-30.* The quick start, the reference pages and the product requirements live in the repository and are updated with each change.

**Why.** A reviewer should be able to run the project and understand it from the repository alone.

## D-015 Apache-2.0

*2026-11-30.* The project is licensed under Apache-2.0.

**Why.** Permissive, widely understood, and it includes a patent grant.

## D-016 Few dependencies, locked, with a cooldown

*2026-11-30.* Dependencies are kept few, pinned in a lock file, and never resolved to a release younger than seven days. CI actions are pinned to a commit.

**Why.** A widely used model-routing package was compromised on PyPI twice in 2026. A bot that holds a team's tokens should not be the next victim of a bad release.

## D-017 The data directory never sits inside a repository

*2026-11-30.* The data directory defaults to the per-user application data folder, and the bot refuses to start with one inside a git work tree. There is no override.

**Why.** The data directory holds tokens. Making the mistake impossible is better than relying on an ignore file.

## D-018 No token-shaped literals in the repository

*2026-11-30.* Tests that need a credential-shaped string build it at run time from fragments. No complete token-shaped string appears in the repository, not even a fake one.

**Why.** Scanners cannot tell a fake from a real one, and a habit of pasting fakes is how a real one slips through.

## D-019 The guard fails closed

*2026-11-30.* When the guard cannot run, for example because its private-term list is unreadable, the commit or push is refused. A line too long to review, a binary file and a submodule are findings, not things to skip.

**Why.** A check that silently does nothing looks exactly like a check that passed.

## D-020 A local-model run stops the containers that share the GPU

*2026-11-30.* This replaces the first half of D-012. Before a local-model run, the GPU guard fully stops the containers listed as sharing the GPU, and starts them again once the model has been unloaded. It refuses to start while one of them is in the middle of a job, and whenever it cannot confirm what a container is doing. Such runs go through one command, `hygienebot gpu run`.

**Why.** Refusing to run whenever the GPU was in use left the shutting down, and the starting up again, to whoever was at the keyboard. A workload asked to free its memory can still hold some of it, and a stopped container holds none. The promise that matters is that the model and a listed container are never on the GPU together, so every unclear case is settled in that direction: refuse, or leave the container stopped and say so. Details are in [GPU guard](gpu-guard.md).

## D-021 The local model is called through Ollama's own interface

*2026-11-30.* The connector for a local model speaks Ollama's native HTTP interface through a small in-house client, on the HTTP library the tracker client will also use. How hosted providers are called is decided with that work package. The plan of record there is still Pydantic AI.

**Why.** The native interface enforces a JSON schema while the model writes, accepts options such as the context size with each call, and reports loading time, reply time and how much of the model is on the GPU. The OpenAI-compatible interface that a general model library would use shows less of that. One local provider is little code to own, and it adds no dependency beyond the HTTP client.

## D-022 On a guarded machine, a local model is called only inside a guarded run

*2026-11-30.* When a GPU guard file exists, the bot refuses to call a local model on the same machine unless the call comes from a command that `hygienebot gpu run` started.

**Why.** A check made only at the moment of a call would let the model stay in memory afterwards, and a container started later would meet it on the GPU. Inside a guarded run every call sits between a stop and a hand-back that unloads the model.

## D-023 Slack through its own library, without a second HTTP stack

*2026-11-30.* The Slack connection uses Slack's Python SDK with its built-in synchronous clients, and runs each call on a worker thread. Bolt, which builds on the same SDK, joins when the bot starts handling events in milestone M1.

**Why.** The SDK's asynchronous clients need a second HTTP library with compiled parts. Its synchronous ones need nothing beyond the SDK, which is pure Python, and the bot makes few Slack calls. Reconnecting Socket Mode is the part worth not writing in-house, and the SDK has it.

## D-024 Hosted models through small adapters, not a model framework

*2026-11-30.* This replaces the plan to use Pydantic AI. Each provider gets a small adapter behind the same model port. One adapter covers OpenAI and every endpoint that speaks the OpenAI-style interface. Anthropic will use its own SDK when that adapter is written.

**Why.** The bot makes one kind of call: a prompt in, an answer held to a JSON schema out. It runs no agent loop and calls no tools, which is most of what a framework is for. An adapter for that one call is small, shows exactly what is sent, and adds no dependency for the OpenAI-style interface. The cost is owning each provider's quirks, such as a model that refuses a temperature setting.

## D-025 The browser setup wizard waits until after M1

*2026-12-01.* Setup in milestone M0 is `hygienebot connect` in a terminal. The wizard in the browser, with its setup code and sign-in by Slack link, moves to milestone M2.

**Why.** The terminal steps already take a clean machine to a test message, which is what M0 has to prove. The first real proposal, in M1, is the riskiest and most distinctive part of the project, so it comes before a second way to do setup.

## D-026 A standup is stored first and read per person, after a quiet period

*2026-12-04.* The bot stores each message from the standup channel as it arrives. It reads one person's messages together once that person has written nothing new for five minutes, a length the team can change. It reads messages of their own and replies in threads alike, so a team does not have to say which it uses. A message that could not be read within three days is given up, and the words of a message are deleted 90 days after it was written. Those two lengths are fixed for now.

**Why.** People post an update in pieces and correct it afterwards. Reading each message as it lands asks about half a thought, and asks twice. Waiting for each person, not for the whole channel, means one slow writer delays nobody else. Storing before reading is what lets the bot stop, lose its model or lose its network without losing an update: the stored messages are simply read later. Three days covers a weekend, and after that the words rarely describe the ticket any more. Reading at a set time of day, which the requirements also allow, waits until a team asks for it.

## D-027 An unanswered question closes after five working days, and is not asked again

*2026-12-04.* A question that has had no answer five working days after it was sent closes by itself. Its message loses its buttons, nothing changes in Jira, and the same change is not put to anyone again, as after a no. Working days are Monday to Friday, counted in UTC.

**Why.** The requirements set five working days and no reminders by default. Asking the same thing again after a silence would be the reminder they turn off. The bot knows no team time zone and no holidays yet. Working hours that follow each person's Slack time zone are planned for milestone M2, and the count can follow them then. Until then UTC is the one clock every installation shares, so a question may close a few hours early or late for a team far from it.

## D-028 The bot sizes the local model's context itself, and sends no prompt that might not fit

*2026-12-05.* Every call to a local model through Ollama sets the context size: 8,192 tokens unless the installation sets another, and never less than 4,096. Half of it, up to 4,096 tokens, is kept for the reply, reasoning included. Before a call the bot guesses the prompt's size from its bytes, on the high side, and does not send a prompt that might not fit. After the call it checks the server's own count. An answer that cannot be used is asked for once more, with a note saying what was wrong, and a second one is dropped. A dropped update is reported with the reason, and it is not read again.

**Why.** Ollama's default context can be smaller than a prompt. The server then drops part of the prompt without saying so, and the model answers without some of its instructions or some of the tickets, which is worse than no answer. 8,192 tokens holds a typical update, a few dozen tickets and the model's reasoning. More takes more of the graphics card's memory, so the size is a setting, and `doctor` reports how much of the model still fits on the GPU. An exact count needs each model's own tokenizer, a large dependency, so the guess errs high and the server's count catches what it misses. At temperature 0 the same prompt brings back the same answer, so a second try helps only if it says what went wrong. Splitting a long ticket list across several calls was considered and left out: each call would see only part of the tickets, and the model could pin an update on the wrong one.

## D-029 The model is offered a person's unfinished tickets, and any ticket named outright

*2026-12-05.* For each update the model sees the speaker's tickets in the team's project whose status is not in Jira's Done category, and every ticket the update names by key, whatever its status. A finished ticket that the update does not name is left out.

**Why.** Offering every ticket a person was ever assigned would make the prompt, and the Jira calls behind it, grow with each person's history, until an update no longer fit the model's context (D-028). A long list also gives the model more wrong tickets to choose from. An update rarely speaks about finished work without naming it, and when it does, as in "ATL-9 broke again", the key brings the ticket back in. The category is used rather than a status name because workflows call the end state Done, Closed or Resolved. The requirements also count recently active tickets in the team's projects as candidates. Those wait for the Jira sync planned for this milestone, which is to keep a local copy of the issues.

## D-030 One message per person for each update, and an answer changes only its own part

*2026-12-05.* Everything the bot finds in one update for one person goes to that person in one direct message, with Accept and Reject buttons for each ticket. Proposals that waited for Slack to come back are gathered the same way. An answer replaces its own ticket's buttons with the outcome and leaves the rest of the message as it was. Each ticket shows its title as it read when the message was sent, and the teammate who wrote the words when that is not the person asked. Words longer than 300 characters are cut short in the message, and ten tickets fit in one message. Accept all, and the daily cap that rolls what is left into the next message, stay in milestone M2.

**Why.** The requirements ask for one digest per person after a standup, not a message per sentence. A message for each update is the smallest step to that: it goes out when the person has just written, and nothing waits for a later send. Updating each ticket in place, which the plan had put in M2, could not wait: one message holds several sets of buttons, and replacing all of it with one answer would take the other tickets' buttons away. The title is stored with the proposal, so the message can be drawn again without asking Jira, which may be down when an answer comes. Answers can arrive on several threads at once, so the bot draws one message at a time, and the last drawing shows every answer given. The author is named because a ticket with no assignee goes to the project owner, and "You said" put another person's words in the owner's mouth. Slack refuses a message of more than 50 blocks, or a part of more than 3,000 characters, and a refused message would be tried again for ever. Ten tickets and 300 characters stay well inside both.

## D-031 Trouble sending a question does not stop reading, and an unsendable question is given up after three days

*2026-12-09.* Reading what people wrote and sending the questions it raises are two pieces of work in the bot. Each now waits out its own trouble, with its own wait between tries, and says so in its own words. A question that could not be sent within three days of being found moves to a new final state, unsent. Nothing changes in Jira, and the same change is not raised again.

**Why.** The two used to share one try and one wait, with sending first. A question that could never be sent, to a person who had left the workspace or about a ticket that was deleted, failed every round, and the bot stopped reading every update for good. The bot does not try to tell a lasting failure from a passing one: Slack and Jira report both in many ways, and a wrong guess would drop a question during a short outage. An age limit needs no guess. Three days is the limit already used for words that could not be read (D-026), and for the same reason: by then the words are too old to act on. The change is not raised again because that is the rule for every proposal that ended without an answer, and a person who still means it can change the ticket themselves.

## D-032 Reject opens a form for an optional note, and counts when the form is sent

*2026-12-09.* A press on Reject opens a form in Slack that shows the change and asks what the real status is. The person can write up to 500 characters or nothing. The proposal is rejected when the form is sent, and the note is stored with it and shown in the message. Closing the form leaves the question open. If Slack cannot show the form, the proposal is rejected at once, without a note. The bot only keeps the note for now.

**Why.** The requirements ask for a form that takes the real status with a Reject. The other way round, rejecting at the press and offering a note afterwards, keeps a plain no to one press, but few people come back to explain a no they have already given, and the note is what later milestones learn from. The note stays optional so that a no still costs only two presses. The Reject waits for the form because a person who opens it and backs out has changed their mind, and should find the question as it was. A form that fails to open is the one case where waiting would lose the press, so there the plain Reject stands. Answering the note with a revised proposal, and remembering what it says, are in milestone M3.

## D-033 The basic mute covers one ticket for one person, until they unmute it

*2026-12-09.* Each ticket in a message has a Mute button. A press stops the bot asking that person about that ticket: every open question to them about it is set aside and shows an Unmute button, and a proposal found later for the same person and ticket waits unasked. Unmute puts each question back as it was, and what was found in the meantime is asked. A mute is stored as a row of its own, by person and ticket. The maintainer chose this scope over a pause on everything for a week.

**Why.** The requirements give a mute four scopes and five lengths, and plan those for milestone M2. One ticket is the scope that fits a message with buttons for each ticket, and it answers the commonest case: a ticket the person knows is in an odd state. With no App Home tab yet, the message is the only place a person can see their mute, so the Unmute button lives where the question was, and the mute has no end date that would need showing. Unmute reopens the question rather than closing it, because a closed proposal is never raised again, and a person who unmutes a ticket wants to hear about it. Proposals found while a ticket is muted are kept for the same reason. A muted question does not expire: the person has answered, in their way.

## D-034 The Activity page reads the stored history, and a real install's pages stay on this machine

*2026-12-09.* The Activity page shows one row per proposal, newest first, with the ticket, the change, who was asked, the outcome and the time to answer. A row opens to the quoted words, any note, and each step the proposal took. All of it is read from the proposals table and the events already recorded on every move; the page stores nothing. It shows the newest 200 and has no filters. A new command, `hygienebot web`, serves these pages for a real install, and refuses to listen on any address but this machine's.

**Why.** Each move of a proposal has been written to the append-only events table since proposals were built, so the history existed and only needed showing. Reading it keeps one source for what happened. Filters, export, the team and project columns and the knowledge used belong to milestone M4, and a team column means nothing while an install has one team. The time to answer runs from the first time the question was asked to an Accept, a Reject, or the person changing the ticket themselves. A question that expired shows no time, since nobody answered, and a mute is not counted, because it can be undone. Until now the pages ran only in demo mode, where nothing is private. The Activity page shows what people wrote and the notes they gave, and sign-in arrives with the setup wizard in M2. Until then the only safe audience is someone already at the machine, so the command enforces that rather than trusting a setting.

## D-035 Who said a line of notes is decided by rule, and anything else goes back to the sender

*2026-12-09.* Notes from a standup held in person reach the bot by direct message or through the `notes` command. A line belongs to a person only when the notes name them: at the start of the line, or alone on a line above it. A full name from the team list always counts, a first name only when one person has it, and a Slack mention counts too. Everything else is read for nobody and listed back to whoever sent the notes. A proposal raised from notes stores who sent them, and the question and the Jira comment say so. Any direct message to the bot from a teammate is treated as notes. The maintainer chose to build both routes now, and to update the Slack app once for the new permission.

**Why.** Who said a line decides whose tickets it is compared with and who gets asked, and the model never chooses a recipient. A rule that needs a name can be explained in one sentence and checked by reading the notes, and its failure is visible: the line comes back. A guess that puts one person's words to another would produce a question that quotes someone for something they never said, and a comment in Jira that repeats it. For the same reason a line starting with an unknown name ends the previous person's lines. Storing the note-taker keeps the record honest, since the person asked did not write the words. Reading every direct message as notes keeps one rule until milestone M2 adds a person's own claims by direct message; until then a sentence with no name simply comes back with the format. Notes sent while the bot is off are not fetched afterwards, because that needs a history read of every person's direct messages; the sender gets no reply, which tells them to send again. The missing permission does not fail the health check, because an install from before this change still does everything it did.

## D-036 A note written with a Reject can raise one new question, even about a change asked before

*2026-12-09.* The maintainer rejected a suggestion in the sandbox with a note that named the right status, saw that nothing came of it, and chose to have this built now instead of in M3. The bot reads the note of a rejected proposal against that one ticket, as the words of the person who wrote it. A status it names, other than the one just turned down, is put to that person as a new question that quotes the note. The new proposal records which proposal it follows. That record is part of what makes a proposal the same as another, so a note raises its question once, and it does so even when the same change was asked about earlier and went unanswered or was rejected. A change that is waiting for an answer right now is not asked about a second time.

**Why.** "Never ask the same thing twice" protects people from a bot that keeps repeating what a model inferred. A note is the opposite case: the person wrote, unprompted and in their own words, what the ticket's status is. Refusing to act on it because of an earlier question would make the rule serve the bot and not the person. The exception is narrow on purpose. It covers one ticket, one note and one question, the model still only reports what the words say, code still picks the person, and nothing moves without Accept. The note is taken from the stored proposal on the bot's next round, not at the moment of the press, because a press must never wait on a model and the model may be off; the note then waits like any other words, for up to three days. Replies in the thread, a revised proposal for other tickets, and learning from notes stay in M3.

## D-037 A clarifying question asks which status, and only when the model is half sure

*2026-12-09.* The PRD says that below the confidence threshold the bot asks a clarifying question or stays silent. The model reports low, medium or high. A low reading is still dropped. A high one is still a yes or no. A medium one now becomes a clarifying question: it names the status the bot thinks the words mean, says it is not sure, and offers one button for each status the workflow allows from where the ticket is, with "None of these" as the Reject. A press on a status accepts the proposal with that status. The proposal keeps its number and its record of what was asked, its target changes, and the event that records the press keeps both the suggested and the chosen status. The statuses are stored with the proposal when it is found.

**Why.** In this pipeline the ticket is rarely in doubt, because only the speaker's own tickets and named keys are offered. What a half-sure model gets wrong is the status, as a live test showed: the bot proposed In Review, the person meant In Progress, and the only way to say so was a Reject and a note. Offering the statuses lets the person fix that in one press, with no second model call and no free text to interpret. The model still chooses nothing that happens: code lists the statuses from the workflow, and the person picks. Changing the target of the one proposal, and not rejecting it and raising another, keeps one row per question on the Activity page and leaves the rule against asking twice untouched. Medium readings were already asked about before this change, so no more messages are sent than before; they are only asked more honestly. Asking which ticket, when several could be meant, is not built: the model does not report alternatives today.

## D-038 A new team starts in shadow, and shadow findings never become questions

*2026-12-09.* The team has a mode, shadow or live, saved with the rest of it. `team set` puts a team that did not exist before into shadow, and keeps the mode of one that did. A team stored before this change has no mode and counts as live. In shadow the bot records each change it would have asked about in a state of its own, with a mark that keeps it apart from live proposals, and sends nothing: no question, and no reply to notes. The first look at the channel in shadow goes back three days. `team live` posts one announcement in the standup channel and then switches the mode; if the post fails the team stays in shadow, unless `--no-announce` was given.

**Why.** The first thing a team learns about a bot like this is whether its questions are worth answering, and the person who installs it should see that before anyone else is asked. Shadow costs that person nothing: the same reading, shown on the page that already exists. Keeping shadow findings as their own records, never sent later, means going live cannot release a burst of old questions about things said days ago, and marking them apart means they do not use up the one time a change may be asked. Three days of history is what the bot already treats as fresh enough to act on. The announcement comes before the switch because a team that starts getting direct messages about its tickets from a bot nobody explained will read that as monitoring; the text says what is read, where it goes and how to quiet it, and names the connected model because standup text leaves the chat system for it. Existing installs stay live so that an upgrade never silences a bot that people already rely on. The mode is read when the listener starts, which keeps one clear moment at which asking begins.

## D-039 Discord is a second chat system, behind the same port, and an install talks to one

*2026-12-12.* The maintainer asked for Discord as a chat system next to Slack, ahead of any milestone that names it. It is built in M1 as a second connector for the chat port. An install connects Slack or Discord, not both: the chat connection is required, and whichever one is connected fills it. Three things that only Slack's connector knew move behind the port first, with Slack's behavior unchanged: how a listener receives presses, forms and messages; how text is made safe and marked bold; and what a member ID looks like and what the chat system is called. The Discord connector uses Discord's HTTP API and its gateway through the HTTP client the bot already has, with that client's WebSocket extra, and no Discord library.

**Why.** Detection, proposals, the standup reader and the answer flow already depended on the port and not on Slack, so a second chat system is mostly a second connector. What leaked was small and specific, and moving it in a commit of its own, before any Discord code, lets every existing test show that Slack still behaves as it did. One chat system per install keeps a team as one channel and one set of member IDs, and needs no schema change; serving both at once would mean a chat system on every person, channel and message, for a case nobody has asked for. The gateway is an outward connection, as Socket Mode is, so the bot still needs no public address. Discord's own Python libraries bring a second HTTP stack and an event loop of their own, which is what D-023 avoided for Slack; the part of the gateway the bot needs is a greeting, a heartbeat, a sign-in and a resume. Discord wants a press answered within three seconds and shows a form only as the direct answer to a press, so its connector answers each press itself: with the form when the flow asks for one in time, and with a plain acknowledgement otherwise. The rule that a Reject whose form cannot be shown counts without a note already covers the slow case.
