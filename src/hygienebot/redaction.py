"""Keep secrets and personal details out of logs and command output.

Three layers:

1. Values the bot knows to be secret are registered and replaced exactly, in
   plain and percent-encoded form.
2. Text shaped like a credential is replaced by pattern, so a token the bot
   never registered still does not reach a log line.
3. Email addresses and the user's home folder are replaced, because logs and
   reports get pasted into public issues.

The token patterns are the same ones scripts/public_guard.py uses. That script
has to stay standalone, so tests/test_redaction.py checks the two lists match.
"""

from __future__ import annotations

import logging
import math
import re
import sys
import threading
import traceback
from pathlib import Path
from types import TracebackType
from urllib.parse import quote

REDACTED = "[REDACTED]"
EMAIL_REDACTED = "[email]"
MIN_SECRET_LENGTH = 6

TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bxox[a-z]-[0-9A-Za-z-]{10,}"),
    re.compile(r"\bxoxe\.xox[a-z]-[0-9A-Za-z-]{10,}"),
    re.compile(r"\bxapp-[0-9]+-[0-9A-Za-z-]{10,}"),
    re.compile(r"\b[MNO][0-9A-Za-z_-]{23,27}\.[0-9A-Za-z_-]{6,7}\.[0-9A-Za-z_-]{27,}"),
    re.compile(r"hooks\.slack\.com/(?:services|workflows|triggers)/[0-9A-Za-z/_-]{20,}"),
    re.compile(r"\bAT[A-Z]TT3[0-9A-Za-z_=-]{20,}"),
    re.compile(r"\bATOA[0-9A-Za-z_=-]{20,}"),
    re.compile(r"\bATBB[0-9A-Za-z]{24,}"),
    re.compile(r"\bsk-ant-[0-9A-Za-z_-]{20,}"),
    re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[0-9A-Za-z_-]{32,}"),
    re.compile(r"\bxai-[0-9A-Za-z]{40,}"),
    re.compile(r"\bgsk_[0-9A-Za-z]{30,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    re.compile(r"\b(?:ya29\.[0-9A-Za-z_-]{20,}|GOCSPX-[0-9A-Za-z_-]{20,})"),
    re.compile(r"\b(?:gh[pousr]_[0-9A-Za-z]{30,}|github_pat_[0-9A-Za-z_]{30,})"),
    re.compile(r"\bdckr_pat_[0-9A-Za-z_-]{20,}"),
    re.compile(r"\bpypi-AgE[0-9A-Za-z_-]{40,}"),
    re.compile(r"\bhf_[0-9A-Za-z]{30,}"),
    re.compile(r"\b(?:ntn_|secret_)[0-9A-Za-z]{40,}"),
    re.compile(r"\btskey-[0-9A-Za-z-]{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[0-9A-Za-z_-]{8,}\.eyJ[0-9A-Za-z_-]{8,}\.[0-9A-Za-z_-]{8,}"),
    re.compile(r"(?<![0-9A-Za-z_=-])[0-9A-Za-z_-]{43}=(?![0-9A-Za-z_=-])"),
)

# Shapes where group 1 is kept and group 2 is the secret.
_KEEP_THEN_SECRET: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)(\bauthorization['\"]?\s*[:=]\s*['\"]?(?:(?:bearer|basic|token)\s+)?)"
        r"([0-9A-Za-z._~+/=-]{8,})"
    ),
    re.compile(r"(?i)(\b(?:bearer|basic)\s+)([0-9A-Za-z._~+/=-]*[0-9][0-9A-Za-z._~+/=-]*)"),
    re.compile(r"(?i)(\bx-(?:api-key|api-token|auth-token)['\"]?\s*[:=]\s*['\"]?)([^\s'\"]{8,})"),
    re.compile(r"(?i)(\b(?:set-)?cookie['\"]?\s*[:=]\s*['\"]?[^\s'\"=;]{1,40}=)([^\s'\";]{8,})"),
    re.compile(
        r"(?i)([?&](?:access_token|token|api_key|apikey|key|secret|password|signature|sig)=)"
        r"([^&\s'\"<>]{6,})"
    ),
    re.compile(r"((?:\s-u|\s--user)[\s=]+['\"]?[^\s:'\"]+:)([^\s'\"]{4,})"),
    re.compile(r"((?<![a-z0-9+.-])[a-z][a-z0-9+.-]*://[^/\s:@'\"<>]+:)([^/\s:@'\"<>]+)(?=@)"),
)
# A sensitive name followed by a value: group 1 is kept, group 2 is judged.
_SENSITIVE = r"(?:secret|token|passw(?:or)?d|passphrase|pwd|credential|key)"
_ASSIGNMENT = re.compile(
    rf"(?i)((?<![a-z0-9_.-])[a-z0-9_.-]*{_SENSITIVE}[a-z0-9_.-]*['\"\]]{{0,2}}\s*[:=]\s*['\"]?)"
    r"([^\s'\"#,;&|)<>]{12,})"
)
# A long run of mixed-case letters and digits. No slash, so file paths survive.
_LONG_RUN = re.compile(r"(?<![0-9A-Za-z+_=-])[0-9A-Za-z+_=-]{32,}(?![0-9A-Za-z+_=-])")
_EMAIL = re.compile(
    r"(?<![\w.+-])[\w.+-]+(?:@|%40)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"
)


