"""Standup notes one person took for the team: working out who said each line.

This is done by rule, never by the model, because the answer decides whose
tickets a line is compared with and who is asked. A line counts as a person's
only when the notes name them. Anything else goes back to whoever sent the
notes.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

# What may stand in front of a name: a bullet, a number, a heading mark, bold.
_LEAD = re.compile(r"^\s*(?:[-*•–—]+\s+|\d+[.)]\s+|#+\s+)?")  # noqa: RUF001 - the dashes people type
_DRESSING = str.maketrans("", "", "*_`")
# A colon, or a hyphen or dash with a space on each side.
_SPLIT = re.compile(r"\s*(?::|\s[-–—]\s)\s*")  # noqa: RUF001
_MENTION = re.compile(r"^@?<?@?([A-Z0-9]{6,})(?:\|[^>]*)?>?$")
LONGEST_NAME_WORDS = 4


@dataclass(frozen=True)
class Named:
    """Someone notes can name: what they are called, and who they are in chat."""

    name: str
    chat_id: str


@dataclass(frozen=True)
class Notes:
    """Notes sorted by who said what."""

    said: dict[str, str]
    """Each named person's lines as one text, by their id in chat, in the order first named."""
    unknown: tuple[str, ...]
    """Lines no name on the team could be put to, as written."""


def _key(text: str) -> str:
    return " ".join(text.translate(_DRESSING).casefold().split())


def _names(people: Sequence[Named]) -> dict[str, str]:
    """Every way to name one person and only that person, mapped to their id in chat."""
    names: dict[str, str] = {}
    firsts: dict[str, list[str]] = {}
    for person in people:
        full = _key(person.name)
        if not full:
            continue
        names[full] = person.chat_id
        firsts.setdefault(full.split()[0], []).append(person.chat_id)
    for first, ids in firsts.items():
        # A first name counts only when one person on the team has it.
        if len(ids) == 1:
            names.setdefault(first, ids[0])
    return names


def _who(label: str, names: dict[str, str], ids: set[str]) -> str | None:
    key = _key(label)
    if key in names:
        return names[key]
    mention = _MENTION.match(label.translate(_DRESSING).strip())
    if mention and mention.group(1) in ids:
        return mention.group(1)
    return None


def _could_be_a_name(label: str) -> bool:
    words = label.translate(_DRESSING).split()
    return 0 < len(words) <= LONGEST_NAME_WORDS and not any(c.isdigit() for c in label)


def attribute(text: str, people: Sequence[Named]) -> Notes:
    """Sort notes by who said what.

    A line that starts with a teammate's name and a colon or dash is theirs,
    and so are the lines under it up to the next blank line or the next name.
    A name alone on a line heads the lines under it the same way. A line that
    starts with a name nobody on the team has ends the lines of the person
    before it, so one person's words are never put to another.
    """
    names = _names(people)
    ids = {person.chat_id for person in people}
    said: dict[str, list[str]] = {}
    unknown: list[str] = []
    current: str | None = None
    headed = False  # The current person was named alone on a line, with nothing under it yet.

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            if not headed:
                current = None
            continue
        if not any(c.isalnum() for c in line):
            continue  # A rule or other decoration.
        body = _LEAD.sub("", line, count=1)
        label, *rest = _SPLIT.split(body, maxsplit=1)
        words = rest[0].strip() if rest else ""

        alone = _who(body.rstrip(":"), names, ids)
        if alone is not None:
            current, headed = alone, True
            said.setdefault(alone, [])
            continue
        if rest:
            named = _who(label, names, ids)
            if named is not None:
                current, headed = named, not words
                said.setdefault(named, [])
                if words:
                    said[named].append(words)
                continue
            if _could_be_a_name(label):
                # Someone the team list does not have, or a label such as "Blockers".
                current, headed = None, False
                unknown.append(line)
                continue
        if current is None:
            unknown.append(line)
        else:
            headed = False
            said[current].append(body)

    return Notes(
        said={who: "\n".join(lines) for who, lines in said.items() if lines},
        unknown=tuple(unknown),
    )
