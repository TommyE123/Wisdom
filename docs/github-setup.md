# Add Wisdom to a repository

This takes about five minutes. You need admin access to the repository and an
[OpenRouter](https://openrouter.ai) account with some credit.

## What you create

1. **A provider key.** Create one in OpenRouter just for Wisdom, and set a credit limit on it. The
   limit is a second safeguard: Wisdom's own cap applies to each review, not to each month.
2. **A repository secret.** Under **Settings > Secrets and variables > Actions**, add
   `OPENROUTER_API_KEY`.
3. **A workflow file.** Copy [`examples/wisdom.yml`](../examples/wisdom.yml) to
   `.github/workflows/wisdom.yml`. Replace `@main` with a full commit SHA from this repository,
   because the workflow is given your key.

Merge that to your default branch. The comment and the button work only from there.

If your repository restricts which actions may run (**Settings > Actions > General**), allow
`TommyE123/wisdom`, `astral-sh/setup-uv` and GitHub's own actions.

## Check it for free

Open **Actions > Wisdom > Run workflow**, enter the number of an open pull request, tick **Only check
the setup** and run it. The run's summary shows the models, the spending cap, which keys are set and
which files would be reviewed. No model is called and nothing is published.

## When it runs

| Event                                    | What happens                                         |
|------------------------------------------|------------------------------------------------------|
| Pull request opened, updated or reopened | Reviewed, unless it is a draft or `when` says not to |
| Draft marked ready for review            | Reviewed, unless `when` says not to                  |
| Pull request from a fork or Dependabot   | Not reviewed until someone with write access asks    |
| Comment starting `/wisdom review`        | Reviewed, if the commenter has write access          |
| **Run workflow** button                  | Reviewed, or only checked if you tick the box        |

The run's summary shows the review and what it cost. An incomplete review, for example when a
provider was down, is still published. It says what is missing and never approves.

### Choosing how often it runs

Set `when` under `[review]` in the [configuration](#configuration):

| `when`                   | What starts a review automatically                                           |
|--------------------------|------------------------------------------------------------------------------|
| `"every_push"` (default) | Opening the pull request, and every push. Each one is a new, paid review     |
| `"first"`                | Opening the pull request, until Wisdom has reviewed it once. Pushes never do |
| `"manual"`               | Nothing                                                                      |

A `/wisdom review` comment and the **Run workflow** button work in every mode. With `"every_push"`,
a push cancels a review that is still running.

With `"first"`, opening includes reopening and marking a draft ready. A review counts, even one you
asked for, once it is published. Reopening or marking ready before then cancels the running review
and starts another. If the first review fails, or GitHub couldn't start it because of a merge
conflict, ask for one with a comment.

## Configuration

Wisdom works without a configuration file. To change something, copy
[`examples/wisdom.toml`](../examples/wisdom.toml) to `.github/wisdom.toml`. It is read from the pull
request's base commit, so a change counts only once it is merged.

These are the workflow's inputs:

| Input         | Default               | Meaning                         |
|---------------|-----------------------|---------------------------------|
| `pr-number`   | required              | The pull request to review      |
| `config-path` | `.github/wisdom.toml` | Where the configuration file is |
| `preflight`   | `false`               | Only check the setup            |

### Using a provider directly

The workflow also accepts `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`, `GEMINI_API_KEY`,
`MOONSHOT_API_KEY`, `OPENAI_API_KEY`, `XAI_API_KEY` and `ZAI_API_KEY`. Add the secret, pass it under
`secrets:` in your workflow file, and use the same name for `api_key_env` in your configuration. Pass
only the keys you use. Don't use `secrets: inherit`, which hands over every secret you have.

### Letting Wisdom approve

Approvals are off by default. To allow them, set `approve = true` under `[publish]`, and tick
**Allow GitHub Actions to create and approve pull requests** under **Settings > Actions > General**.
A bot's approval can satisfy a branch protection rule that was meant for people.

If something doesn't work, see [troubleshooting](troubleshooting.md). For what Wisdom can and can't
access, see [security](security.md).
