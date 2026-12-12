#!/usr/bin/env python3
"""Public-repository guard.

Everything committed to this repository is public and stays public. This script
blocks secrets, personal details and risky files before they are committed or
pushed, and re-checks the whole history in CI.

It uses the standard library only, so it runs before any dependency is installed.

Modes (combine freely):

    --staged            scan what is staged for the next commit
    --identity          check the author and committer email of the next commit
    --message FILE      scan a commit message file
    --commits SHA...    scan the changes, messages and identities of these commits
    --tree REV...       scan every file as it is in these commits
    --tags              scan the messages of annotated tags
    --history           --commits for every commit reachable from any ref, plus --tags
    --all               scan every tracked file in the working tree
    PATH...             scan the given files

Exit status is 0 when clean, 1 when anything is found, and 2 when the guard
could not run. A guard that cannot run is a failure, never a pass.

A finding never repeats the suspected secret. At most it shows the first four
characters of a long value, and its length.

A line that carries the words `public-guard: allow` is skipped by the content
rules. Private terms (see below) are never skippable.

Private terms: put strings that must never be published, one per line, in
`.git/info/public-guard-denylist` (git never commits that file) or in the file
named by the PUBLIC_GUARD_DENYLIST environment variable. Matching ignores case.

No scanner catches everything. This one cannot read images, cannot recognize a
password made of ordinary words unless it is assigned to a password-like name,
and knows only the credential formats listed below. Review what you commit.
"""

from __future__ import annotations

import argparse
import fnmatch
import ipaddress
import math
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

ALLOW_PRAGMA = "public-guard: allow"
MAX_FILE_BYTES = 1_000_000
MAX_LINE_CHARS = 20_000
ZERO_SHA = "0" * 40
DENYLIST_NAME = "public-guard-denylist"


class GuardError(Exception):
    """The guard cannot do its job. Reported as a failure, never as a pass."""


@dataclass(frozen=True)
class Finding:
    where: str
    rule: str
    detail: str

    def render(self) -> str:
        return f"{self.where}: [{self.rule}] {self.detail}"


def mask(value: str) -> str:
    """Describe a suspected secret without repeating it."""
    if len(value) <= 8:
        return f"({len(value)} chars)"
    return f"{value[:4]}...({len(value)} chars)"


# --------------------------------------------------------------------------- #
# Deciding whether a value looks like a credential
# --------------------------------------------------------------------------- #

PLACEHOLDER_MARKERS = (
    "example",
    "placeholder",
    "changeme",
    "change-me",
    "redacted",
    "xxxx",
    "your",
    "dummy",
    "sample",
    "<",
    ">",
    "${",
    "{{",
    "$(",
    "%(",
    "...",
    "****",
)
# Words joined by separators: a slug, a constant name, a file path, or a dotted
# name such as package.module._helper, where two separators can meet.
WORDS = re.compile(r"[a-z]+(?:[-_./]+[a-z]+)+|[A-Z]+(?:[-_./]+[A-Z]+)+")
# A slot to be filled in later, as in a format string or a shell template.
TEMPLATE_SLOT = re.compile(r"\{[^{}\s]*\}")


def shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for char in value:
        counts[char] = counts.get(char, 0) + 1
    total = len(value)
    return -sum((n / total) * math.log2(n / total) for n in counts.values())


def is_placeholder(value: str) -> bool:
    lowered = value.lower()
    if any(marker in lowered for marker in PLACEHOLDER_MARKERS):
        return True
    return TEMPLATE_SLOT.search(value) is not None


def looks_random(value: str) -> bool:
    """True for values that look generated, not written: a token, not a word."""
    if is_placeholder(value):
        return False
    entropy = shannon_entropy(value)
    has_digit = any(c.isdigit() for c in value)
    has_alpha = any(c.isalpha() for c in value)
    if len(value) >= 12 and has_digit and has_alpha and entropy >= 3.5:
        return True
    # Letters only: long, varied, and not a slug or a constant name.
    return len(value) >= 20 and entropy >= 4.0 and not WORDS.fullmatch(value)


def looks_like_bare_secret(value: str) -> bool:
    """A long, varied run of mixed-case letters and digits, with no name needed."""
    if is_placeholder(value):
        return False
    has_digit = any(c.isdigit() for c in value)
    has_lower = any(c.islower() for c in value)
    has_upper = any(c.isupper() for c in value)
    return has_digit and has_lower and has_upper and shannon_entropy(value) >= 4.5