def _entropy(value: str) -> float:
    counts: dict[str, int] = {}
    for char in value:
        counts[char] = counts.get(char, 0) + 1
    total = len(value)
    return -sum((n / total) * math.log2(n / total) for n in counts.values())


def _looks_generated(value: str) -> bool:
    return any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


def _looks_like_bare_secret(value: str) -> bool:
    return (
        any(c.isdigit() for c in value)
        and any(c.islower() for c in value)
        and any(c.isupper() for c in value)
        and _entropy(value) >= 4.5
    )


class Redactor:
    """Replaces registered secret values, credential-shaped text and personal details."""

    def __init__(self, home: Path | None = None) -> None:
        self._values: set[str] = set()
        self._lock = threading.Lock()
        self._home = self._home_spellings(home)

    @staticmethod
    def _home_spellings(home: Path | None) -> tuple[str, ...]:
        try:
            resolved = (home or Path.home()).resolve()
        except (OSError, RuntimeError):
            return ()
        spellings = {str(resolved), resolved.as_posix()}
        # A home folder at a drive or filesystem root would redact everything.
        return tuple(sorted((s for s in spellings if len(s) > 3), key=len, reverse=True))

    def register(self, value: str) -> None:
        """Remember a secret value so it is removed wherever it appears."""
        if len(value) < MIN_SECRET_LENGTH:
            return
        with self._lock:
            self._values.add(value)
            encoded = quote(value, safe="")
            if encoded != value:
                self._values.add(encoded)

    def clear(self) -> None:
        with self._lock:
            self._values.clear()

    def redact(self, text: str) -> str:
        with self._lock:
            values = sorted(self._values, key=len, reverse=True)
        for value in values:
            if value in text:
                text = text.replace(value, REDACTED)
        for pattern in TOKEN_PATTERNS:
            text = pattern.sub(REDACTED, text)
        for pattern in _KEEP_THEN_SECRET:
            text = pattern.sub(lambda m: f"{m.group(1)}{REDACTED}", text)
        text = _ASSIGNMENT.sub(
            lambda m: f"{m.group(1)}{REDACTED}" if _looks_generated(m.group(2)) else m.group(0),
            text,
        )
        text = _LONG_RUN.sub(
            lambda m: REDACTED if _looks_like_bare_secret(m.group(0)) else m.group(0), text
        )
        text = _EMAIL.sub(EMAIL_REDACTED, text)
        for spelling in self._home:
            text = text.replace(spelling, "~")
        return text


REDACTOR = Redactor()


def redact(text: str) -> str:
    """Redact with the process-wide redactor."""
    return REDACTOR.redact(text)


class RedactingFormatter(logging.Formatter):
    """Formats a record, then redacts the whole line, traceback included."""

    def __init__(self, fmt: str | None = None, redactor: Redactor = REDACTOR) -> None:
        super().__init__(fmt)
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        return self._redactor.redact(super().format(record))


def _print_uncaught(
    kind: type[BaseException], error: BaseException, trace: TracebackType | None
) -> None:
    text = "".join(traceback.format_exception(kind, error, trace))
    sys.stderr.write(redact(text))


def _print_uncaught_in_thread(args: threading.ExceptHookArgs) -> None:
    if args.exc_value is not None:
        _print_uncaught(args.exc_type, args.exc_value, args.exc_traceback)


def configure_logging(level: str = "INFO") -> None:
    """Route logs, warnings and uncaught errors through the redactor."""
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # Migration progress is noise at start-up; problems still surface as warnings.
    logging.getLogger("alembic").setLevel(logging.WARNING)
    # The HTTP client logs the address of every request. That is noise, and for a
    # tracker it names a private site in a report that is meant to be pasted.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    # Slack's library logs each Socket Mode session it opens, with its identifier.
    logging.getLogger("slack_sdk").setLevel(logging.WARNING)
    logging.captureWarnings(True)
    sys.excepthook = _print_uncaught
    threading.excepthook = _print_uncaught_in_thread
