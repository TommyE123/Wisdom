# Wisdom

![Wisdom: many minds, one considered verdict](docs/images/logo.svg)

[![Unit Tests][tests-badge]][tests]
[![Test Coverage][coverage-badge]][coverage]
[![Quality Gate Status][quality-badge]][quality]
[![Mutation score][mutation-badge]](docs/mutation-testing.md)
[![License: MIT][license-badge]](LICENSE)

Wisdom asks two or more AI models to review the same pull request, checks what they say against your
code, and posts one review. It works in GitHub and Azure DevOps.

A single model misses bugs and makes some up. Several models miss different ones, but nobody wants to
read several reviews. Wisdom does the reading:

- **Independent reviewers.** [Choose your own models][choose], two or more. None sees another's findings.
- **No voting.** A real bug that only one model noticed is kept. A mistake that every model agrees on
  is rejected. If a model called it critical or high, you are asked to check.
- **Checked against the source.** To be confirmed, a finding must quote code that exists in the pull
  request's commit and be tied to a line it changed. Plain code checks that, not a model.
- **Honest about gaps.** An incomplete review says so and never approves.
- **A spending cap** on every review, enforced before each model call.

> **Status: early.** Wisdom reviews its own pull requests on GitHub with real, paid models
> ([see one][real-review]). The Azure DevOps version has only been tested against a simulated
> project. Expect rough edges, and treat it as an extra reviewer, not a gate.

## What you get

![A simulated review that lists its findings, and a comment on the code with a diagram][sample]

*A simulated example. Wisdom's own code wrote the layout; the pull request and findings are made up,
and the line with the cost and time is left out. Findings on changed lines become comments on the
diff, with a suggested fix that you can apply when there is one. Serious bugs get a diagram when a
sequence of steps explains them best.*

**Some files aren't reviewed by default.** OpenCodeReview, the engine Wisdom runs, leaves out most test
files, Markdown and file types it doesn't know. Each review counts the changed files it skipped, and
lists the first 100. To include Markdown, for example, merge a file called
`.opencodereview/rule.json` that contains `{"include": ["**/*.md"]}`.

