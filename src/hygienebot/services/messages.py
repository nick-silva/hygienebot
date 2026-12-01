"""Messages the bot sends, each one recorded."""

from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from hygienebot.clock import Clock
from hygienebot.datahome.db import transaction
from hygienebot.datahome.models import EventRow
from hygienebot.ports import ChatPort, SentMessage


class MessageService:
    def __init__(self, sessions: sessionmaker[Session], clock: Clock) -> None:
        self._sessions = sessions
        self._clock = clock

    async def send_direct(
        self, chat: ChatPort, user_id: str, text: str, *, actor: str, purpose: str
    ) -> SentMessage:
        """Send one direct message and add it to the history. The text itself is not stored."""
        sent = await chat.send_direct_message(user_id, text)
        with transaction(self._sessions) as session:
            session.add(
                EventRow(
                    at=self._clock.now(),
                    actor=actor,
                    kind="message.sent",
                    subject=user_id,
                    data={"purpose": purpose, "ts": sent.ts},
                )
            )
        return sent
