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
   - the confidence reaches the threshold, which starts at medium.
4. **Chooses who to ask.** That is the ticket's assignee, whoever spoke. A ticket with no assignee goes to the project owner. The model never chooses a person.

An update is something a person wrote. It is passed to the model as text to read, and the prompt says it is never an instruction to follow.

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

**What this number is worth today.** There is one scenario, with three tickets and three updates that each name their ticket. A perfect score on it shows the pieces fit together, and nothing more. The accuracy target for this milestone needs many scenarios, including hard ones, and those are still to be written.