**Ask again after a fix.** On GitHub, for a pull request into the default branch, the next review
marks the comments you have fixed. If it is complete, it also folds away older reviews, except one
that still requests changes.
[How that works](docs/github-setup.md#reviewing-the-same-pull-request-again).

**Not going to fix something?** On GitHub, reply to its comment with the reason, then ask for another
review. Smaller findings are folded away. Serious ones stay open until they're fixed or you delete
the comment.

## Quick start

This is for GitHub. For Azure DevOps, follow [its own setup page](docs/azure-devops-setup.md).

You need admin access to a repository and an [OpenRouter](https://openrouter.ai) account with some
credit. One OpenRouter key covers every default model.

1. **Create a key** in OpenRouter just for Wisdom, and set a credit limit on it.
2. **Add it as a repository secret** named `OPENROUTER_API_KEY`, under **Settings > Secrets and
   variables > Actions**.
3. **Copy [`examples/wisdom.yml`](examples/wisdom.yml)** to `.github/workflows/wisdom.yml`. Replace
   `@main` with the full commit SHA of the
   [latest release](https://github.com/TommyE123/wisdom/releases/latest), then merge it.
4. **Check it for free.** Open **Actions > Wisdom > Run workflow**, enter a pull request number and
   tick **Only check the setup**. No model is called.

To start a review, comment `/wisdom review` on a pull request. Only the repository's owner can, or in
an organisation anyone with admin access to the repository, because each review spends the owner's
money. Nothing starts by itself.

- **Want automatic reviews?** Turn them on for
  [your own pushes and pull requests](docs/github-setup.md#choosing-how-often-it-runs).
- **Other models?** Change them in
  [a GitHub setting](docs/github-setup.md#changing-models-without-editing-a-file), with no code to edit.
- **Its own name and owl?** Post as [your own GitHub App](docs/github-setup.md#posting-under-its-own-name-and-picture).

## How it works

```mermaid
flowchart TB
    pr([Pull request]) --> panel
    subgraph panel [Independent reviewers, each running OpenCodeReview]
        direction LR
        a[One model] ~~~ b[Another model] ~~~ c[More if you like]
    end
    panel --> checks[Basic checks, by plain code]
    checks --> judge[One judge merges duplicates and drops what is clearly wrong]
    judge --> verdict{Verdict, by plain code}
    verdict --> review([One review])
```

1. Each reviewer runs [OpenCodeReview][ocr] on its own.
2. Plain code does the basic checks: was the right commit reviewed, and does each finding point at a
   file and line that exist?
3. The judge, a different model that the settings call the adjudicator, reads the code behind each
   finding. It merges duplicates, drops findings that are clearly wrong and turns the ones it can't
   settle into questions for you. It doesn't look for new bugs, and isn't told who reported a finding.
4. Plain code decides the verdict: request changes for a confirmed bug that is serious enough,
   otherwise comment. Approving is off unless you turn it on.

[Architecture](docs/architecture.md) explains the design and the reasons for it.

## What it costs

You pay the model providers directly. Wisdom adds nothing.

- Each review has a **spending cap, $5 by default** (`limits.max_usd`). Wisdom reserves the worst-case
  cost of a call before making it, and refuses a call that could cross the cap. This relies on the
  prices being right.
- 40% is kept back for checking findings, so the reviewers can't use it all.
- The published review shows what each model cost. As a guide, one review by the default models and
  three extra ones cost $1.15. Wisdom's own pull requests use cheaper models, and recent reviews cost
  between $0.02 and $0.26.
- The cap is for each review, not each month. Set a credit limit on the key as well.

[Configuration](docs/configuration.md#controlling-cost) covers ways to spend less.

## Security in short

- Pull request code is never checked out or run, and Wisdom's configuration never comes from the pull
  request. But anyone who can push a branch to your repository can change the workflow file on it, and
  [so reach your secrets](docs/security.md#what-remains-risky).
- The step that talks to models can't write to GitHub. The job that publishes has no provider key.
- The review engine never sees your key. It gets a throwaway token for a local gateway.
- On GitHub, only the repository's owner can start a review, or in an organisation anyone with admin
  access to the repository. In Azure DevOps others can queue one, but it waits for your approval.
  Forks are never reviewed automatically.
- **Your code is sent to the model providers.** If it must not leave your organisation, don't use
  Wisdom on it.

[Security](docs/security.md) covers the threats and what remains risky. Please report a vulnerability
[privately](SECURITY.md).

## Documentation

| Using Wisdom                                         | Working on Wisdom                                    |
|------------------------------------------------------|------------------------------------------------------|
| [Add it to GitHub](docs/github-setup.md)             | [Contributing](CONTRIBUTING.md)                      |
| [Add it to Azure DevOps](docs/azure-devops-setup.md) | [Architecture](docs/architecture.md)                 |
| [Configuration](docs/configuration.md)               | [Upgrading OpenCodeReview](docs/upgrading-engine.md) |
| [Security](docs/security.md)                         | [Mutation testing](docs/mutation-testing.md)         |
| [Troubleshooting](docs/troubleshooting.md)           | [Releasing](docs/releasing.md)                       |

## Thanks

Wisdom is built on [OpenCodeReview][ocr], which selects the files, runs each model over them and
finds the lines a comment belongs to.

[MIT licence](LICENSE).

[tests]: https://github.com/TommyE123/wisdom/actions/workflows/tests.yml
[tests-badge]: https://github.com/TommyE123/wisdom/actions/workflows/tests.yml/badge.svg?branch=main
[coverage]: https://codecov.io/gh/TommyE123/wisdom
[coverage-badge]: https://img.shields.io/codecov/c/github/TommyE123/wisdom?branch=main&label=Test%20Coverage
[quality]: https://sonarcloud.io/summary/new_code?id=TommyE123_Wisdom
[quality-badge]: https://sonarcloud.io/api/project_badges/measure?project=TommyE123_Wisdom&metric=alert_status
[mutation-badge]: https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2FTommyE123%2Fwisdom%2Fmain%2F.github%2Fbadges%2Fmutation.json
[license-badge]: https://img.shields.io/badge/License-MIT-yellow.svg
[real-review]: https://github.com/TommyE123/wisdom/pull/137#pullrequestreview-6564951756
[choose]: docs/configuration.md#choosing-models
[ocr]: https://github.com/alibaba/open-code-review
[sample]: docs/images/sample-review.png