def not_placeholder(value: str) -> bool:
    return not is_placeholder(value)


# --------------------------------------------------------------------------- #
# Content rules
# --------------------------------------------------------------------------- #

# Credential formats this project handles or sits near. A match is always a finding.
TOKEN_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("slack-token", re.compile(r"\bxox[a-z]-[0-9A-Za-z-]{10,}")),
    ("slack-token", re.compile(r"\bxoxe\.xox[a-z]-[0-9A-Za-z-]{10,}")),
    ("slack-app-token", re.compile(r"\bxapp-[0-9]+-[0-9A-Za-z-]{10,}")),
    (
        "discord-bot-token",
        re.compile(r"\b[MNO][0-9A-Za-z_-]{23,27}\.[0-9A-Za-z_-]{6,7}\.[0-9A-Za-z_-]{27,}"),
    ),
    (
        "slack-webhook",
        re.compile(r"hooks\.slack\.com/(?:services|workflows|triggers)/[0-9A-Za-z/_-]{20,}"),
    ),
    ("atlassian-api-token", re.compile(r"\bAT[A-Z]TT3[0-9A-Za-z_=-]{20,}")),
    ("atlassian-oauth-secret", re.compile(r"\bATOA[0-9A-Za-z_=-]{20,}")),
    ("bitbucket-app-password", re.compile(r"\bATBB[0-9A-Za-z]{24,}")),
    ("anthropic-key", re.compile(r"\bsk-ant-[0-9A-Za-z_-]{20,}")),
    ("openai-key", re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[0-9A-Za-z_-]{32,}")),
    ("xai-key", re.compile(r"\bxai-[0-9A-Za-z]{40,}")),
    ("groq-key", re.compile(r"\bgsk_[0-9A-Za-z]{30,}")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    (
        "google-oauth",
        re.compile(r"\b(?:ya29\.[0-9A-Za-z_-]{20,}|GOCSPX-[0-9A-Za-z_-]{20,})"),
    ),
    (
        "github-token",
        re.compile(r"\b(?:gh[pousr]_[0-9A-Za-z]{30,}|github_pat_[0-9A-Za-z_]{30,})"),
    ),
    ("docker-hub-token", re.compile(r"\bdckr_pat_[0-9A-Za-z_-]{20,}")),
    ("pypi-token", re.compile(r"\bpypi-AgE[0-9A-Za-z_-]{40,}")),
    ("huggingface-token", re.compile(r"\bhf_[0-9A-Za-z]{30,}")),
    ("notion-token", re.compile(r"\b(?:ntn_|secret_)[0-9A-Za-z]{40,}")),
    ("tailscale-key", re.compile(r"\btskey-[0-9A-Za-z-]{20,}")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----")),
    (
        "jwt",
        re.compile(r"\beyJ[0-9A-Za-z_-]{8,}\.eyJ[0-9A-Za-z_-]{8,}\.[0-9A-Za-z_-]{8,}"),
    ),
    # The format of the bot's own encryption key.
    ("fernet-key", re.compile(r"(?<![0-9A-Za-z_=-])[0-9A-Za-z_-]{43}=(?![0-9A-Za-z_=-])")),
)

# Shapes where the value sits in group 1 and a check decides whether it is a secret.
GATED_RULES: tuple[tuple[str, re.Pattern[str], Callable[[str], bool]], ...] = (
    (
        "auth-header",
        re.compile(
            r"(?i)\bauthorization['\"]?\s*[:=]\s*['\"]?"
            r"(?:(?:bearer|basic|token)\s+)?([0-9A-Za-z._~+/=-]{16,})"
        ),
        looks_random,
    ),
    (
        "bearer-token",
        re.compile(r"(?i)\b(?:bearer|basic)\s+([0-9A-Za-z._~+/=-]{16,})"),
        looks_random,
    ),
    (
        "api-key-header",
        re.compile(
            r"(?i)\bx-(?:api-key|api-token|auth-token)['\"]?\s*[:=]\s*['\"]?([^\s'\"]{12,})"
        ),
        looks_random,
    ),
    (
        "cookie",
        re.compile(r"(?i)\b(?:set-)?cookie['\"]?\s*[:=]\s*['\"]?[^\s'\"=;]{1,40}=([^\s'\";]{12,})"),
        looks_random,
    ),
    (
        "query-token",
        re.compile(
            r"(?i)[?&](?:access_token|token|api_key|apikey|key|secret|password|signature|sig)"
            r"=([^&\s'\"<>]{8,})"
        ),
        looks_random,
    ),
    (
        "command-credentials",
        re.compile(r"(?:\s-u|\s--user)[\s=]+['\"]?[^\s:'\"]+:([^\s'\"]{6,})"),
        not_placeholder,
    ),
    (
        "url-credentials",
        re.compile(r"(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*://[^/\s:@'\"<>]+:([^/\s:@'\"<>]+)@"),
        not_placeholder,
    ),
)

SENSITIVE = r"(?:secret|token|passw(?:or)?d|passphrase|pwd|credential|key)"
SENSITIVE_WORD = re.compile(rf"(?i){SENSITIVE}")
LOGIN_WORD = r"(?:passw(?:or)?d|passphrase|pwd)"

# A sensitive name with a quoted, random-looking value, in code, JSON or YAML.
QUOTED_ASSIGNMENT = re.compile(
    rf"(?i)(?<![a-z0-9_.-])([a-z0-9_.-]*{SENSITIVE}[a-z0-9_.-]*)['\"\]]{{0,2}}\s*[:=]\s*"
    r"(['\"])([^'\"\s]{12,})\2"
)
# A password-like name with any quoted value, spaces included.
PASSWORD_ASSIGNMENT = re.compile(
    rf"(?i)(?<![a-z0-9_.-])([a-z0-9_.-]*{LOGIN_WORD}[a-z0-9_.-]*)['\"\]]{{0,2}}\s*[:=]\s*"
    r"(['\"])([^'\"]{6,})\2"
)
# A sensitive name with an unquoted value: env files, shell, Compose, Dockerfiles.
BARE_ASSIGNMENT = re.compile(
    rf"(?i)(?<![a-z0-9_.-])([a-z0-9_]*{SENSITIVE}[a-z0-9_]*)\s*[:=]\s*"
    r"([^\s'\"#,;&|)<>$`\[{]{12,})"
)
# The space-separated forms that setx and a Dockerfile ENV line use.
SPACED_ASSIGNMENT = re.compile(
    rf"(?i)(?:^|\s)(?:setx|env)\s+([a-z0-9_]*{SENSITIVE}[a-z0-9_]*)\s+([^\s'\"]{{12,}})"
)
# any quoted token-like literal, on a line that mentions a sensitive word
QUOTED_LITERAL = re.compile(r"(['\"])([0-9A-Za-z+/=_.~-]{16,})\1")
# A long run of mixed-case letters and digits, with no name needed. A slash is
# left out on purpose: with it, every long file path would look like a secret.
LONG_RUN = re.compile(r"(?<![0-9A-Za-z+_=-])[0-9A-Za-z+_=-]{32,}(?![0-9A-Za-z+_=-])")

EMAIL = re.compile(
    r"(?<![\w.+-])([\w.+-]+)(@|%40)([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})\b"
)
ALLOWED_EMAIL_DOMAINS = {
    "example.com",
    "example.org",
    "example.net",
    "example.invalid",
    "users.noreply.github.com",
}
ALLOWED_EMAILS = {
    "noreply@anthropic.com",
    "noreply@github.com",
    "git@github.com",
}
ALLOWED_IDENTITY_DOMAINS = {"users.noreply.github.com"}
ALLOWED_IDENTITY_EMAILS = {"noreply@github.com"}

USER_PATHS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b[a-z]:[\\/]+users[\\/]+([^\\/\s\"'<>|:*?]+)"),
    re.compile(r"(?i)(?<![\w/])/(?:mnt/)?[a-z]/users/([^/\s\"'<>]+)"),
    re.compile(r"/(?:Users)/([^/\s\"'<>]+)"),
    re.compile(r"/(?:home)/([^/\s\"'<>]+)"),
)
GENERIC_USER_NAMES = {
    "public",
    "default",
    "shared",
    "you",
    "user",
    "username",
    "name",
    "me",
    "runner",
    "runneradmin",
    "app",
    "ubuntu",
    "vscode",
    "nonroot",
    "hygienebot",
    "%username%",
    "$user",
    "${user}",
}

MACHINE_NAMES: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![\\\w])\\\\[A-Za-z0-9][A-Za-z0-9._-]*\\[^\s\\]"),
    re.compile(r"\b(?:DESKTOP|LAPTOP)-[A-Z0-9]{6,8}\b"),
)

