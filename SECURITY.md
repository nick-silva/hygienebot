# Security policy

## Reporting a vulnerability

Please report security problems privately. On this repository's GitHub page, open the **Security** tab and choose **Report a vulnerability**. That opens a private advisory only the maintainer can see.

Do not open a public issue for a security problem, and do not include keys, tokens or team data in any report. The report from `hygienebot doctor` shows no secret values and is meant for sharing.

The project is pre-release and maintained by one person, so there is no guaranteed response time. Reports are read and answered as soon as possible.

## If you find a key in this repository

Tell the maintainer through the same private channel. A key that reached a public repository is compromised whatever happens to the commit, so the first step is always to revoke it at the service that issued it.

## Scope

In scope: the bot's own code, its handling of tokens and team data, its web interface, and the checks that keep secrets out of this repository.

Out of scope: vulnerabilities in Slack, Jira or a model provider themselves. Report those to their owners.

## How secrets are handled

See [Security and keys](docs/security.md).
