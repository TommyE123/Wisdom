# Wisdom

![Wisdom: many minds, one considered verdict](docs/images/logo.svg)

[![Tests][tests-badge]][tests]
[![Coverage][coverage-badge]][coverage]
[![Mutation score][mutation-badge]](docs/mutation-testing.md)
[![MegaLinter][lint-badge]][lint]
[![Python 3.12 or later][python-badge]](pyproject.toml)
[![Licence: MIT][licence-badge]](LICENSE)

Wisdom asks two or more AI models to review the same pull request, checks what they say against your
code, and posts one GitHub review.

A single model misses bugs and makes some up. Several models miss different ones, but nobody wants to
read several reviews. Wisdom does the reading:

- **Independent reviewers.** [Choose your own models][choose], two or more. None sees another's findings.
- **No voting.** A real bug that only one model noticed is kept. A mistake that every model agrees on
  is rejected.
- **Checked against the source.** To be confirmed, a finding must quote code that exists in the pull
  request's commit and be tied to a line it changed. Plain code checks that, not a model.
- **Honest about gaps.** An incomplete review says so and never approves.
- **A spending cap** on every review, enforced before each model call.

> **Status: early.** Wisdom is tested with the real review engine, simulated models and a simulated
> GitHub. It has not yet been run with real, paid models, or posted a review on a real pull request
> ([#6][issue-6]). Expect rough edges, and treat it as an extra reviewer, not a gate.

## What you get

![A simulated review: two confirmed bugs, one drawn as a diagram, and a question for a person][sample]

*A simulated example. Wisdom's own code wrote the layout; the pull request and findings are made up,
and the line with the cost and time is left out. Findings on changed lines become comments on the
diff, with a suggested fix that you can apply when there is one. Serious bugs get a diagram when a
sequence of steps explains them best.*

## Quick start

You need admin access to a repository and an [OpenRouter](https://openrouter.ai) account with some
credit. One OpenRouter key covers every default model.

1. **Create a key** in OpenRouter just for Wisdom, and set a credit limit on it.
2. **Add it as a repository secret** named `OPENROUTER_API_KEY`, under **Settings > Secrets and
   variables > Actions**.
3. **Copy [`examples/wisdom.yml`](examples/wisdom.yml)** to `.github/workflows/wisdom.yml`. Replace
   `@main` with a full commit SHA from this repository, then merge it.
4. **Check it for free.** Open **Actions > Wisdom > Run workflow**, enter a pull request number and
   tick **Only check the setup**. No model is called.

Every push to a pull request should then start a review, and so should commenting `/wisdom review`.

- **Prefer fewer reviews?** Set it to review
  [once for each pull request, or only when asked](docs/github-setup.md#choosing-how-often-it-runs).
- **Other models?** Change them in
  [a GitHub setting](docs/github-setup.md#changing-models-without-editing-a-file), with no code to edit.
- **Its own name and owl?** Post as [your own GitHub App](docs/github-setup.md#posting-under-its-own-name-and-picture).

### On your own computer

This needs [uv](https://docs.astral.sh/uv/), Node.js and git. It is tested on Linux only:

```bash
git clone https://github.com/TommyE123/wisdom && cd wisdom
uv sync --no-dev && npm ci --ignore-scripts --prefix engine

# Free: shows the models, the spending cap and the files that would be reviewed.
uv run --no-dev wisdom check --repo /path/to/project --base main

# Paid: reviews the current branch against main and prints the review.
export OPENROUTER_API_KEY=...
uv run --no-dev wisdom review --repo /path/to/project --base main
```

There is a [Docker image](docs/docker.md) to build too.

## How it works

```mermaid
flowchart TB
    pr([Pull request]) --> panel
    subgraph panel [Independent reviewers, each running OpenCodeReview]
        direction LR
        a[One model] ~~~ b[Another model] ~~~ c[More if you like]
    end
    panel --> merge[Merge identical reports]
    merge --> verify[Adjudicator checks each claim in the source]
    verify --> sweep[Search for what everyone missed]
    sweep -->|same checks| verify
    sweep --> verdict{Verdict, by plain code}
    verdict --> review([One GitHub review])
```

1. Each reviewer runs [OpenCodeReview][ocr] on its own.
2. The adjudicator, a different model, tries to disprove every finding by reading the code. It isn't
   told who reported a finding, or how many did.
3. It then looks for bugs that everyone missed. Those face the same checks.
4. Plain code decides the verdict: request changes for a confirmed bug that is serious enough,
   otherwise comment. Approving is off unless you turn it on.

[Architecture](docs/architecture.md) explains the design and the reasons for it.

## What it costs

You pay the model providers directly. Wisdom adds nothing.

- Each review has a **spending cap, $5 by default** (`limits.max_usd`). Wisdom reserves the worst-case
  cost of a call before making it, and refuses a call that could cross the cap. This relies on the
  prices being right.
- 40% is kept back for checking findings, so the reviewers can't use it all.
- The published review shows what each model cost.
- The cap is for each review, and every push starts another. Set a credit limit on the key as well.

[Configuration](docs/configuration.md#controlling-cost) covers ways to spend less.

## Security in short

- Pull request code is never checked out or run, and Wisdom's configuration never comes from the pull
  request, so it can't change how it is reviewed.
- The step that talks to models can't write to GitHub. The job that publishes has no provider key.
- The review engine never sees your key. It gets a throwaway token for a local gateway.
- Pull requests from forks are reviewed only when someone with write access asks.
- **Your code is sent to the model providers.** If it must not leave your organisation, don't use
  Wisdom on it.

[Security](docs/security.md) covers the threats and what remains risky. Please report a vulnerability
[privately](SECURITY.md).

## Documentation

| Using Wisdom                                   | Working on Wisdom                                    |
|------------------------------------------------|------------------------------------------------------|
| [Add it to a repository](docs/github-setup.md) | [Contributing](CONTRIBUTING.md)                      |
| [Configuration](docs/configuration.md)         | [Architecture](docs/architecture.md)                 |
| [Security](docs/security.md)                   | [Upgrading OpenCodeReview](docs/upgrading-engine.md) |
| [Troubleshooting](docs/troubleshooting.md)     | [Mutation testing](docs/mutation-testing.md)         |
| [Docker](docs/docker.md)                       | [Benchmark](docs/benchmark.md)                       |
|                                                | [Releasing](docs/releasing.md)                       |

## Thanks

Wisdom is built on [OpenCodeReview][ocr], which selects the files, runs each model over them and
finds the lines a comment belongs to.

[MIT licence](LICENSE).

[tests]: https://github.com/TommyE123/wisdom/actions/workflows/tests.yml
[tests-badge]: https://github.com/TommyE123/wisdom/actions/workflows/tests.yml/badge.svg?branch=main
[coverage]: https://codecov.io/gh/TommyE123/wisdom
[coverage-badge]: https://img.shields.io/codecov/c/github/TommyE123/wisdom?branch=main&label=Coverage
[mutation-badge]: https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FTommyE123%2Fwisdom%2Fmain%2F.github%2Fbadges%2Fmutation.json
[lint]: https://github.com/TommyE123/wisdom/actions/workflows/mega-linter.yml
[lint-badge]: https://github.com/TommyE123/wisdom/actions/workflows/mega-linter.yml/badge.svg
[python-badge]: https://img.shields.io/badge/Python-3.12%2B-3776ab?logo=python&logoColor=white
[licence-badge]: https://img.shields.io/badge/Licence-MIT-yellow.svg
[issue-6]: https://github.com/TommyE123/wisdom/issues/6
[choose]: docs/configuration.md#choosing-models
[ocr]: https://github.com/alibaba/open-code-review
[sample]: docs/images/sample-review.png