WORKSPACE_ADDRESS = re.compile(
    r"(?i)(?<![\w.-])([a-z0-9][a-z0-9-]*)\.(atlassian\.net|slack\.com)\b"
)
GENERIC_SUBDOMAINS = {
    "your-team",
    "your-site",
    "your-domain",
    "your-workspace",
    "yourteam",
    "yoursite",
    "example",
    "api",
    "app",
    "hooks",
    "files",
    "status",
    "my",
    "docs",
    "get",
    "www",
    "edgeapi",
    "support",
    "community",
    "developer",
    "id",
    "auth",
}

ACCOUNT_ID = re.compile(r"(?i)\baccount[_-]?id['\"]?\s*[:=]\s*['\"]?([0-9a-f:-]{20,})")
SLACK_ID = re.compile(r"\b[TUWCDGB]0[A-Z0-9]{7,10}\b")
# Discord names every server, channel and person by a long number.
DISCORD_ID = re.compile(r"(?<![0-9A-Za-z_.-])[0-9]{17,20}(?![0-9A-Za-z_.-])")
FEWEST_DIGITS_IN_A_REAL_ID = 5
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")


def is_python(path: str) -> bool:
    return path.lower().endswith((".py", ".pyi"))


def _secret_findings(line: str, *, python: bool) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for rule, pattern in TOKEN_RULES:
        for match in pattern.finditer(line):
            found.append((rule, mask(match.group(0))))
    for rule, pattern, is_secret in GATED_RULES:
        for match in pattern.finditer(line):
            if is_secret(match.group(1)):
                found.append((rule, mask(match.group(1))))

    for match in PASSWORD_ASSIGNMENT.finditer(line):
        if not is_placeholder(match.group(3)):
            found.append(("secret-assignment", f"{match.group(1)} = {mask(match.group(3))}"))
    for match in QUOTED_ASSIGNMENT.finditer(line):
        if looks_random(match.group(3)):
            found.append(("secret-assignment", f"{match.group(1)} = {mask(match.group(3))}"))
    if not python:
        # In Python a secret has to be a quoted string, so these two rules would
        # only ever flag ordinary expressions there.
        for pattern in (BARE_ASSIGNMENT, SPACED_ASSIGNMENT):
            for match in pattern.finditer(line):
                if looks_random(match.group(2)):
                    found.append(
                        ("secret-assignment", f"{match.group(1)} = {mask(match.group(2))}")
                    )
    if SENSITIVE_WORD.search(line):
        for match in QUOTED_LITERAL.finditer(line):
            if looks_random(match.group(2)):
                found.append(("secret-literal", mask(match.group(2))))
    for match in LONG_RUN.finditer(line):
        if looks_like_bare_secret(match.group(0)):
            found.append(("high-entropy-string", mask(match.group(0))))
    return found


