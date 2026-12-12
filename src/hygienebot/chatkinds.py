"""What differs between chat systems, as far as the bot's logic has to know.

Logic builds a message from plain words and asks the chat system's kind to
make them safe and to mark what is bold. It never writes markup itself, so
the same question reads right in each chat system.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass


def _angle_safe(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# Every character Markdown gives a meaning to. A backslash in front takes it away.
_MARKDOWN_MARKS = re.compile(r"([\\`*_~|<>\[\]()#+\-.!:])")


def _markdown_safe(text: str) -> str:
    # An @ cannot be escaped with a backslash. A space of no width after it
    # stops the chat system from reading a name or @everyone into it.
    return _MARKDOWN_MARKS.sub(r"\\\1", text).replace("@", "@​")


@dataclass(frozen=True)
class ChatKind:
    """One chat system: its name, its member IDs, and how its messages are marked up."""

    name: str
    member_id: re.Pattern[str]
    member_id_looks: str
    """What a member ID looks like, to finish the sentence "which looks like"."""
    member_id_help: str
    """Where a person finds a member ID."""
    where_messages_are: str
    """Where a person finds a direct message from the bot."""
    most_asked_at_once: int
    """How many questions, each with its buttons, one message can hold."""
    _safe: Callable[[str], str]
    _bold: str

    def plain(self, text: str) -> str:
        """Text from a person, the tracker or a model, made safe to show in a message."""
        return self._safe(text)

    def bold(self, safe_text: str) -> str:
        """Words that are already safe, marked to stand out."""
        return f"{self._bold}{safe_text}{self._bold}"


SLACK = ChatKind(
    name="Slack",
    member_id=re.compile(r"[UW][A-Z0-9]{5,}"),
    member_id_looks="U followed by letters and digits",
    member_id_help="Copy it from your Slack profile: the three dots, then Copy member ID.",
    where_messages_are="In Slack it is under Apps, from the bot.",
    most_asked_at_once=10,
    _safe=_angle_safe,
    _bold="*",
)

DISCORD = ChatKind(
    name="Discord",
    member_id=re.compile(r"[0-9]{17,20}"),
    member_id_looks="17 to 20 digits",
    member_id_help=(
        "In Discord, switch on Developer Mode under User Settings, Advanced. Then "
        "right-click the person and choose Copy User ID."
    ),
    where_messages_are="In Discord it is under Direct Messages, from the bot.",
    most_asked_at_once=4,
    _safe=_markdown_safe,
    _bold="**",
)

CHAT_KINDS: tuple[ChatKind, ...] = (SLACK, DISCORD)
