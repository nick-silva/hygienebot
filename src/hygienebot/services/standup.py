"""Reading the standup channel: each person's update, once they have gone quiet.

What a person on the team writes is stored the moment it arrives. Their
messages are read together, as one update, once they have written nothing new
for the team's quiet period. Whatever was written while the bot was not
listening is fetched from the channel's history, so stopping the bot loses
nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from hygienebot.chatkinds import ChatKind
from hygienebot.clock import Clock
from hygienebot.detection.drift import Proposal, Statement, detect_status_drift
from hygienebot.detection.notes import Named, attribute
from hygienebot.ports import (
    ChannelEvent,
    ChannelMessage,
    ChatPort,
    ModelPort,
    PortError,
    TrackerPort,
)
from hygienebot.services.capture import CaptureService
from hygienebot.services.flow import (
    ANSWER_WITHIN_WORKING_DAYS,
    ProposalFlow,
    by_recipient,
)
from hygienebot.services.proposals import (
    ProposalError,
    ProposalService,
    ProposalState,
    StoredProposal,
)
from hygienebot.services.team import Team

MAX_AGE = timedelta(days=3)
"""A message the bot could not read within this long is too old to act on."""
KEEP_TEXT = timedelta(days=90)
"""How long the words of a message are kept after it was written."""
SWEEP_EVERY = timedelta(minutes=15)
"""How often the channel's history is compared with what arrived live."""
RETRY_AFTER = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))
"""The wait after a first, a second and every later failure in a row."""
PENDING_GRACE = timedelta(minutes=1)
"""A proposal this new is still being sent by whoever found it."""
SEND_WITHIN = MAX_AGE
"""A question that could not be sent within this long is given up, like words not read."""

KEPT = "What people write is kept, and the bot tries again by itself."
STILL_READING = (
    f"Updates are still read. The bot tries again by itself, for up to {SEND_WITHIN.days} days."
)

Report = Callable[[str], None]


NOTES = "notes:"
"""What comes before a direct-message channel's id where its messages are stored."""
NOTES_QUIET = timedelta(seconds=30)
"""The longest a person who sent notes is kept waiting for them to be read."""
REPLY = "reply:"
"""What comes before a proposal's number where the note written with its Reject is stored."""
REPLY_TS = "note"
MOST_LINES_BACK = 10
LONGEST_LINE_BACK = 200


@dataclass(frozen=True)
class NotesRead:
    """What became of one set of standup notes."""

    people: tuple[tuple[str, int], ...]
    """Each person the notes name, by their id in chat, with how many new changes were found."""
    unknown: tuple[str, ...]
    """The lines nobody on the team could be put to."""

    @property
    def found(self) -> int:
        return sum(count for _who, count in self.people)


def notes_summary(read: NotesRead, team: Team, *, chat: ChatKind | None) -> str:
    """What to tell the person who sent the notes. With `chat`, made safe for a message there."""

    def shown(text: str) -> str:
        return chat.plain(text) if chat else text

    lines: list[str] = []
    if read.people:
        lines.append("I read your standup notes." if chat else "Read the notes.")
    for who, count in read.people:
        name = shown(team.name_of(who) or who)
        if count == 0:
            lines.append(f"- {name}: nothing new to ask about.")
        else:
            lines.append(f"- {name}: {count} change{'' if count == 1 else 's'} to ask about.")
    if read.unknown:
        if read.people:
            lines.append("")
            lines.append("I could not tell who said these lines, so I left them out:")
        else:
            lines.append("I could not tell who said any of this, so I read none of it:")
        for line in read.unknown[:MOST_LINES_BACK]:
            cut = line if len(line) <= LONGEST_LINE_BACK else line[: LONGEST_LINE_BACK - 1] + "…"
            lines.append(f"- {shown(cut)}")
        if len(read.unknown) > MOST_LINES_BACK:
            lines.append(f"- and {len(read.unknown) - MOST_LINES_BACK} more.")
        first = shown(team.people[0].name) if team.people else "Priya"
        known = ", ".join(shown(person.name) for person in team.people)
        lines.append("")
        lines.append(
            f"Start a line with a teammate's name, like “{first}: {team.project}-12 is done”, "
            "and send those lines again."
        )
        if known:
            lines.append(f"The people I know: {known}.")
    if not lines:
        lines.append("There was nothing in the notes to read.")
    return "\n".join(lines)


def span(length: timedelta) -> str:
    """A length of time in words, such as "5 minutes"."""
    seconds = int(length.total_seconds())
    if seconds and seconds % 60 == 0:
        minutes = seconds // 60
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    return f"{seconds} second{'' if seconds == 1 else 's'}"


