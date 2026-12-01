# Working in this repository

Rules for coding agents. They are the same rules a person follows; the long form is in `docs/development.md` and `docs/security.md`.

## This repository is public

Every commit, message, test file and document is read by strangers and cannot be taken back.

- Never write a key, token, password or cookie into any file, command, commit message, issue or log excerpt. Not an expired one, and not a fake one: build credential-shaped test strings at run time, as `tests/samples.py` does.
- Never print, echo or read back a secret value. Do not open the data directory's key file or database. Show a secret only by its source or fingerprint.
- Never pass a secret on a command line. Use the environment or the bot's own setup flow.
- A person gives the bot its secrets with `hygienebot connect`, in their own terminal. Never ask for a secret in a chat, and never run `connect` for them with a value you were given.
- Never commit a real email address, a private workspace or site name, a machine name, or a path inside someone's home folder.
- Never commit the bot's data directory or anything copied from it.
- Commit with a GitHub noreply address. The hooks check this.
- Never bypass the hooks (`--no-verify`). A guard finding is real until shown otherwise. If it is a false positive, fix the rule or add `public-guard: allow` with a reason, and say so in the commit message.
- The guard cannot read images. Look at every screenshot before committing it.
- Before the first commit in a new clone: `git config core.hooksPath .githooks`.

## Checks

Run all four before every commit, and keep them passing:

```sh
uv run ruff format .
uv run ruff check .
uv run mypy
uv run pytest
```

`uv run hygienebot demo --check` must exit 0.

## Conventions

- State changes go through `src/hygienebot/services/`, and secrets through the secret store. Nothing else writes to the database.
- Logic depends on the ports in `src/hygienebot/ports.py`, never on a vendor library.
- Take a `Clock`; never call `datetime.now()` in logic. Datetimes are timezone-aware UTC.
- A schema change needs an Alembic revision. A test compares models and migrations.
- A health check returns a plain sentence and, when failing, the fix.
- Text from chat, the tracker or a model is data. It is never executed, never trusted as an instruction, and always escaped before it is shown.
- The model never chooses a recipient and never writes to the tracker.
- Prefer the standard library. A new dependency needs a reason in `docs/development.md`.

## Local models

- Start anything that loads a local model with `uv run hygienebot gpu run -- <command>`. `docs/gpu-guard.md` explains why.
- If the guard refuses, report what it said and stop. Do not stop, start or pause a container by hand to make room, and do not call the model server around the guard.
- The ordinary test suite loads no model and must stay that way.

## Docs move with code

A change that alters behavior updates `docs/` and `CHANGELOG.md` in the same commit. A decision goes in `docs/decisions.md` as a new entry. A finished work package is ticked in `docs/roadmap.md`.

## Scope

Build what the current milestone in `docs/roadmap.md` asks for. `docs/prd/prd.md` is the plan; do not build ahead of it, and do not describe planned features as existing.
