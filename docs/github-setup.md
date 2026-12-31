# Add Wisdom to a repository

This takes about five minutes. You need admin access to the repository and an
[OpenRouter](https://openrouter.ai) account with some credit.

## What you create

1. **A provider key.** Create one in OpenRouter just for Wisdom, and set a credit limit on it. The
   limit is a second safeguard: Wisdom's own cap applies to each review, not to each month.
2. **A repository secret.** Under **Settings > Secrets and variables > Actions**, add
   `OPENROUTER_API_KEY`.
3. **A workflow file.** Copy [`examples/wisdom.yml`](../examples/wisdom.yml) to
   `.github/workflows/wisdom.yml`. Replace `@main` with the full commit SHA of the
   [latest release](https://github.com/TommyE123/wisdom/releases/latest), because the workflow is given
   your key. Put the version after it, such as `# v1.0.0`, and Renovate can offer you each new release.

Merge that to your default branch. The comment and the button work only from there.

If your repository restricts which actions may run (**Settings > Actions > General**), allow
`TommyE123/wisdom`, `astral-sh/setup-uv` and GitHub's own actions.

## Check it for free

Open **Actions > Wisdom > Run workflow**, enter the number of an open pull request, tick **Only check
the setup** and run it. The run's summary shows the models, the spending cap, which keys are set and
which files would be reviewed. No model is called and nothing is published.

## When it runs

| Event                                    | What happens                                       |
|------------------------------------------|----------------------------------------------------|
| Pull request opened, updated or reopened | Not reviewed, unless you turn that on with `when`  |
| Draft marked ready for review            | The same                                           |
| Pull request from a fork or Dependabot   | Not reviewed until the owner asks                  |
| Comment starting `/wisdom review`        | Reviewed, if the commenter is the owner            |
| **Run workflow** button                  | Reviewed for the owner. Anyone else can only check |

After the owner's comment, Wisdom replies with an owl (🦉) that links to the run. The owl goes when
the review is posted, or says so if there was nothing to review or the review didn't finish.

The run's summary shows the review and what it cost. An incomplete review, for example when a
provider was down, is still published. It says what is missing and never approves.

### Reviewing the same pull request again

A review opens with what to do, then lists its findings with links to the code, the serious ones
first. **Fix with Claude** opens [Claude Code](https://claude.ai/code) with the pull request filled
in. Nothing starts until you send it, and it runs on your own Claude plan. Ignore the link if you
don't use Claude.

Each new review also checks Wisdom's earlier comments on the code:

- **Fixed:** the comment is edited to say so, with the original folded underneath.
- **Wrong after all:** the review lists it with the rejected findings, and why. The comment stays as
  it is. A critical or high one counts as unclear instead.
- **Still there, or unclear:** the review links to it, and Wisdom won't approve. If it is serious, an
  earlier request for changes stays too. If you don't mean to fix it, reply with the reason. A comment
  counts as unclear if it is posted, or its description of the bug is edited, while the review runs.
- **Answered:** if you replied with why you're leaving the code as it is, the comment moves to a folded
  list, and so does the same finding if it comes up again. Only replies from people with admin access
  count. Critical and high findings, and any that reach `request_changes_at`, stay open whatever you
  reply; delete the comment to drop one. Wisdom won't approve on the strength of a reply.
- **Older reviews** are folded once a complete review replaces them, except one that is still
  requesting changes.

Only comments on the code are checked again. Some findings appear only in the text of a review, for
example because the code isn't part of the change. If the next review misses one of those, only the
folded review still shows it.

After a rebase or an amended commit, Wisdom may no longer have the version a comment was about. It
then can't tell that the file changed, so it leaves the comment open.

Comments are edited and reviews folded only on pull requests into the default branch. Wisdom doesn't
resolve the threads, because that would need write access to your code. Azure DevOps has none of
this yet.

### The check on the pull request

While a review runs, the pull request shows a check named `Wisdom`, on the commit being reviewed. It
ends however the review ends, and links to the review, or to the run if none was posted:

| Check   | Meaning                                                                         |
|---------|---------------------------------------------------------------------------------|
| Pending | The review is running, or waiting for an earlier one                            |
| Success | The review finished, or there was nothing to review. It may still have findings |
| Failure | Wisdom's verdict is to request changes, even if the review is incomplete        |
| Error   | The review is incomplete, failed or was cancelled, or a file couldn't be read   |

If GitHub won't let Wisdom request changes, the review is posted as a comment, but the check still
says Failure. If GitHub refuses the final update, the check stays pending and the run shows a
warning. Another review of the same commit replaces it.

Don't make it a required check. Reviews are optional, so that would block every pull request you never
asked Wisdom to review.

### Who can start a review

Only the repository's owner, because each review spends the owner's money. That covers comments, the
button and automatic reviews. Someone else re-running a workflow run doesn't start a review either.
An organisation has no single owner, so there it means anyone with admin access to the repository.

The free setup check is open to anyone who can press the button.

### Choosing how often it runs

Set `when` under `[review]` in the [configuration](#configuration):

| `when`               | What starts a review automatically                                           |
|----------------------|------------------------------------------------------------------------------|
| `"every_push"`       | Opening the pull request, and every push. Each one is a new, paid review     |
| `"first"`            | Opening the pull request, until Wisdom has reviewed it once. Pushes never do |
| `"manual"` (default) | Nothing                                                                      |

Automatic reviews start only for what the owner does. When anyone else opens a pull request or pushes
to one, the owner has to ask.

The owner's `/wisdom review` comment and the **Run workflow** button work in every mode. With
`"every_push"`, the owner's next push cancels a review that is still running.

With `"first"`, opening includes reopening and marking a draft ready. A review counts, even one you
asked for, once it is published. Reopening or marking ready before then cancels the running review
and starts another. If the first review fails, or GitHub couldn't start it because of a merge
conflict, ask for one with a comment.

## Configuration

Wisdom works without a configuration file. To change something, copy
[`examples/wisdom.toml`](../examples/wisdom.toml) to `.github/wisdom.toml`. It is read from the pull
request's base commit, so a change counts only once it is merged.

### Changing models without editing a file

You can put the same settings in an Actions variable called `WISDOM_CONFIG`, under **Settings >
Secrets and variables > Actions > Variables**. The next review uses it, with nothing to merge. An
organisation variable covers every repository you share it with.

The variable is laid over the configuration file and wins where both set something:

- Tables merge setting by setting, so this changes only the adjudicator's model:

  ```toml
  [adjudicator]
  model = "vendor/model-name"
  ```

- Lists are replaced whole. To change one reviewer, include every `[[reviewers]]` entry you want.
- Changing a model drops the file's `input_price` and `output_price` for it, because they belonged to
  the old model. Changing a provider's `base_url` doesn't, so set the prices again if they differ.

An invalid value starts no review, and the error names `WISDOM_CONFIG`. GitHub hides each line of
the value in the logs, but the models and the spending cap are still shown. If a change reaches a
run partway through, publishing stops instead of mixing old and new settings.

The variable reaches Wisdom through the `WISDOM_CONFIG` line in
[`examples/wisdom.yml`](../examples/wisdom.yml). Workflow files copied before that line existed need
it added.

### Workflow inputs

| Input           | Default  | Meaning                                    |
|-----------------|----------|--------------------------------------------|
| `pr-number`     | required | The pull request to review                 |
| `preflight`     | `false`  | Only check the setup                       |
| `app-client-id` | none     | Your GitHub App's client ID                |
| `app-slug`      | none     | The last part of your GitHub App's address |

Pass the secrets by name, as the example does. Don't use `secrets: inherit`, which hands over every
secret you have.

### Posting under its own name and picture

Reviews normally come from `github-actions`. To give Wisdom its own name and picture, register a
GitHub App. You don't need another account, and nothing has to be hosted.

1. Under your account's or organisation's **Settings > Developer settings > GitHub Apps**, choose
   **New GitHub App**.
2. Give it a name and any homepage address, such as your repository's. Under **Webhook**, untick
   **Active**.
3. Under **Repository permissions**, set **Pull requests** to **Read and write**. It needs nothing
   else. Keep **Only on this account**, and create it.
4. On the app's page, note the **Client ID** and generate a **private key**. A `.pem` file downloads.
   Under **Display information**, upload a picture. [This owl](images/app-icon.png) is ready to use.
5. Choose **Install App** and pick the repositories Wisdom reviews.
6. In the repository or organisation, under **Settings > Secrets and variables > Actions**, add:

| Kind     | Name                     | Value                                                     |
|----------|--------------------------|-----------------------------------------------------------|
| Variable | `WISDOM_APP_CLIENT_ID`   | The client ID                                             |
| Variable | `WISDOM_APP_SLUG`        | The last part of the app's address, `github.com/apps/...` |
| Secret   | `WISDOM_APP_PRIVATE_KEY` | Everything in the `.pem` file. Delete the file afterwards |

The example workflow already passes these on. With only some of them set, a run stops before any
review is paid for. The setup check catches that too, but can't tell whether the key works.

You can switch while pull requests are open: Wisdom still recognises what it posted as
`github-actions`. Going back isn't as tidy. Without the app's name, it no longer recognises the app's
reviews, so dismiss any of its requests for changes by hand.

### Letting Wisdom approve

Approvals are off by default. To allow them, set `approve = true` under `[publish]`. Wisdom only
approves pull requests [reviewed against the default branch](security.md#trust-boundaries). If you
post as `github-actions`, also tick **Allow GitHub Actions to create and approve pull requests**
under **Settings > Actions > General**. With your own GitHub App, `approve = true` is the only
switch. A bot's approval can satisfy a branch protection rule that was meant for people.

If something doesn't work, see [troubleshooting](troubleshooting.md). For what Wisdom can and can't
access, see [security](security.md).
