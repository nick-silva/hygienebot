# Contributing

Thanks for looking. The project is early and moving fast, so open an issue before starting anything large. The [roadmap](docs/roadmap.md) shows what is planned, and the [product requirements](docs/prd/prd.md) list what is deliberately out of scope.

## Before your first commit

This repository is public, and its history stays public. Read [Security and keys](docs/security.md), then turn on the hooks:

```sh
uv sync
git config core.hooksPath .githooks
```

The hooks scan each commit and push for keys, email addresses, personal paths and risky files. CI runs the same scan on every pull request. Commit with a GitHub noreply email address (GitHub's email settings show yours).

Never put a key in an issue, a pull request or a log excerpt either. `uv run hygienebot doctor` prints a report that shows no secret values and is written for pasting.

## Making a change

1. Keep it small and say what it does and why.
2. Follow the conventions in the [development guide](docs/development.md).
3. Add or update tests. If the change affects behavior a team would see, add or update a [scenario](docs/scenarios.md).
4. Update the documentation in the same change, and add a line to the [changelog](CHANGELOG.md).
5. Run the checks:

```sh
uv run ruff format .
uv run ruff check .
uv run mypy
uv run pytest
```

## Reporting a problem

Open an issue with what you did, what you expected, what happened, and the output of `uv run hygienebot doctor`. For a security problem, follow [SECURITY.md](SECURITY.md) and do not open a public issue.
