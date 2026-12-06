"""Reading the standup channel: each person's update, once they have gone quiet.

What a person on the team writes is stored the moment it arrives. Their
messages are read together, as one update, once they have written nothing new
for the team's quiet period. Whatever was written while the bot was not
listening is fetched from the channel's history, so stopping the bot loses
nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

from hygienebot.clock import Clock
from hygienebot.detection.drift import Statement, detect_status_drift
from hygienebot.ports import ChannelEvent, ChatPort, ModelPort, PortError, TrackerPort
from hygienebot.services.capture import CaptureService
from hygienebot.services.flow import ANSWER_WITHIN_WORKING_DAYS, ProposalFlow, by_recipient
from hygienebot.services.proposals import ProposalService, ProposalState, StoredProposal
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

Report = Callable[[str], None]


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
    return f"{_change(stored)}. Not sent: {stored.note}"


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
        self._retry_at: datetime | None = None
        self._failures = 0
        self._problem: str | None = None

    # --- what arrives ------------------------------------------------------------

    def heard(self, event: ChannelEvent) -> None:
        """Take in something that happened in a channel, the moment it arrives."""
        message = event.message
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

    async def catch_up(self, chat: ChatPort) -> int:
        """Fetch what was written in the channel while the bot was not listening.

        Returns how many messages were new or had newer wording.
        """
        channel = self._team.channel
        now = self._clock.now()
        position = self._capture.position(channel)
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

    async def read(self, speaker: str, text: str) -> int:
        """One person's update: find what Jira is missing, store it, and ask each owner once.

        Each owner gets one message about everything the update raised for them.

        Returns how many proposals were new. PortError means the tracker or the
        model could not be asked. Nothing is stored in that case, so the same
        update can be read again later. An update too long for the model, or
        one it cannot answer usably even at a second try, is dropped with a
        word about why.
        """
        if not self._team.knows(speaker):
            self._report(f"{speaker} is not on the team list, so there is nothing to compare.")
            return 0
        if self._model is None:
            raise PortError(
                "No usable model is connected.",
                "Run `hygienebot connect llm`, then start the bot again.",
            )
        team = self._team
        dropped: list[PortError] = []
        found = await detect_status_drift(
            [Statement(author_id=speaker, text=text)],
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
            return 0
        if not found:
            self._report(
                "Nothing to ask about: the update matches Jira, or says nothing about a ticket."
            )
        new: list[StoredProposal] = []
        for proposal in found:
            line = f"{proposal.issue}: {proposal.from_value} -> {proposal.to_value}"
            if not proposal.to:
                self._report(f"{line}. Not sent: the ticket's owner is not on the team list.")
                continue
            stored = self._proposals.record(proposal)
            if stored is None:
                self._report(f"{line}. Not sent: this was asked before.")
                continue
            new.append(stored)
        # What cannot be sent now stays pending. `send_pending` asks once the trouble is over.
        await self._ask(new, say_unsent=True)
        return len(new)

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

        After a failure it waits before trying again, a little longer each time,
        and says what is wrong once instead of on every try.
        """
        now = self._clock.now()
        if self._retry_at is not None and now < self._retry_at:
            return
        try:
            if self._sweep_at is None or now >= self._sweep_at:
                await self.catch_up(chat)
                self._tidy(now)
                await self.expire_unanswered()
                self._sweep_at = now + SWEEP_EVERY
            await self.send_pending()
            await self.read_due()
        except PortError as error:
            self._held_up(error, now)
        else:
            if self._problem is not None:
                self._report("Working again.")
            self._failures, self._retry_at, self._problem = 0, None, None

    # --- internals -------------------------------------------------------------------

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

    def _on_the_team(self, author_id: str) -> bool:
        if self._team.knows(author_id):
            return True
        if author_id not in self._strangers:
            # Said once for each person, not for every message they write.
            self._strangers.add(author_id)
            self._report(
                f"{author_id} wrote in the standup channel but is not on the team list, "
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

    def _held_up(self, error: PortError, now: datetime) -> None:
        self._retry_at = now + RETRY_AFTER[min(self._failures, len(RETRY_AFTER) - 1)]
        self._failures += 1
        problem = str(error)
        if problem == self._problem:
            return
        self._problem = problem
        self._report(f"Held up. {problem}")
        if error.fix:
            self._report(f"Fix: {error.fix}")
        self._report("What people write is kept, and the bot tries again by itself.")
