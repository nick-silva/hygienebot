"""Credential-shaped and personal-looking strings, assembled at run time.

No complete token-shaped literal may appear in this repository, not even a fake
one: our own guard and GitHub's push protection would rightly block it, and a
habit of pasting "fake" tokens is how a real one slips through. Every sample
here is built from fragments that mean nothing on their own.
"""

from __future__ import annotations


def _join(*parts: str) -> str:
    return "".join(parts)


_HEAD = "a1B2c3D4e5F6g7H8"
_TAIL = "i9J0kLmNoPqRsTuVwXyZ"
_BODY = _join(_HEAD, _TAIL)
_HEX = "0123456789abcdef"
_LOWER = "qzjxkvbnmwrtyplk"

# (rule, what it is, value). Several formats can share one rule.
TOKENS: list[tuple[str, str, str]] = [
    ("slack-token", "bot token", _join("xox", "b-", "1234567890", "-", _BODY[:24])),
    (
        "slack-token",
        "client session token",
        _join("xox", "c-", "12345678901", "-", "12345678901", "-", _HEX, _HEX, _HEX[:8]),
    ),
    ("slack-token", "session cookie value", _join("xox", "d-", _BODY, _BODY[:24])),
    ("slack-token", "rotating token", _join("xox", "e.", "xox", "p-1-", _BODY, _BODY[:24])),
    (
        "slack-app-token",
        "app-level token",
        _join("xap", "p-1-", "A0123456789", "-", "1234567890", "-", "abcdef0123"),
    ),
    (
        "slack-webhook",
        "incoming webhook",
        _join("https://hooks", ".slack.com", "/services/", "T00000000/B00000000/", _BODY[:24]),
    ),
    ("atlassian-api-token", "API token", _join("ATA", "TT3", "xFfGF0", _BODY[:30])),
    ("atlassian-oauth-secret", "OAuth secret", _join("AT", "OA", _BODY, _BODY[:24])),
    ("bitbucket-app-password", "app password", _join("AT", "BB", _BODY[:32])),
    ("anthropic-key", "API key", _join("sk", "-ant-", "api03-", _BODY[:24])),
    ("openai-key", "project key", _join("sk", "-proj-", _BODY, "012345")),
    ("xai-key", "API key", _join("xa", "i-", _BODY, _BODY, _BODY[:8])),
    ("groq-key", "API key", _join("gs", "k_", _BODY[:34])),
    ("google-api-key", "API key", _join("AI", "za", "A1b2C" * 7)),
    ("google-oauth", "access token", _join("ya", "29.", _BODY, _BODY[:24])),
    ("google-oauth", "client secret", _join("GOC", "SPX-", _BODY[:28])),
    ("github-token", "personal access token", _join("gh", "p_", _BODY)),
    ("docker-hub-token", "access token", _join("dckr", "_pat_", _BODY[:27])),
    ("pypi-token", "upload token", _join("py", "pi-", "AgEIcHlwaS5vcmc", _BODY, _BODY[:34])),
    ("huggingface-token", "access token", _join("h", "f_", _BODY[:34])),
    ("notion-token", "integration token", _join("nt", "n_", _BODY, _BODY[:10])),
    ("tailscale-key", "auth key", _join("ts", "key-auth-", _BODY[:12], "-", _BODY[:32])),
    ("aws-access-key", "access key id", _join("AK", "IA", "ABCDEFGHIJKLMNOP")),
    (
        "jwt",
        "signed web token",
        _join("ey", "JhbGciOiJIUzI1NiJ9", ".", "ey", "JzdWIiOiIxMjM0NTY3In0", ".", _BODY[:22]),
    ),
    ("private-key", "private key header", _join("-----BEGIN ", "RSA ", "PRIVATE ", "KEY-----")),
    ("fernet-key", "the bot's own key format", _join(_BODY, "0123456", "=")),
    (
        "discord-bot-token",
        "bot token",
        _join("MTIzNDU2Nzg5", "MDEyMzQ1Njc4", ".", "GaBc", "De", ".", _BODY[:30]),
    ),
]

# A header line is not itself a secret, so the log redactor has no rule for it.
REDACTABLE = [sample for sample in TOKENS if sample[0] != "private-key"]

RANDOM_SECRET = _join("q7Zr2", "LmX9v", "Tb4Kc", "8Wn1P", "sD6fH")
LONG_SECRET = _join(RANDOM_SECRET, "j3Qy8", "Vu5Ga", "0Ex7N")
LOWERCASE_SECRET = _join(_LOWER, "hgfdsaoiuec", "xqzvj")
SHORT_PASSWORD = _join("k9Tz4", "pQ7w2", "x!")
SPOKEN_WORDS = "correct horse battery staple"
_V = LONG_SECRET