def _is_public_ipv4(text: str) -> bool:
    try:
        address = ipaddress.IPv4Address(text)
    except ValueError:
        return False
    return address.is_global


def _personal_findings(line: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for match in EMAIL.finditer(line):
        domain = match.group(3).lower()
        address = f"{match.group(1)}@{domain}".lower()
        reserved = any(
            domain == allowed or domain.endswith(f".{allowed}") for allowed in ALLOWED_EMAIL_DOMAINS
        )
        if address in ALLOWED_EMAILS or reserved:
            continue
        found.append(("email-address", "an email address"))
    for pattern in USER_PATHS:
        for match in pattern.finditer(line):
            if match.group(1).lower() not in GENERIC_USER_NAMES:
                found.append(("user-path", "a path inside a named user's home folder"))
    for pattern in MACHINE_NAMES:
        if pattern.search(line):
            found.append(("machine-name", "a computer or network share name"))
    for match in WORKSPACE_ADDRESS.finditer(line):
        if match.group(1).lower() not in GENERIC_SUBDOMAINS:
            found.append(("workspace-address", f"a named {match.group(2).lower()} address"))
    if ACCOUNT_ID.search(line):
        found.append(("account-id", "an account id"))
    for match in SLACK_ID.finditer(line):
        if len(set(match.group(0)[1:])) > 2:
            found.append(("slack-id", "a Slack team, channel or user id"))
    for match in DISCORD_ID.finditer(line):
        # A made-up id repeats a few digits. A real one does not.
        if len(set(match.group(0))) >= FEWEST_DIGITS_IN_A_REAL_ID:
            found.append(("discord-id", "a Discord server, channel or user id"))
    for match in IPV4.finditer(line):
        if _is_public_ipv4(match.group(0)):
            found.append(("ip-address", "a public IP address"))
    return found


def scan_line(line: str, *, python: bool = False) -> list[tuple[str, str]]:
    """Return (rule, detail) pairs for one line of text. Details never repeat a secret.

    `python` marks a line of Python source, where rules for unquoted values do not apply.
    """
    if ALLOW_PRAGMA in line:
        return []
    found = _secret_findings(line, python=python) + _personal_findings(line)
    return list(dict.fromkeys(found))


def scan_private_terms(line: str, terms: Sequence[str]) -> list[tuple[str, str]]:
    lowered = line.lower()
    return [
        ("private-term", f"private term #{index + 1} from the local denylist")
        for index, term in enumerate(terms)
        if term and term in lowered
    ]


def check_line(line: str, terms: Sequence[str], *, python: bool = False) -> list[tuple[str, str]]:
    """Every rule for one line: content, length and private terms."""
    if len(line) > MAX_LINE_CHARS:
        # A line this long cannot be reviewed by a person, and scanning it costs
        # too much. Refuse it instead of pretending to have checked it.
        found = [("long-line", f"{len(line):,} characters; the limit is {MAX_LINE_CHARS:,}")]
    else:
        found = scan_line(line, python=python)
    return found + scan_private_terms(line, terms)


def scan_text(
    text: str, where: str, terms: Sequence[str] = (), *, python: bool = False
) -> list[Finding]:
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), 1):
        for rule, detail in check_line(line, terms, python=python):
            findings.append(Finding(f"{where}:{number}", rule, detail))
    return findings