def _change(stored: StoredProposal) -> str:
    p = stored.proposal
    return f"{p.issue}: {p.from_value} -> {p.to_value}"


def _result(stored: StoredProposal) -> str:
    if stored.state is ProposalState.SENT:
        return f"{_change(stored)}. Asked {stored.proposal.to} by direct message."
    if stored.state is ProposalState.MUTED:
        return f"{_change(stored)}. Not sent: {stored.proposal.to} muted this ticket."
    return f"{_change(stored)}. Not sent: {stored.note}"


@dataclass
class _Trouble:
    """One part of the standing work: whether it is failing, and when to try it again."""

    failures: int = 0
    retry_at: datetime | None = None
    problem: str | None = None

    def waiting(self, now: datetime) -> bool:
        return self.retry_at is not None and now < self.retry_at

    def failed(self, error: PortError, now: datetime) -> bool:
        """Note a failure. True when the problem is a new one, to be said once."""
        self.retry_at = now + RETRY_AFTER[min(self.failures, len(RETRY_AFTER) - 1)]
        self.failures += 1
        new = str(error) != self.problem
        self.problem = str(error)
        return new

    def over(self) -> bool:
        """Note a success. True when there had been a problem."""
        had = self.problem is not None
        self.failures, self.retry_at, self.problem = 0, None, None
        return had