# (what it is, the line, whether it is Python source). Every one must be caught.
ASSIGNMENTS: list[tuple[str, str, bool]] = [
    ("env file", f"API_TOKEN={_V}", False),
    ("env file with a trailing comment", f"API_TOKEN={_V}  # prod", False),
    ("shell prefix before a command", f"API_TOKEN={_V} uv run hygienebot doctor", False),
    ("shell chain", f"export API_TOKEN={_V} && ./run.sh", False),
    ("Compose list item", f"      - API_TOKEN={_V}", False),
    ("Dockerfile ENV", f"ENV API_TOKEN={_V}", False),
    ("docker run -e", f"docker run -e API_TOKEN={_V} image", False),
    ("Windows setx", f"setx API_TOKEN {_V}", False),
    ("Python environ", _join('os.environ["API_TOKEN"] = "', _V, '"'), True),
    ("Python setenv", _join('monkeypatch.setenv("API_TOKEN", "', _V, '")'), True),
    ("Python secret store", _join('store.put("jira.api_token", "', _V, '")'), True),
    ("Python SecretStr", _join('Settings(secret_key=SecretStr("', _V, '"))'), True),
    ("JSON list", _join('"tokens": ["', _V, '"]'), False),
    ("a value alone on its line", f"  {_V}", False),
    ("recorded header value on the next line", f"      - Basic {_V}", False),
    ("JSON header", _join('"Authorization": "Bearer ', _V, '"'), False),
    ("Python dict header", _join("{'Authorization': 'Bearer ", _V, "'}"), True),
    ("HAR entry", _join('{"name": "Authorization", "value": "Basic ', _V, '"}'), False),
    (
        "curl with a user and token",
        _join("curl -", "u bot@example.com:", _V, " https://api.example.com"),
        False,
    ),
    ("query string", f"https://api.example.com/v1?token={_V}&x=1", False),
    ("cookie header", f"Cookie: session={_V}", False),
    ("API key header", f"X-API-Key: {_V}", False),
    ("authorization header without a scheme", f"Authorization: {_V}", False),
    ("plain authorization header", f"Authorization: Bearer {_V}", False),
    ("a key by another name", f"FERNET_KEY={_V}", False),
    ("an encryption key", f"ENCRYPTION_KEY={_V}", False),
    ("a short password name", f"DB_PWD={_V}", False),
    ("a name with no sensitive word", f"JIRA_PAT={_V}", False),
    ("a quoted value", _join('api_key = "', RANDOM_SECRET, '"'), True),
    ("a short quoted password", _join("pass", 'word = "', SHORT_PASSWORD, '"'), False),
    ("a quoted key of lowercase letters", _join('api_key = "', LOWERCASE_SECRET, '"'), False),
    ("a passphrase with spaces", _join("pass", 'word = "', SPOKEN_WORDS, '"'), False),
]

PERSONAL_EMAIL = _join("jane.doe", "@", "corp-mail", ".test")
URL_WITH_PASSWORD = _join("https://deploy", ":", RANDOM_SECRET, "@", "git.example.com/repo.git")
WINDOWS_HOME = _join("C:", "\\Users\\", "jane", "\\project\\notes.txt")
LINUX_HOME = _join("/home/", "jane", "/project/notes.txt")
MAC_HOME = _join("/Users/", "jane", "/project/notes.txt")
_BACKSLASH = chr(92)

# (rule, what it is, the line). Every one must be caught.
PERSONAL: list[tuple[str, str, str]] = [
    ("email-address", "plain email address", f"ask {PERSONAL_EMAIL} for access"),
    ("email-address", "URL-encoded email", "ask " + PERSONAL_EMAIL.replace("@", "%40")),
    ("user-path", "Windows home folder", f"opened {WINDOWS_HOME}"),
    ("user-path", "Linux home folder", f"opened {LINUX_HOME}"),
    ("user-path", "macOS home folder", f"opened {MAC_HOME}"),
    ("user-path", "Git Bash path", _join("/c/Us", "ers/", "jane", "/notes.txt")),
    ("user-path", "Git Bash path in lower case", _join("/c/us", "ers/", "jane", "/notes.txt")),
    ("user-path", "WSL path", _join("/mnt/c/us", "ers/", "jane", "/notes.txt")),
    (
        "machine-name",
        "network share",
        _join(_BACKSLASH, _BACKSLASH, "fileserver01", _BACKSLASH, "share", _BACKSLASH, "a.txt"),
    ),
    ("machine-name", "shell prompt", _join("jane", "@", "DESK", "TOP-", "AB12CD3", " MINGW64 ~")),
    (
        "workspace-address",
        "Jira site",
        _join("https://", "acme-internal", ".atlassian", ".net/browse/ATL-12"),
    ),
    (
        "workspace-address",
        "Slack workspace",
        _join("https://", "acme-internal", ".slack", ".com/archives/general"),
    ),
    ("account-id", "Atlassian account id", _join("accountId: ", "5b10ac8d82e05b22cc7d4ef5")),
    ("slack-id", "Slack team and user ids", _join("team T", "024BE7LD", " user U", "024BE7LH")),
    ("discord-id", "Discord channel id", _join("channel 1", "0234567890", "12345678")),
    ("ip-address", "public address", _join("connected from 8.8.", "8.8 at noon")),
]

# Lines that look alarming and are fine. None may be flagged.
HARMLESS: list[str] = [
    'api_key = "your-api-key-goes-here-0000"',
    "GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}",
    "HYGIENEBOT_SECRET_KEY=<paste the key from hygienebot new-key>",
    'token_expired: bool = False  # "token" in a name is not a secret',
    "The API token expires within 365 days.",
    "Secret key: new key file",
    'store.put("jira.api_token", "first-value-000000")',
    'env_var == "HYGIENEBOT_SLACK_BOT_TOKEN"',
    'path = "config/credentials-prod.json"',
    'monkeypatch.setattr("package.module.helpers._private_function", stand_in)',
    "Use Basic authentication or a Bearer token.",
    "bot@example.com",
    "12345+someone@users.noreply.github.com",
    "Co-Authored-By: Someone <noreply@anthropic.com>",
    "git clone git@github.com:owner/repo.git",
    "uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
    "@pytest.mark.anyio",
    "/home/runner/work/repo",
    "/Users/you/project",
    "C:/Users/<you>/data",
    "https://your-team.atlassian.net",
    "https://api.slack.com/apps",
    "listening on 127.0.0.1 and 0.0.0.0, docs use 192.0.2.10",
    "hygienebot-20260105T090000Z-manual-check.sqlite3",
    "https://files.pythonhosted.org/packages/ab/cd/0123456789abcdef0123456789abcdef/x.whl",
    "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "webhook team T00000000 and bot B00000000",
]
