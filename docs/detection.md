# Detection

Detection is how the bot finds a gap between what someone said and what the tracker shows. One kind of gap is built so far: status drift. Nothing is sent to anyone yet, and nothing is written to Jira. Today detection can only be run and measured.

## Status drift

Someone says a ticket is done, or that they have started it, and the ticket has not moved.

For each standup update the bot does this:

1. **Collects the tickets worth asking about.** They are the speaker's own tickets in the team's project, and any ticket the update names by key. If there are none, the model is not called.
2. **Asks the model one question.** It gets the update and those tickets, each with its current status and the statuses its workflow allows next. It answers with a list: which ticket, which status the words imply, the exact words, and how sure it is.
3. **Checks every answer in code.** An answer is dropped unless all of these hold:
   - the ticket was one of those offered;
   - the quoted words really are in the update;
   - the status is one the workflow allows from where the ticket is now;
   - the status differs from the current one;
   - the speaker is the ticket's assignee, or the ticket has none. Talk about someone else's ticket is discussion: congratulations, questions, plans that depend on it;
   - the confidence reaches the threshold, which starts at medium.
4. **Chooses who to ask.** That is the ticket's assignee. A ticket with no assignee goes to the project owner. The model never chooses a person.

An update is something a person wrote. It is passed to the model as text to read, and the prompt says it is never an instruction to follow.

## What happens to a proposal

A proposal is stored the moment it is found, and from then on it moves through fixed states: pending, sent, accepted, applied, or rejected. It can also resolve by itself when the gap closes first. A move that the current state does not allow is refused, so a second click on Accept cannot apply a change twice.

Each proposal carries a fingerprint of its ticket, its kind of gap and the change it suggests. A second proposal with the same fingerprint is not stored, whatever became of the first. Nobody is asked the same thing twice, and a no stays a no.

## Asking, and acting on the answer

The ticket's owner gets a direct message with the ticket, their own words, what Jira says, the proposed change, and two buttons.

- **Before asking**, the bot reads the ticket again. If it has already moved, nobody is asked.
- **Accept** reads the ticket once more, moves it, and reads it back to confirm. Only then does the message say it is done. If the ticket moved while the question waited, the bot changes nothing and says so.
- **Reject** changes nothing and closes the question for good.
- **Only the person who was asked can answer.** A press by anyone else is refused.
- **The buttons disappear** once there is an answer, and the message shows the outcome.

Three commands run this by hand today, against real connections:

| Command | What it does |
| --- | --- |
| `hygienebot team set` | Saves the team's project, its standup channel, and who is who in Slack and Jira |
| `hygienebot standup --as MEMBER_ID --text "..."` | Takes one person's update, finds what Jira is missing, and asks each ticket's owner |
| `hygienebot serve` | Stays connected to Slack, reads the standup channel, and acts on each Accept or Reject |

`hygienebot serve` also reads the team's standup channel by itself. Each message a person writes there is treated as that person's update, one at a time. The `standup` command remains for trying an update by hand. With a local model on a shared graphics card, start it as `hygienebot gpu run -- hygienebot serve`, so the card is the bot's for as long as it listens.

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

Precision is the share of proposals that were right. Recall is the share of expected proposals that were found. The command exits with 0 only when nothing was missed and nothing was wrong.

With a local model on a machine that shares its graphics card, run it through the [GPU guard](gpu-guard.md): `uv run hygienebot gpu run -- uv run hygienebot eval`.

## Chatter

A standup thread is mostly people talking: congratulations, questions, jokes, complaints, plans that hang on someone else's work. Much of it names a ticket and uses a word like "done", and none of it is a status update. Staying quiet on all of that matters as much as catching the one real update.

The `standup-thread-banter` scenario is built from this. Its thread has eight messages and one real update. On its first run the model also proposed closing a ticket whose owner had joked that it was "done in my dreams". After the instructions were tightened it fell for a different message, from someone who did not own the ticket. The rule that only an assignee's own words can move a ticket was added in code after that, because a rule in code holds on every run and an instruction to a model does not.

**What these numbers are worth today.** There are two scenarios. With the local model, three runs in a row found all three expected proposals and proposed nothing else. That is a start, not a measurement of accuracy. The target for this milestone needs many more scenarios, and a joke told by a ticket's own assignee still rests on the model alone.
