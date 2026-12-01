# Changelog

What changed, newest first. Dates are in UTC.

## Unreleased

Milestone M0 (skeleton), first part.

### Added

- Demo mode: `hygienebot demo` runs the bot on a built-in sample team with no credentials and no network.
- `hygienebot doctor` checks an install and every connection. Its report shows no secret values and is written to be pasted into a bug report.
- `hygienebot new-key` prints a key for encrypting stored secrets.
- Data home: one directory with a SQLite file in write-ahead-logging mode, automatic migrations, and a snapshot before any migration of an existing database.
- Encrypted secret storage, with the key from an environment variable or a key file.
- Connector framework: each connector declares what it needs, provides and unlocks, and checks its own health with a plain-language fix.
- In-memory stand-ins for Slack, Jira and the model, behind the same interfaces real connectors will use.
- Scenario file format v0, with strict validation, and the first scenario.
- Web shell: a Connections page and a Demo team page, server-rendered, with strict security headers.
- A guard that scans every commit, commit message, push and CI run for keys, email addresses, personal paths, workspace addresses and risky files, and refuses to pass when it cannot run.
- A log redactor that removes secrets, credential-shaped text, email addresses and the home folder from logs, warnings and uncaught errors.
- Documentation: quick start, architecture, security, scenarios, development guide, roadmap, decision log and the product requirements.
- GPU guard: `hygienebot gpu run -- COMMAND` gives a local-model run the graphics card to itself. It stops the containers listed in a per-machine guard file, refuses while one is in the middle of a job, and afterwards unloads the model and starts them again. `hygienebot gpu status` shows what shares the card, and `hygienebot gpu release` finishes a run that was interrupted.

### Fixed

- The commit guard no longer mistakes a dotted name with a private member, such as a patch target in a test, for a secret.
