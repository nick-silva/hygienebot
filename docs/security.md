# Security and keys

This repository is public from its first commit. The bot itself handles Slack tokens, Jira API tokens and model keys, and its test bed will use real ones. This page describes how those keys are kept out of the repository, out of the logs and out of anything else that gets published.

To report a vulnerability, see [SECURITY.md](../SECURITY.md).

## The rule

Every commit is written to be read by a stranger. That covers file contents, file names, commit messages, tag messages, test recordings, screenshots, issues and pull requests.

Never commit:

- a key, token, password or session cookie, even an expired one;
- a real email address, including the addresses of test accounts;
- the name or address of a private workspace, Jira site or channel;
- a path inside someone's home folder, or a machine name;
- the bot's data directory, or anything copied out of it.

## Where secrets live

| Secret | Lives in | Never in |
| --- | --- | --- |
| Slack, Jira and model keys for a real install | The bot's data directory, encrypted, or environment variables | The repository, a `.env` file inside it, a command line |
| The key that encrypts them | The `HYGIENEBOT_SECRET_KEY` environment variable, or a key file in the data directory | The database, the logs |
| Keys for automated sandbox tests (planned, with milestone M1) | GitHub Actions secrets, in a protected environment | Workflow files, logs, artifacts |

The data directory is outside the repository by default, in the per-user application data folder. The bot checks at start-up and refuses to run with a data directory inside a git work tree, so the database and its key cannot be one `git add` away from publication. There is no setting that turns this check off. Demo mode uses a temporary folder and stores no secrets at all.

Secrets are never accepted as command-line arguments, because those end up in shell history and process lists.

On Windows the data directory relies on its folder's own permissions. The default location is private to the user. If you move it, choose a folder only you can read.

## What the bot does with a secret

- **Encrypts it before storage.** The database file holds only ciphertext. A test reads the raw file to prove it.
- **Keeps it out of logs.** Log lines, warnings and uncaught errors all pass through a redactor. It removes every secret the bot has handled, anything shaped like a known credential, random-looking values assigned to names such as `token` or `key`, email addresses, and the path of the home folder. The HTTP client's own request log is switched off, because it would name the address of every service the bot calls.
- **Asks for it without showing it.** `hygienebot connect` reads a secret from the terminal with echo off, and refuses to run where it cannot do that. It tries the answers before storing anything, so a mistake leaves no trace.
- **Hides it the moment it arrives.** A secret read from the terminal, the environment or the store is handed to the redactor before anything else happens, so it cannot appear in a later log line, report or error message.
- **Shows it only by source.** `hygienebot doctor` says where the key came from, never what it is. The `demo` and `doctor` reports are written to be pasted into a bug report.
- **Never sends it to the model.**

One command prints a secret on purpose: `hygienebot new-key` prints a new encryption key, because the person running it needs the value. Treat its output as a secret.

## The guard

`scripts/public_guard.py` blocks secrets and personal details before they are published. It uses only the Python standard library, so it runs before anything is installed.

| When | What runs | What it scans |
| --- | --- | --- |
| Before each commit | `.githooks/pre-commit` | Staged files as staged, and the author and committer email |
| On each commit message | `.githooks/commit-msg` | The whole message |
| Before each push | `.githooks/pre-push` | Every commit about to be pushed, every file as it stands in the pushed commit, and annotated tag messages |
| In CI, on every push and pull request | The `Public guard` job | Every tracked file, every commit in the history, and annotated tag messages |

Turn the hooks on once per clone:

```sh
git config core.hooksPath .githooks
```

A clone without the hooks commits and pushes unchecked, so the test suite fails locally until they are on.

What it looks for:

- **Credentials** in the formats this project handles or sits near: Slack tokens of every kind and webhook addresses, Discord bot tokens, Atlassian and Bitbucket tokens, Anthropic, OpenAI, xAI, Groq and Google keys, GitHub, Docker Hub, PyPI, Hugging Face, Notion and Tailscale tokens, AWS access keys, private key blocks, signed web tokens, and the bot's own encryption key format.
- **Secrets in common shapes**: authorization headers in plain, JSON and recorded-call form, API-key headers, cookies, tokens in query strings, and passwords in addresses and `curl -u` commands.
- **Random-looking values** assigned to names such as `token`, `secret`, `password` or `key`, in env files, shell lines, Compose files, Dockerfiles, JSON, YAML and code.
- **Any quoted value** assigned to a password-like name.
- **Long random-looking strings** with no name at all.
- **Email addresses**, including URL-encoded ones, except reserved example domains and GitHub noreply addresses.
- **Paths inside a named home folder**, in Windows, macOS, Linux, Git Bash and WSL form.
- **Machine names, Slack workspace and Jira site addresses, account ids, Slack ids, Discord ids and public IP addresses.**
- **Risky files** by name: `.env` files, databases, key and certificate files, network captures, logs and local settings.
- **Binary and oversized files, and lines too long to review.**
- **Commit identity**: only GitHub noreply addresses may author, commit or tag.
- **Private terms**: your own list of strings that must never be published, kept in `.git/info/public-guard-denylist`, which git never commits. Use it for the names of private workspaces and the addresses of test accounts. Save it as UTF-8.

A finding never repeats the suspected secret. At most it shows the first four characters of a long value, and its length. A short value is not shown at all.

A line containing the words `public-guard: allow` is skipped by the content rules. Use it for a false positive, with a reason, and expect it to be questioned in review. Private terms cannot be skipped.

If the guard cannot run, it exits with an error and nothing is committed or pushed. A guard that cannot run is treated as a failure, never as a pass.

Two more layers sit behind the guard. CI also runs [gitleaks](https://github.com/gitleaks/gitleaks) over the full history, and GitHub's secret scanning with push protection is switched on for the repository. A gitleaks finding that turns out not to be a secret is recorded in `.gitleaksignore` with the reason.

### What the guard cannot do

No scanner catches everything, and this one has known limits:

- **It cannot read images.** Look at every screenshot before committing it, and use invented team names in anything you record.
- **It cannot recognize a password made of ordinary words** unless the password is assigned to a password-like name.
- **It knows the formats listed above.** A new kind of credential needs a new rule.
- **CI runs after a push**, so it detects a leak instead of preventing one. Prevention is the local hooks, and GitHub's push protection for the formats GitHub knows.

Review what you commit. The guard is a net, not a substitute.

## Tests and recordings

- **No token-shaped literals, even fake ones.** Tests that need a credential-shaped string build it at run time from fragments (`tests/samples.py`). A habit of pasting fake tokens is how a real one slips through, and scanners cannot tell the difference.
- **Stand-ins first.** The tests run against in-memory stand-ins and need no key at all.
- **Recordings will be sanitized.** When connectors are tested against recorded responses, planned with the first real connector, authorization headers, cookies, email addresses, account ids and site names will be replaced before a recording is saved.
- **Sandbox keys will stay in CI secrets.** The planned nightly sandbox run reads its keys from a protected GitHub Actions environment. Workflows that use secrets never run for pull requests from forks.

## If a key leaks

1. **Revoke it first**, at the service that issued it. A leaked key is compromised the moment it is pushed, whatever happens to the commit afterwards.
2. Issue a new key and store it the right way.
3. Then clean up: remove the value from the repository and its history, and check the service's audit log for use.

## Dependencies

- Dependencies are few, and each is listed with its reason in the [development guide](development.md).
- Versions are locked in `uv.lock`, and the resolver ignores releases younger than a week, because a compromised release is usually caught and pulled within days.
- CI actions are pinned to a commit, not a tag, and the workflow token is read-only.

## The web interface

- It binds to this machine only (`127.0.0.1`) by default. The demo can be told to listen elsewhere, as in a container. `hygienebot web`, which shows a real install, refuses any address but this machine's.
- Pages load nothing from other sites and run no inline code.
- The Host header is checked, and a form post from another site is refused.
- Text from chat and the tracker is always escaped before it is shown.
- Sign-in and roles arrive with the setup wizard. Until then the pages of a real install have no sign-in, and anyone who can use the machine can read them. That is why `hygienebot web` serves this machine only. The Activity page shows what people wrote in standup, and their notes.
