# Contributing

Thank you for helping. Bug reports, fixes and documentation are all welcome. For anything larger,
please open an issue first, so we can agree on the approach.

## Set up

You need [uv](https://docs.astral.sh/uv/), Node.js and git. The tests run on Linux in CI.

```bash
uv sync
npm ci --ignore-scripts --prefix engine
uv run pytest
```

Or skip that and open the repository in its Dev Container, which has everything installed. In VS
Code, install the
[Dev Containers](https://code.visualstudio.com/docs/devcontainers/containers) extension and choose
**Reopen in Container**. On GitHub, choose **Code > Codespaces**. On macOS, run the
`npm ci` line above again before going back to working outside it, because it installs the engine for
Linux.

The tests use simulated models. They need no key and cost nothing.

## Before opening a pull request

```bash
uv run pytest
uv run mypy
uvx ruff check --config .linter-rules/.ruff.toml src tests
uvx ruff format --config .linter-rules/.ruff.toml src tests
npx markdownlint-cli2 --config .linter-rules/.markdownlint.jsonc README.md "docs/*.md"
```

CI runs the tests on the oldest and newest supported Python versions, and
[MegaLinter](https://megalinter.io) on everything.
[Mutation testing](docs/mutation-testing.md) shows how well your tests would catch a mistake.

- Keep a pull request to one change, and say why it is needed.
- Add a test for changed behaviour, and update the documentation if it is no longer true.
- Give it a [Conventional Commits](https://www.conventionalcommits.org) title, such as
  `fix: count refused calls once`.
- Link an issue if it changes behaviour.
- Pull requests are squash merged, and the title becomes a line in the release notes.
- Never include a real key, or a model's reply about private code.

## What must stay true

[Architecture](docs/architecture.md) explains the design. A change that breaks one of these won't be
merged:

- Pull request content is untrusted. It is never run or used as configuration.
- Nothing that talks to models can write to GitHub, and nothing that writes to GitHub has a provider
  key.
- Reviewers don't see each other's findings, and nothing is decided by voting.
- Only checked findings are published as confirmed. An incomplete review never approves.
- Keys, source code and raw model replies are never logged.

By contributing you agree that your work is published under the [MIT licence](LICENSE).
