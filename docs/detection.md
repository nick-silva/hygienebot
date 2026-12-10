# Detection

Detection is how the bot finds a gap between what someone said and what the tracker shows. One kind of gap is built so far: status drift. This page follows an update from the standup channel to a moved ticket.

Detection, the direct message and each of its buttons have been run against a real model, a real Jira site and a real Slack workspace: a post read live from the channel, one message about two tickets, Accept, Reject with a note, Mute and Unmute. The catch-up from the channel's history, and waiting out an outage, have so far been run only against stand-ins.

## Reading the standup channel

With `hygienebot serve` running, the bot follows the team's standup channel.

- **It keeps what the team writes.** A message from someone on the team list is stored the moment it arrives, whether it is a message of its own or a reply in a thread. Messages from anyone else, from bots and in other channels are not kept.
- **It keeps the words people see.** Slack stores mentions, channels and links in a markup of its own. The bot turns that markup back into plain text: a mention becomes @ and the member's ID, a channel its name, and a link its text and address.
- **It waits for the person to finish.** A person's messages are read together, as one update, once that person has written nothing new for the quiet period. That is five minutes unless the team sets another length. Each person is waited for separately, so one slow writer delays nobody else.
- **An edit counts.** Editing a message before it has been read replaces its words and restarts the wait. A message deleted before it was read is forgotten. Once an update has been read, a later edit or deletion changes nothing.
- **Stopping the bot loses nothing.** When it starts, and every 15 minutes while it runs, the bot compares the channel's history with what it holds and takes in whatever it missed. The first time it follows a channel it starts from that moment and reads nothing written earlier.
- **Trouble is waited out.** If the model, Jira or Slack cannot be reached, what was written stays stored. The bot says what is wrong once, then tries again after one minute, after five, and every fifteen minutes from then on. Reading updates and sending questions wait separately, so trouble with one does not stop the other. A question that was found but could not be sent is sent once Slack answers again. One update that cannot be read does not hold up the others.
- **Old words are not acted on.** A message the bot could not read within three days of its writing is given up. So is a question the bot could not send within three days of finding it, for instance because the person has left the workspace. Nothing changes in Jira, and the same change is not raised again.
- **Raw text expires.** The words of a message are deleted 90 days after it was written. The quote inside a proposal stays with the proposal.

The quiet period is saved with the rest of the team: add `--quiet-seconds 600` to `hygienebot team set`. To try another length for one run, start the bot with `hygienebot serve --quiet-seconds 20`.

What this does not do yet:

- A message deleted while the bot was off, before the bot had read it, is still read.
- After time off, replies are found only in threads that began in the three days before the point the bot resumes from.
- The three days and the 90 days cannot be changed.
- Notes sent to the bot while it was off are not read. Send them again.

## Notes from a standup held in person

Someone who took notes at a standup can hand them to the bot in two ways:

- **By direct message.** A person on the team list writes the notes to the bot in Slack. The bot reads them 30 seconds after that person's last message, or after the team's quiet period if that is shorter.
- **From a file.** `hygienebot notes standup.txt` reads a text file, and `hygienebot notes -` reads what is pasted into the terminal.

Each person's lines must start with their name:

```text
Priya: ATL-12 is done, starting ATL-14
Sam - ATL-20 is in review

Dana
- ATL-31 is done
- waiting on design for ATL-33
```

- **Who said a line is decided by rule, not by the model.** A line that starts with a teammate's name and a colon or a dash is theirs. So are the lines under it, up to the next blank line or the next name. A name alone on a line heads the lines under it. A Slack mention counts as a name.
- **A name must point at one person.** The full name from the team list always works. A first name works when only one person on the team has it.
- **Nothing is guessed.** A line under no name, or under a name the team list does not have, is read for nobody. A line that starts with an unknown name also ends the lines of the person before it, so one person's words are never put to another.
- **What was not read goes back.** The person who sent the notes gets a reply that lists each person named and how many changes were found for them, then the lines the bot could not put to anyone, with the format to use. The `notes` command prints the same.
- **The question says where the words come from.** It reads "Standup notes from Sam say you said", and the comment on a moved ticket says the same, because the person asked did not write those words themselves.
- **Nobody is asked twice.** A change already raised from the channel is not raised again from notes, or the other way round.

Anything a teammate writes to the bot directly is read as notes. A sentence with no name in front comes back with the format to use.

Reading notes by direct message needs a permission that Slack apps created before this feature do not have. The Slack health check says so, and everything else keeps working. [Connections](connections.md) describes how to update the app.

## Status drift

Someone says a ticket is done, or that they have started it, and the ticket has not moved.

For each standup update the bot does this:

1. **Collects the tickets worth asking about.** They are the speaker's own unfinished tickets in the team's project, and any ticket the update names by key, whatever its status. A ticket is finished when its status is in Jira's Done category, whatever the workflow calls it: Done, Closed or Resolved. If there are no tickets to offer, the model is not called.
2. **Asks the model one question.** It gets the update and those tickets, each with its current status and the statuses its workflow allows next. It answers with a list: which ticket, which status the words imply, the exact words, and how sure it is. An answer that does not come back in that form is asked for once more, with a note that says what was wrong. If the second answer cannot be used either, or the update and its tickets are too long for the model's [context](connections.md#how-much-one-call-can-hold), the update is dropped and the bot says why. It is not read again.
3. **Checks every answer in code.** An answer is dropped unless all of these hold:
   - the ticket was one of those offered;
   - the quoted words really are in the update;
   - the status is one the workflow allows from where the ticket is now;
   - the status differs from the current one;
   - the speaker is the ticket's assignee, or the ticket has none. Talk about someone else's ticket is discussion: congratulations, questions, plans that depend on it;
   - the confidence reaches the threshold, which starts at medium. A low answer is dropped. A medium one is asked as a [clarifying question](#what-happens-to-a-proposal), and a high one as a yes or no.
4. **Chooses who to ask.** That is the ticket's assignee. A ticket with no assignee goes to the project owner. The model never chooses a person.

An update is something a person wrote. It is passed to the model as text to read, and the prompt says it is never an instruction to follow.

## What happens to a proposal

A proposal is stored the moment it is found, and from then on it moves through fixed states: pending, sent, accepted, applied, or rejected. It can also resolve by itself when the gap closes first, expire when nobody answers in time, wait as muted until the person unmutes the ticket, or end as unsent when it could not be shown to anyone within three days. A move that the current state does not allow is refused, and of two moves that arrive at the same moment only the first happens. So a second click on Accept cannot apply a change twice.

Each proposal carries a fingerprint of its ticket, its kind of gap and the change it suggests. A second proposal with the same fingerprint is not stored, whatever became of the first. Nobody is asked the same thing twice, and a no stays a no.

## Asking, and acting on the answer

Everything one update raises for a person reaches them in one direct message. Each ticket in it shows its title, the words it rests on, what Jira says and the proposed change, with its own Accept, Reject and Mute buttons. When there is more than one ticket, a line at the top says how many.

- **The words come with their author.** The person asked is usually the one who wrote them, and reads "You said". A ticket nobody is assigned goes to the project owner, whose message names the teammate who wrote the words, and so does the comment in Jira. Words longer than 300 characters are cut short in the message, and marked as cut. The comment in Jira keeps them all.
- **Before asking**, the bot reads each ticket again. One that has already moved is left out, and when none is left nobody is asked. A ticket that cannot be read just then is left out too, and asked about once it can be.
- **Accept** takes the buttons away at once and says the change is on its way. The bot then reads the ticket once more, moves it, and reads it back to confirm. Only then does the message say it is done. The bot then adds a comment to the ticket that says who accepted the change and quotes the words it rests on. If the ticket moved while the question waited, the bot changes nothing and says so.
- **When the bot is not sure of the status, the person picks it.** A reading the model gave medium confidence says so: "I think that means In Review, but I am not sure. Which status is right?" In place of Accept there is a button for each status the ticket can move to, the suggested one first, then "None of these" and Mute. A press on a status moves the ticket there, with the same checks and the same comment as an Accept. The Activity page keeps what was suggested first. "None of these" is a Reject. At most four statuses are offered. A ticket that can move only one way gets the plain yes or no. This has run against stand-ins only, not yet against Slack.
- **Reject** opens a small form that asks what the real status is. The box can be left empty. Sending the form changes nothing in Jira and closes the question for good, and a note, of up to 500 characters, is kept with the proposal and shown in the message. Closing the form without sending it leaves the question open. If Slack cannot show the form, the Reject counts at once, without a note.
- **A note is read.** When a note names another status for the same ticket, such as "still working on it, move it to In Progress", the bot asks about that move in a new message that quotes the note. It asks even if that change was asked about before, because the person's own note is a new reason. It does not ask when the note names no other status, or when that change is already waiting for an answer. Nothing moves without a press on Accept. Reading a note needs the model: a note written while the model is off is read once it is back, within three days. The note is read against its own ticket only, and the bot does not learn from it for later. This ran against the sandbox on 2026-12-09: a note on a rejected suggestion brought a new question, and Accept moved the ticket.
- **Mute** stops the bot asking that person about that ticket. Every open question to them about it is set aside, in whichever message it is, and shows an Unmute button in its place. Nothing changes in Jira. A mute lasts until the person presses Unmute: the questions are then open again, and anything the bot found about the ticket in the meantime is asked. A question that is set aside does not close for want of an answer. A mute is one person's and covers one ticket: muting a kind of suggestion, a project or everything, and a mute that ends by itself, are not built.
- **An answer changes only its own ticket.** Its buttons give way to the outcome, and the other tickets in the message keep theirs. Two answers given at once still leave the message showing both.
- **An unanswered question closes** five working days after it was sent, so the questions in one message close together. Their buttons disappear, nothing changes in Jira, and the bot does not ask about those changes again. There are no reminders. Working days are Monday to Friday, counted in UTC: holidays and each person's own time zone are not taken into account, and the five days cannot be changed.
- **Only the person who was asked can answer.** A press by anyone else is refused.
- **Ten tickets fit in one message.** More go in another, which keeps each message within what Slack will show.

There is no button to accept everything in a message at once yet. Each update the bot reads brings its own message, so a person who posts twice in a day can be asked twice that day.

Three commands run this by hand today, against real connections:

| Command | What it does |
| --- | --- |
| `hygienebot team set` | Saves the team's project, its standup channel, and who is who in Slack and Jira. A new team starts in shadow mode |
| `hygienebot team live` | Switches the asking on, and tells the team in the standup channel what the bot reads and sends |
| `hygienebot team shadow` | Goes back to reading and recording only |
| `hygienebot standup --as MEMBER_ID --text "..."` | Takes one person's update, finds what Jira is missing, and asks each ticket's owner |
| `hygienebot notes FILE` | Takes notes from a standup held in person, and asks each owner about what they show |
| `hygienebot web` | Shows the Activity page: every proposal, who was asked and what became of it |
| `hygienebot serve` | Stays connected to Slack, reads the standup channel, and acts on each Accept or Reject |

`hygienebot serve` reads the team's standup channel by itself, as described at the top of this page. The `standup` command remains for trying an update by hand: it reads the words at once, with no waiting.

With a local model on a shared graphics card, start the bot as `hygienebot gpu run -- hygienebot serve`, so the card is the bot's for as long as it listens. Started without the guard, the bot still answers buttons and stores what people write. It reads those messages the next time it runs with the model.

## Shadow mode, and going live

A team saved for the first time with `hygienebot team set` starts in shadow mode. In shadow the bot reads and compares exactly as it does live, and messages nobody.

- **What it found is on the Activity page.** Each change it would have asked about is recorded with the ticket, the person, the words and the outcome "Shadow mode: nobody was asked". `hygienebot web` shows the page.
- **It starts with the last three days.** The first time the bot follows the channel in shadow, it reads what the team wrote there in the three days before, so there is something to judge straight away. A live team is followed from the moment it starts.
- **Nobody hears from it.** No question is sent, and a person who sends the bot notes gets no reply. Nothing is written to Jira.
- **Shadow findings do not use up a question.** A change found in shadow is asked about as usual once the team is live and someone says it again. What was said during shadow is not sent afterwards.

`hygienebot team live` switches the asking on. It first writes one message in the standup channel that says what the bot reads, that the words go to the language model the install is connected to, what it sends and to whom, that nothing changes in Jira without Accept, and how to reject or mute. If that message cannot be posted, the team stays in shadow. `--no-announce` goes live without it. `hygienebot team shadow` goes back.

A change of mode counts the next time `hygienebot serve` starts. A team saved before shadow mode existed is live, as it was. There is one team for each install, and the mode is the whole team's: one person cannot be in shadow alone. The announcement has been posted to stand-ins only, not yet to Slack.

## Measuring it

A [scenario](scenarios.md) holds a small team, its tickets, a standup and the proposals a correct bot would make. `hygienebot eval` runs detection on every built-in scenario with the connected model and compares the result:

```sh
uv run hygienebot eval
```

```text
standup-done-not-moved: 2 of 2 expected proposals found
  proposed to priya: ATL-12 In Progress -> Done, because they said "ATL-12 is done and merged"
  proposed to dana: ATL-18 To Do -> In Progress, because they said "Starting ATL-18 today."

Precision 100% (2 of 2 proposals were right)
Recall 100% (2 of 2 expected proposals were found)
```

Precision is the share of proposals that were right. Recall is the share of expected proposals that were found. An update whose answer could not be used, even at the second try, is listed as `NOT READ` with the reason. The command exits with 0 only when nothing was missed, nothing was wrong and every update was read.

With a local model on a machine that shares its graphics card, run it through the [GPU guard](gpu-guard.md): `uv run hygienebot gpu run -- uv run hygienebot eval`.

## Chatter

A standup thread is mostly people talking: congratulations, questions, jokes, complaints, plans that hang on someone else's work. Much of it names a ticket and uses a word like "done", and none of it is a status update. Staying quiet on all of that matters as much as catching the one real update.

The `standup-thread-banter` scenario is built from this. Its thread has eight messages and one real update. On its first run the model also proposed closing a ticket whose owner had joked that it was "done in my dreams". After the instructions were tightened it fell for a different message, from someone who did not own the ticket. The rule that only an assignee's own words can move a ticket was added in code after that, because a rule in code holds on every run and an instruction to a model does not.

**What these numbers are worth today.** There are two scenarios. With the local model, three runs in a row found all three expected proposals and proposed nothing else. That is a start, not a measurement of accuracy. The target for this milestone needs many more scenarios, and a joke told by a ticket's own assignee still rests on the model alone.