class StandupReader:
    def __init__(
        self,
        team: Team,
        capture: CaptureService,
        proposals: ProposalService,
        flow: ProposalFlow,
        tracker: TrackerPort,
        model: ModelPort | None,
        clock: Clock,
        *,
        quiet: timedelta,
        report: Report,
    ) -> None:
        self._team = team
        self._capture = capture
        self._proposals = proposals
        self._flow = flow
        self._tracker = tracker
        self._model = model
        self._clock = clock
        self._quiet = quiet
        self._report = report
        self._strangers: set[str] = set()
        self._sweep_at: datetime | None = None
        self._close_at: datetime | None = None
        # Reading and asking fail for different reasons, so each waits by itself.
        self._reading = _Trouble()
        self._asking = _Trouble()

    # --- what arrives ------------------------------------------------------------

    def heard(self, event: ChannelEvent) -> None:
        """Take in something that happened in a channel, the moment it arrives."""
        message = event.message
        if event.direct:
            self._heard_notes(event)
            return
        if message.channel != self._team.channel:
            return
        if event.kind == "deleted":
            self._capture.remove(message.channel, message.ts)
            return
        if not self._on_the_team(message.author_id):
            return
        if message.at < self._clock.now() - MAX_AGE:
            return  # An edit to something old. It was read long ago, or never will be.
        if self._capture.take(message) == "stored":
            wait = f" It is read once they have been quiet for {span(self._quiet)}."
            self._report(
                f"{message.author_id} wrote in the standup channel.{wait if self._quiet else ''}"
            )

    def _heard_notes(self, event: ChannelEvent) -> None:
        """Keep what a teammate wrote to the bot itself. It is read as standup notes."""
        message = event.message
        channel = NOTES + message.channel
        if event.kind == "deleted":
            self._capture.remove(channel, message.ts)
            return
        if not self._on_the_team(message.author_id, "wrote to the bot"):
            return
        if message.at < self._clock.now() - MAX_AGE:
            return
        if self._capture.take(replace(message, channel=channel)) == "stored":
            self._report(f"{message.author_id} wrote to the bot. It is read as standup notes.")

    async def catch_up(self, chat: ChatPort) -> int:
        """Fetch what was written in the channel while the bot was not listening.

        Returns how many messages were new or had newer wording.
        """
        channel = self._team.channel
        now = self._clock.now()
        position = self._capture.position(channel)
        if position is None and self._team.shadow:
            # Shadow mode shows what the bot would have asked about the last few days.
            position = now - MAX_AGE
            self._capture.advance(channel, position)
            self._report(
                f"Shadow mode: reading the last {MAX_AGE.days} days of the standup channel."
            )
        if position is None:
            self._capture.advance(channel, now)
            self._report("Following the standup channel from now. Nothing written earlier is read.")
            return 0
        # Start early enough to see a newer wording of anything that still waits.
        since = position
        waiting = self._capture.oldest_waiting(channel)
        if waiting is not None:
            since = min(since, waiting - timedelta(microseconds=1))
        since = max(since, now - MAX_AGE)
        messages = await chat.channel_history(channel, since)
        taken = 0
        for message in messages:
            if self._on_the_team(message.author_id) and self._capture.take(message):
                taken += 1
        if messages:
            # The history is complete up to its newest message, by Slack's own clock.
            self._capture.advance(channel, max(message.at for message in messages))
        if taken:
            self._report(f"Caught up on {taken} message(s) the bot had not seen.")
        return taken

    # --- reading -------------------------------------------------------------------

    async def read(self, speaker: str, text: str, *, noted_by: str = "") -> int:
        """One person's update: find what Jira is missing, store it, and ask each owner once.

        Each owner gets one message about everything the update raised for them.
        `noted_by` says who sent the words in, when they come from notes that
        person took and not from the speaker's own hand.

        Returns how many proposals were new. PortError means the tracker or the
        model could not be asked. Nothing is stored in that case, so the same
        update can be read again later. An update too long for the model, or
        one it cannot answer usably even at a second try, is dropped with a
        word about why.
        """
        if not self._team.knows(speaker):
            self._report(f"{speaker} is not on the team list, so there is nothing to compare.")
            return 0
        found = await self._find(Statement(author_id=speaker, text=text))
        if found is None:
            return 0
        if not found:
            self._report(
                "Nothing to ask about: the update matches Jira, or says nothing about a ticket."
            )
        new: list[StoredProposal] = []
        found_in_shadow = 0
        for proposal in found:
            line = f"{proposal.issue}: {proposal.from_value} -> {proposal.to_value}"
            if not proposal.to:
                self._report(f"{line}. Not sent: the ticket's owner is not on the team list.")
                continue
            shadow = self._team.shadow
            stored = self._proposals.record(replace(proposal, noted_by=noted_by), shadow=shadow)
            if stored is None:
                before = "found in shadow mode before" if shadow else "asked before"
                self._report(f"{line}. Not sent: this was {before}.")
                continue
            if shadow:
                found_in_shadow += 1
                self._report(f"{line}. Shadow mode: {proposal.to} was not asked.")
                continue
            new.append(stored)
        # What cannot be sent now stays pending. `send_pending` asks once the trouble is over.
        await self._ask(new, say_unsent=True)
        return len(new) + found_in_shadow

    async def read_notes(self, taker: str, text: str) -> NotesRead:
        """Notes one person took for the team: read each named person's lines as their update.

        Who said a line is worked out by rule from the names in the notes, never
        by the model. Lines no teammate is named for are read for nobody and
        handed back. `taker` is who sent the notes, or `FROM_A_COMMAND`.

        PortError means the tracker or the model could not be asked. Reading
        the same notes again later asks nobody twice.
        """
        notes = attribute(text, [Named(p.name, p.chat_id) for p in self._team.people])
        people: list[tuple[str, int]] = []
        for who, words in notes.said.items():
            self._report(f"Notes from {taker}: what {who} is noted as saying.")
            people.append((who, await self.read(who, words, noted_by=taker)))
        if notes.unknown:
            count = len(notes.unknown)
            lines = "1 line" if count == 1 else f"{count} lines"
            self._report(f"Notes from {taker}: {lines} could not be put to anyone on the team.")
        return NotesRead(tuple(people), notes.unknown)

    async def read_notes_due(self, chat: ChatPort) -> int:
        """Read the notes each person sent the bot, once they have gone quiet, and answer them.

        Returns how many sets of notes were read. As with `read_due`, one that
        cannot be read stays stored and does not hold up the others.
        """
        read = 0
        failed: PortError | None = None
        quiet = min(self._quiet, NOTES_QUIET)
        for channel in self._capture.channels_waiting(NOTES):
            for update in self._capture.due(channel, quiet):
                try:
                    result = await self.read_notes(update.author_id, update.text)
                except PortError as error:
                    failed = failed or error
                    continue
                self._capture.settle(update, proposals=result.found)
                read += 1
                if self._team.shadow:
                    self._report(
                        f"Shadow mode: {update.author_id} was not told how their notes went."
                    )
                    continue
                try:
                    await chat.send_direct_message(
                        update.author_id, notes_summary(result, self._team, chat=chat.kind)
                    )
                except PortError as error:
                    self._report(f"Could not tell {update.author_id} how their notes went: {error}")
        if failed is not None:
            raise failed
        return read

    def keep_reject_notes(self) -> int:
        """Store the note of each proposal rejected lately, to be read. Returns how many were new.

        The proposals are the record, so a note written while the bot was busy,
        or just before it stopped, is still found. Each is stored once.
        """
        now = self._clock.now()
        kept = 0
        for stored in self._proposals.in_state(ProposalState.REJECTED, touched_since=now - MAX_AGE):
            if not stored.note:
                continue
            note = ChannelMessage(
                channel=f"{REPLY}{stored.id}",
                author_id=stored.proposal.to,
                text=stored.note,
                ts=REPLY_TS,
                at=now,
            )
            if self._capture.take(note) == "stored":
                kept += 1
        return kept

    async def read_reply(self, rejected: StoredProposal) -> int:
        """The note a person wrote with a Reject: ask about the status it names instead.

        The note is read against that one ticket, as that person's own words.
        A status it names is put to them as a new question, even if the same
        change was asked about before: their note is a new reason to ask.
        Nothing is asked when the note names no other status, or when that
        change is already being asked about.

        Returns how many questions were new. PortError means the tracker or the
        model could not be asked, and the note can be read again later.
        """
        p = rejected.proposal
        if not rejected.note or not self._team.knows(p.to):
            return 0
        found = await self._find(Statement(author_id=p.to, text=rejected.note, about=p.issue))
        new: list[StoredProposal] = []
        for proposal in found or ():
            if proposal.to != p.to or proposal.to_value == p.to_value:
                continue  # Someone else's to decide, or the very change they turned down.
            line = f"{proposal.issue}: {proposal.from_value} -> {proposal.to_value}"
            if self._proposals.open_for(proposal.issue, proposal.field, proposal.to_value):
                self._report(f"{line}. Not sent: this is being asked about already.")
                continue
            stored = self._proposals.record(replace(proposal, follows=rejected.id))
            if stored is not None:
                new.append(stored)
        if found is not None and not new:
            self._report(f"The note on {p.issue} names no other status to ask about.")
        await self._ask(new, say_unsent=True)
        return len(new)

    async def read_replies_due(self) -> int:
        """Read each note written with a Reject that has not been read yet. Returns how many."""
        self.keep_reject_notes()
        read = 0
        failed: PortError | None = None
        for channel in self._capture.channels_waiting(REPLY):
            number = channel.removeprefix(REPLY)
            for update in self._capture.due(channel, timedelta(0)):
                try:
                    rejected = self._proposals.get(int(number))
                except (ValueError, ProposalError):
                    self._capture.settle(update, proposals=0)
                    continue
                self._report(
                    f"Note from {update.author_id} with their Reject on {rejected.proposal.issue}."
                )
                try:
                    found = await self.read_reply(rejected)
                except PortError as error:
                    failed = failed or error
                    continue
                self._capture.settle(update, proposals=found)
                read += 1
        if failed is not None:
            raise failed
        return read

    async def read_due(self) -> int:
        """Read the update of each person who has gone quiet. Returns how many were read.

        One update that cannot be read does not hold up the others. Its error is
        raised once the rest have had their turn, and it stays stored.
        """
        read = 0
        failed: PortError | None = None
        for update in self._capture.due(self._team.channel, self._quiet):
            count = len(update.message_ids)
            messages = "1 message" if count == 1 else f"{count} messages"
            self._report(f"Update from {update.author_id} in the standup channel, {messages}.")
            try:
                found = await self.read(update.author_id, update.text)
            except PortError as error:
                failed = failed or error
                continue
            self._capture.settle(update, proposals=found)
            read += 1
        if failed is not None:
            raise failed
        return read

    async def send_pending(self) -> int:
        """Ask about each proposal that was found but could not be sent at the time.

        Each person gets one message. What still cannot be sent stays pending,
        and the first reason is raised once everyone has had their turn.
        """
        waiting = self._proposals.in_state(
            ProposalState.PENDING, untouched_since=self._clock.now() - PENDING_GRACE
        )
        problem = await self._ask(waiting, say_unsent=False)
        if problem is not None:
            raise problem
        return len(waiting)

    def give_up_unsent(self) -> int:
        """Close each question that could not be sent for too long. Returns how many.

        Such a question would otherwise be tried for ever: its person may have
        left the workspace, or its ticket may be gone.
        """
        days = SEND_WITHIN.days
        stale = self._proposals.in_state(
            ProposalState.PENDING, untouched_since=self._clock.now() - SEND_WITHIN
        )
        for stored in stale:
            self._proposals.move(
                stored.id,
                ProposalState.UNSENT,
                actor="bot",
                note=f"Could not be sent within {days} days.",
            )
            self._report(
                f"{_change(stored)}. Not sent within {days} days, so I gave up on it. "
                "Nothing was changed."
            )
        return len(stale)

    async def expire_unanswered(self) -> int:
        """Close each question that went unanswered for too long. Returns how many.

        A message that cannot be updated does not hold up the others. Its error
        is raised once the rest have had their turn.
        """
        days = ANSWER_WITHIN_WORKING_DAYS
        closed, problem = await self._flow.expire(self._proposals.unanswered(working_days=days))
        for stored in closed:
            self._report(
                f"{_change(stored)}. No answer within {days} working days, so the question "
                "is closed and nothing was changed."
            )
        if problem is not None:
            raise problem
        return len(closed)

    # --- the standing work -----------------------------------------------------------

    async def tick(self, chat: ChatPort) -> None:
        """One round of the bot's standing work. Call it every few seconds.

        Reading what people wrote and asking them about it are two pieces of
        work, and trouble with one does not stop the other. After a failure
        each waits before trying again, a little longer each time, and says
        what is wrong once instead of on every try.
        """
        now = self._clock.now()
        if not self._reading.waiting(now):
            try:
                if self._sweep_at is None or now >= self._sweep_at:
                    await self.catch_up(chat)
                    self._tidy(now)
                    self._sweep_at = now + SWEEP_EVERY
                await self.read_due()
                await self.read_notes_due(chat)
                await self.read_replies_due()
            except PortError as error:
                if self._reading.failed(error, now):
                    self._say("Held up.", error, KEPT)
            else:
                if self._reading.over():
                    self._report("Working again.")
        if not self._asking.waiting(now):
            try:
                self.give_up_unsent()
                await self.send_pending()
                if self._close_at is None or now >= self._close_at:
                    await self.expire_unanswered()
                    self._close_at = now + SWEEP_EVERY
            except PortError as error:
                if self._asking.failed(error, now):
                    self._say("Questions held up.", error, STILL_READING)
            else:
                if self._asking.over():
                    self._report("Questions are no longer held up.")

    # --- internals -------------------------------------------------------------------

    async def _find(self, statement: Statement) -> list[Proposal] | None:
        """What one person's words say that Jira does not. None when they could not be used.

        Words too long for the model, or that it cannot answer usably even at a
        second try, are dropped with a word about why.
        """
        if self._model is None:
            raise PortError(
                "No usable model is connected.",
                "Run `hygienebot connect llm`, then start the bot again.",
            )
        team = self._team
        dropped: list[PortError] = []
        found = await detect_status_drift(
            [statement],
            self._tracker,
            self._model,
            project=team.project,
            tracker_id=team.tracker_id,
            chat_id=lambda tracker_id: team.chat_id(tracker_id) or "",
            owner_id=team.owner_chat_id,
            on_dropped=lambda _statement, error: dropped.append(error),
        )
        if dropped:
            self._not_read(dropped[0])
            return None
        return found

    async def _ask(
        self, proposals: Sequence[StoredProposal], *, say_unsent: bool
    ) -> PortError | None:
        """Ask each person about their proposals, in one message each, and say what became of each.

        Returns the first reason a proposal could not be sent. With `say_unsent`,
        each proposal still pending is also reported with that reason.
        """
        problem: PortError | None = None
        for theirs in by_recipient(proposals):
            after, failed = await self._flow.send(theirs)
            problem = problem or failed
            for stored in after:
                if stored.state is not ProposalState.PENDING:
                    self._report(_result(stored))
                elif say_unsent:
                    self._report(f"{_change(stored)}. Not sent yet: {failed}")
        return problem

    def _on_the_team(self, author_id: str, did: str = "wrote in the standup channel") -> bool:
        if self._team.knows(author_id):
            return True
        if author_id not in self._strangers:
            # Said once for each person, not for every message they write.
            self._strangers.add(author_id)
            self._report(
                f"{author_id} {did} but is not on the team list, "
                "so what they write is not kept or read. `hygienebot team set` adds people."
            )
        return False

    def _tidy(self, now: datetime) -> None:
        skipped = self._capture.skip_older_than(now - MAX_AGE)
        if skipped:
            self._report(
                f"Gave up on {skipped} message(s) that waited more than "
                f"{MAX_AGE.days} days to be read."
            )
        self._capture.purge(now - KEEP_TEXT)

    def _not_read(self, error: PortError) -> None:
        """Say why an update was dropped. It is not tried again."""
        self._report(f"Not read. {error}")
        if error.fix:
            self._report(f"Fix: {error.fix}")

    def _say(self, what: str, error: PortError, then: str) -> None:
        self._report(f"{what} {error}")
        if error.fix:
            self._report(f"Fix: {error.fix}")
        self._report(then)