# --------------------------------------------------------------------------- #
# File rules
# --------------------------------------------------------------------------- #

FORBIDDEN_FILE_PATTERNS = (
    ".env",
    ".env.*",
    "*.sqlite",
    "*.sqlite3",
    "*.sqlite3-wal",
    "*.sqlite3-shm",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.kdbx",
    "*.har",
    "*.pcap",
    "*.pcapng",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "secrets.toml",
    "credentials*.json",
    "token*.json",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "settings.local.json",
    "*.log",
    "*.dump",
    "*.bak",
)
ALLOWED_FILE_NAMES = {".env.example"}
BINARY_OK_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff2"}


def check_file_name(path: str) -> list[tuple[str, str]]:
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    if name in ALLOWED_FILE_NAMES:
        return []
    for pattern in FORBIDDEN_FILE_PATTERNS:
        if fnmatch.fnmatchcase(name.lower(), pattern):
            return [("forbidden-file", f"files matching {pattern} are never committed")]
    return []


def check_path(path: str, where: str, terms: Sequence[str]) -> list[Finding]:
    """Rules that need only the file's name."""
    found = check_file_name(path) + scan_private_terms(path, terms)
    return [Finding(where, rule, detail) for rule, detail in found]


def scan_blob(path: str, data: bytes, where: str, terms: Sequence[str]) -> list[Finding]:
    findings = check_path(path, where, terms)
    if len(data) > MAX_FILE_BYTES:
        findings.append(
            Finding(where, "large-file", f"{len(data):,} bytes; the limit is {MAX_FILE_BYTES:,}")
        )
        return findings
    if b"\x00" in data[:8192]:
        # Images are allowed but cannot be scanned: look at each one before committing it.
        if Path(path).suffix.lower() not in BINARY_OK_SUFFIXES:
            findings.append(Finding(where, "binary-file", "binary content cannot be reviewed"))
        return findings
    text = data.decode("utf-8", errors="replace")
    findings.extend(scan_text(text, where, terms, python=is_python(path)))
    return findings


# --------------------------------------------------------------------------- #
# Git plumbing
# --------------------------------------------------------------------------- #


