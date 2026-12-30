# Security

Wisdom reads code that anyone may have written, holds a key that costs money, and writes to GitHub.
Its design keeps those three apart.

## Trust boundaries

| Job       | Reads                               | GitHub token                   | Provider keys |
|-----------|-------------------------------------|--------------------------------|---------------|
| `resolve` | The pull request and its comments   | Read-only                      | None          |
| `review`  | The code, through git at fixed SHAs | Read-only                      | One step only |
| `publish` | The result file and configuration   | Pull requests: write           | None          |
| `seen`    | Nothing from the pull request       | Pull requests, statuses: write | None          |
| `clear`   | Only how the review ended           | Pull requests, statuses: write | None          |

- **Pull request code is never checked out or run.** The base commit is checked out. The pull
  request's commits are only fetched as git objects.
- **Configuration comes from the base commit and the `WISDOM_CONFIG` variable**, so a pull request
  cannot change how it is reviewed.
- **The step that holds the provider keys has no GitHub token.** Inside it, OpenCodeReview gets a
  throwaway token for a local gateway, never the real key.
- **The publishing job doesn't trust the result.** The pull request and its commits come from the
  `resolve` job, and the verdict is worked out again.
- **Only the publishing job gets your GitHub App's private key**, if you use an app. It makes a token
  that lasts for that job, covers that repository and can only read and write pull requests. The
  `resolve` job's steps learn whether the key is set, not its value.
- **Wisdom recognises its own earlier reviews by account**, `github-actions` or the app you name.
  Anyone can copy the hidden marker, so a marker from another account is ignored. Only its own comments
  and reviews are ever edited, but someone with write access can edit them too, so the judge treats
  their text as untrusted.
- **Links to Claude hold only Wisdom's own words**, the pull request's number and repository, and a
  hidden marker. Claude then reads the review itself, whose text came from models, so read what it
  proposes before you accept it.
- **Every action is pinned to a full commit SHA.** Wisdom's own code comes from the exact commit you
  pinned.
- **Only a review against the default branch can approve.** Whoever opens a pull request picks its
  base, so they could pick a branch that hides a change or has lenient settings, and switch
  afterwards. On any other base, Wisdom never approves and never lifts an earlier request for changes.
  It can't undo an approval if the base changes later, so check the base before you merge.

## Azure DevOps

The same rules hold, with these differences:

- **The key waits for your approval.** It is in a variable group whose approval check is outside the
  pipeline file. Azure runs the pull request's own version of that file, which could copy the key, so
  don't approve a run on a pull request that changes it.
- **Only pull requests into the default branch are reviewed**, so nobody can point Wisdom at a branch
  whose settings send the key elsewhere. `WISDOM_CONFIG` isn't used.
- **Whoever can change the default branch or the pipeline's settings can reach the key** in a run you
  approve. The setup guide limits the second to you.
- **Wisdom never votes**, so it can't approve a pull request.
- **Both stages run as the project's build account**, which may comment. The step with the provider
  key isn't given that account's token, and the publishing stage isn't given the key.

## Threats

| Threat                                     | What Wisdom does                                                                                     |
|--------------------------------------------|------------------------------------------------------------------------------------------------------|
| A fork's pull request spends your money    | Never automatic: the owner must ask                                                                  |
| Someone else asks for or re-runs a review  | Only the owner can start one. That is checked before any key is used, and can't cancel a running one |
| Code tells the models to approve           | Plain code decides the verdict. Quotes are checked against the source. Approvals are off by default  |
| A model's text contains mentions or HTML   | Neutralised before publishing                                                                        |
| A huge pull request runs up a bill         | A spending cap for each review, checked before every call                                            |
| A title or comment contains shell commands | Never placed in a script                                                                             |

Never call Wisdom from `pull_request_target`. It refuses to run on that event.

## What remains risky

- **Your code goes to the model providers.** See below.
- **With `deepwiki = true`, the models' questions go to DeepWiki**, an outside service. They are told
  not to include your code, but a model can get that wrong, or a pull request can talk it into doing
  so. Leave this off for private repositories. The provider limits below don't cover it. Its answers
  are untrusted too: anyone can write a public repository. They can't confirm a finding without a
  quote from your code, but they could mislead a model into missing or rejecting one.
- **Prompt injection can still hide a bug.** Code that misleads every model may get a clean review.
  Treat Wisdom as an extra reviewer, not a gate.
- **Files OpenCodeReview leaves out don't stop an approval.** It skips some test files, `vendor/`,
  `dist/` and types it doesn't know, such as `setup.cfg`. The review lists what it skipped, so read
  that list before you trust an approval, and keep a human reviewer if it matters.
- **Anyone who can push a branch can reach your secrets.** They can edit a workflow file on that
  branch. This is true of every repository secret on GitHub, with or without Wisdom, so the owner-only
  rule can't stop them. A pull request against a branch with its own settings could send your code and
  key to another provider. Check its base branch before you ask for a review.
- **`WISDOM_CONFIG` skips code review.** Anyone with write access to an organisation's repository,
  or any collaborator on a personal one, can edit repository variables. They could raise the
  spending cap, turn on approvals (with an app, nothing else stands in the way) or send code and the
  key to another provider, without a pull request. They could already do the same by pushing a
  workflow file that uses the key, so this trusts nobody new. Only organisation owners, and people
  they delegate it to, can edit organisation variables. To rule it out, remove the `WISDOM_CONFIG`
  line from your workflow file.
- **Your GitHub App's private key works everywhere the app is installed.** Anyone who gets it can
  read, comment on and approve pull requests in all of those repositories, though not change their
  code. Install the app only where Wisdom runs, and give it no other permission.
- **An app's reviews can start other workflows.** GitHub ignores events caused by `github-actions`,
  but not those caused by an app. Check any workflow of yours that runs on `pull_request_review`.
- **The cap is for each review, not each day.** Set a credit limit on the key itself, above all if you
  turn on [automatic reviews](github-setup.md#choosing-how-often-it-runs).
- **A commit pushed to a fork just after you ask is the one reviewed.** It still isn't run, and the
  review names the commit it covers.
- **Results are kept as workflow artifacts.** They quote code and include findings that were not
  published. On a public repository, anyone signed in to GitHub can download them.
- **Installation trusts package registries.** Python and npm dependencies are locked by hash and npm
  install scripts are off, but the tool that builds Wisdom's Python package is not locked.
- **GitHub Enterprise Server is not supported**, because it lacks a feature the workflow needs to
  find its own version.

## Keeping your code private

OpenRouter passes requests to the companies that host each model, and their policies differ. You
can restrict which are used:

- In your [OpenRouter privacy settings](https://openrouter.ai/settings/privacy), turn off providers
  that may train on your data, or require zero data retention for everything.
- In Wisdom's configuration, uncomment the last block of
  [`examples/wisdom.toml`](../examples/wisdom.toml). It sends `data_collection = "deny"` and
  `zdr = true` with every request. `zdr` can still allow providers that keep data only to prevent
  abuse, unless your account is set to **ZDR only**.

Fewer hosts qualify under these limits, so a model may become unavailable. OpenRouter explains the
options under [provider logging](https://openrouter.ai/docs/features/privacy-and-logging) and
[data collection](https://openrouter.ai/docs/guides/privacy/data-collection).

In Azure DevOps you can also [use a provider directly](configuration.md#adding-a-provider), under your
own agreement with it. If code must not leave your organisation at all, don't use Wisdom on it.