def git(*args: str, cwd: Path | None = None, stdin: bytes | None = None) -> bytes:
    result = subprocess.run(  # noqa: S603
        ["git", "-c", "core.quotePath=false", *args],  # noqa: S607
        cwd=cwd,
        input=stdin,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise GuardError(f"git {' '.join(args[:2])} failed: {message}")
    return result.stdout


def repo_root(start: Path | None = None) -> Path:
    return Path(git("rev-parse", "--show-toplevel", cwd=start).decode().strip())


def _read_terms(path: Path) -> list[str]:
    raw = path.read_bytes()
    if b"\x00" in raw:
        raise GuardError(
            f"{path.name} is not UTF-8 text (it looks like UTF-16). "
            "Save it as UTF-8, or its terms will never match."
        )
    terms = []
    for line in raw.decode("utf-8-sig", errors="replace").splitlines():
        term = line.strip().lower()
        if term and not term.startswith("#"):
            terms.append(term)
    return terms


def load_private_terms(root: Path) -> list[str]:
    """Read the local denylist. It lives inside .git, including for a linked worktree."""
    located = git("rev-parse", "--git-path", f"info/{DENYLIST_NAME}", cwd=root).decode().strip()
    local = Path(located) if Path(located).is_absolute() else root / located
    terms = _read_terms(local) if local.is_file() else []
    override = os.environ.get("PUBLIC_GUARD_DENYLIST")
    if override:
        extra = Path(override)
        if not extra.is_file():
            raise GuardError("PUBLIC_GUARD_DENYLIST names a file that does not exist.")
        terms.extend(_read_terms(extra))
    return terms


def read_blobs(root: Path, shas: Sequence[str]) -> dict[str, bytes]:
    """Read many blobs in one git call."""
    if not shas:
        return {}
    unique = list(dict.fromkeys(shas))
    data = git("cat-file", "--batch", cwd=root, stdin=("\n".join(unique) + "\n").encode())
    blobs: dict[str, bytes] = {}
    position = 0
    for sha in unique:
        end = data.index(b"\n", position)
        header = data[position:end].split()
        position = end + 1
        if len(header) != 3:
            raise GuardError(f"git could not read object {sha[:10]}.")
        size = int(header[2])
        blobs[sha] = data[position : position + size]
        position += size + 1
    return blobs


def _scan_entries(
    root: Path, entries: Sequence[tuple[str, str, str]], terms: Sequence[str], label: str
) -> list[Finding]:
    """Scan (mode, sha, path) entries, such as an index or a tree listing."""
    findings: list[Finding] = []
    blobs = read_blobs(root, [sha for mode, sha, _path in entries if mode != "160000"])
    for mode, sha, path in entries:
        where = f"{label}{path}"
        if mode == "160000":
            findings.extend(check_path(path, where, terms))
            findings.append(Finding(where, "submodule", "a submodule cannot be scanned"))
            continue
        findings.extend(scan_blob(path, blobs[sha], where, terms))
    return findings


def scan_staged(root: Path, terms: Sequence[str]) -> list[Finding]:
    changed = {
        raw.decode("utf-8", errors="replace")
        for raw in git(
            "diff", "--cached", "--name-only", "--diff-filter=ACMRT", "-z", cwd=root
        ).split(b"\x00")
        if raw
    }
    entries: list[tuple[str, str, str]] = []
    for raw in git("ls-files", "--stage", "-z", cwd=root).split(b"\x00"):
        if not raw:
            continue
        meta, _, name = raw.partition(b"\t")
        path = name.decode("utf-8", errors="replace")
        if path in changed:
            mode, sha, _stage = meta.decode().split()
            entries.append((mode, sha, path))
    return _scan_entries(root, entries, terms, "")


def scan_tree_at(root: Path, rev: str, terms: Sequence[str]) -> tuple[list[Finding], int]:
    """Scan every file exactly as it is in one commit."""
    entries: list[tuple[str, str, str]] = []
    for raw in git("ls-tree", "-r", "-z", rev, cwd=root).split(b"\x00"):
        if not raw:
            continue
        meta, _, name = raw.partition(b"\t")
        mode, _kind, sha = meta.decode().split()
        entries.append((mode, sha, name.decode("utf-8", errors="replace")))
    return _scan_entries(root, entries, terms, ""), len(entries)


def scan_tree(root: Path, terms: Sequence[str]) -> tuple[list[Finding], int]:
    """Scan every tracked file as it is in the working tree."""
    findings: list[Finding] = []
    count = 0
    for raw in git("ls-files", "-z", cwd=root).split(b"\x00"):
        if not raw:
            continue
        path = raw.decode("utf-8", errors="replace")
        full = root / path
        if not full.is_file():
            continue
        count += 1
        findings.extend(scan_blob(path, full.read_bytes(), path, terms))
    return findings, count


def identity_findings(where: str, role: str, email: str) -> list[Finding]:
    address = email.strip().strip("<>").lower()
    domain = address.rsplit("@", 1)[-1]
    if address in ALLOWED_IDENTITY_EMAILS or domain in ALLOWED_IDENTITY_DOMAINS:
        return []
    return [
        Finding(
            where,
            "commit-identity",
            f"the {role} email is not a GitHub noreply address",
        )
    ]


def scan_next_identity(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for role, variable in (("author", "GIT_AUTHOR_IDENT"), ("committer", "GIT_COMMITTER_IDENT")):
        ident = git("var", variable, cwd=root).decode("utf-8", errors="replace")
        match = re.search(r"<([^>]*)>", ident)
        findings.extend(identity_findings("next commit", role, match.group(1) if match else ""))
    return findings


def _unquote(path: str) -> str:
    """Undo git's quoting of a path in a diff header."""
    if len(path) >= 2 and path.startswith('"') and path.endswith('"'):
        return path[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return path


def scan_commit(root: Path, sha: str, terms: Sequence[str]) -> list[Finding]:
    short = sha[:10]
    findings: list[Finding] = []
    meta = git("show", "-s", "--format=%ae%x00%ce%x00%B", sha, cwd=root).decode(
        "utf-8", errors="replace"
    )
    author_email, committer_email, message = [*meta.split("\x00", 2), "", "", ""][:3]
    findings.extend(identity_findings(f"commit {short}", "author", author_email))
    findings.extend(identity_findings(f"commit {short}", "committer", committer_email))
    findings.extend(scan_text(message, f"commit {short} message", terms))

    # File names come from a NUL-separated listing, which git never quotes.
    names = git(
        "diff-tree",
        "--no-commit-id",
        "--name-only",
        "-r",
        "-z",
        "--root",
        "-m",
        "--first-parent",
        "--no-renames",
        "--diff-filter=ACMRT",
        sha,
        cwd=root,
    )
    for raw in names.split(b"\x00"):
        if raw:
            path = raw.decode("utf-8", errors="replace")
            findings.extend(check_path(path, f"commit {short} {path}", terms))

    diff = git(
        "show",
        "--format=",
        "--unified=0",
        "--no-color",
        "--no-ext-diff",
        "--no-renames",
        "-m",
        "--first-parent",
        sha,
        cwd=root,
    ).decode("utf-8", errors="replace")
    path = ""
    line_number = 0
    in_header = False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            # Only header lines can start this way: inside a hunk every line
            # begins with +, -, \ or @.
            in_header = True
            path = ""
            continue
        if in_header:
            if line.startswith("+++ "):
                target = line[4:].rstrip("\t")
                path = "" if target == "/dev/null" else _unquote(target).removeprefix("b/")
            elif line.startswith("Binary files "):
                name = _unquote(line.split(" and ")[-1].removesuffix(" differ"))
                name = name.removeprefix("b/")
                if Path(name).suffix.lower() not in BINARY_OK_SUFFIXES:
                    findings.append(
                        Finding(f"commit {short} {name}", "binary-file", "binary content added")
                    )
            elif line.startswith("@@"):
                in_header = False
                match = re.search(r"\+(\d+)", line)
                line_number = int(match.group(1)) if match else 0
            continue
        if line.startswith("@@"):
            match = re.search(r"\+(\d+)", line)
            line_number = int(match.group(1)) if match else 0
        elif line.startswith("+"):
            where = f"commit {short} {path}:{line_number}"
            for rule, detail in check_line(line[1:], terms, python=is_python(path)):
                findings.append(Finding(where, rule, detail))
            line_number += 1
    return findings


def all_commits(root: Path) -> list[str]:
    return git("rev-list", "--all", cwd=root).decode().split()


def scan_tags(root: Path, terms: Sequence[str]) -> tuple[list[Finding], int]:
    """Scan the messages and tagger emails of annotated tags."""
    listing = git(
        "for-each-ref",
        "--format=%(objecttype)%00%(refname:short)%00%(taggeremail)%00%(contents)%00%00",
        "refs/tags",
        cwd=root,
    ).decode("utf-8", errors="replace")
    findings: list[Finding] = []
    count = 0
    for record in listing.split("\x00\x00"):
        fields = record.strip("\n").split("\x00")
        if len(fields) < 4 or fields[0] != "tag":
            continue
        count += 1
        name = fields[1]
        findings.extend(identity_findings(f"tag {name}", "tagger", fields[2]))
        findings.extend(scan_text(fields[3], f"tag {name} message", terms))
    return findings, count


def scan_message_file(path: Path, terms: Sequence[str]) -> list[Finding]:
    """Scan a commit message, comment lines included: `git commit -m` keeps them."""
    text = path.read_text(encoding="utf-8", errors="replace")
    return scan_text(text, "commit message", terms)


def scan_paths(paths: Iterable[Path], terms: Sequence[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in paths:
        findings.extend(scan_blob(str(path), path.read_bytes(), str(path), terms))
    return findings


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="public_guard",
        description="Block secrets, personal details and risky files from a public repository.",
    )
    parser.add_argument("--staged", action="store_true", help="scan what is staged")
    parser.add_argument("--identity", action="store_true", help="check the next commit's emails")
    parser.add_argument("--message", type=Path, help="scan a commit message file")
    parser.add_argument("--commits", nargs="*", default=None, help="scan these commits")
    parser.add_argument("--tree", nargs="*", default=None, help="scan every file in these commits")
    parser.add_argument("--tags", action="store_true", help="scan annotated tag messages")
    parser.add_argument("--history", action="store_true", help="scan every commit and tag")
    parser.add_argument("--all", action="store_true", help="scan every tracked file")
    parser.add_argument("paths", nargs="*", type=Path, help="files to scan")
    return parser


def run(args: argparse.Namespace) -> int:
    root = repo_root()
    terms = load_private_terms(root)
    findings: list[Finding] = []
    scanned: list[str] = []

    if args.staged:
        findings.extend(scan_staged(root, terms))
        scanned.append("staged changes")
    if args.identity:
        findings.extend(scan_next_identity(root))
        scanned.append("commit identity")
    if args.message:
        findings.extend(scan_message_file(args.message, terms))
        scanned.append("commit message")

    commits = [sha for sha in (args.commits or []) if sha and sha != ZERO_SHA]
    if args.history:
        commits.extend(all_commits(root))
    commits = list(dict.fromkeys(commits))
    for sha in commits:
        findings.extend(scan_commit(root, sha, terms))
    if commits or args.commits is not None or args.history:
        scanned.append(f"{len(commits)} commit(s)")

    for rev in dict.fromkeys(args.tree or []):
        tree_findings, count = scan_tree_at(root, rev, terms)
        findings.extend(tree_findings)
        scanned.append(f"{count} file(s) at {rev[:10]}")
    if args.tags or args.history:
        tag_findings, count = scan_tags(root, terms)
        findings.extend(tag_findings)
        scanned.append(f"{count} annotated tag(s)")
    if args.all:
        tree_findings, count = scan_tree(root, terms)
        findings.extend(tree_findings)
        scanned.append(f"{count} tracked file(s)")
    if args.paths:
        findings.extend(scan_paths(args.paths, terms))
        scanned.append(f"{len(args.paths)} path(s)")

    summary = f"{', '.join(scanned)}; {len(terms)} private term(s) loaded"
    unique = list(dict.fromkeys(findings))
    if unique:
        for finding in unique:
            print(finding.render(), file=sys.stderr)
        print(
            f"public guard: {len(unique)} finding(s) in {summary}. This repository is public: "
            "fix or remove them before committing. See docs/security.md.",
            file=sys.stderr,
        )
        return 1
    print(f"public guard: clean ({summary})")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    chosen = (
        args.staged,
        args.identity,
        args.message,
        args.commits is not None,
        args.tree is not None,
        args.tags,
        args.history,
        args.all,
        args.paths,
    )
    if not any(chosen):
        parser.print_usage(sys.stderr)
        return 2
    try:
        return run(args)
    except GuardError as error:
        print(f"public guard: could not run, so nothing was checked. {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
