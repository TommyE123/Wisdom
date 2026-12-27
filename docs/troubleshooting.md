# Troubleshooting

Start with the free setup check: **Actions > Wisdom > Run workflow**, with **Only check the setup**
ticked. Errors appear at the top of the run's summary page.

## Nothing happened

- **Everything was skipped.** The pull request is a draft, comes from a fork or Dependabot, or the
  comment doesn't start with `/wisdom review`.
- **Only `Find the pull request` ran.** The run's summary gives the reason. Usually the pull request
  is closed, the person who started it isn't the repository's owner, or the `when` setting says not
  to review.
- **`Find the pull request` passed but `Review` was skipped.** Someone other than the person who
  started the run re-ran it. Ask for a new review instead.
- **There was no run at all.** Comments and the **Run workflow** button need the workflow file on the
  default branch. GitHub also doesn't run `pull_request` workflows while there is a merge conflict.

## The run failed

| Message                                          | What to do                                                                                                                                  |
|--------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------|
| `OPENROUTER_API_KEY is not set`                  | Add the secret, and pass it under `secrets:` in your workflow file                                                                          |
| `requesting 'pull-requests: write'`              | Copy the `permissions:` block from the example. The setup check needs it too                                                                |
| `workflow was not found`                         | Check the commit SHA in `uses:`, and that your repository allows outside actions                                                            |
| `... is not offered by provider 'openrouter'`    | The adjudicator's model, or too many reviewers', was withdrawn. Choose another                                                              |
| `could not load model prices`                    | The provider was unreachable. Run it again                                                                                                  |
| `... not found`, naming your `config-path`       | The file must exist on the base branch                                                                                                      |
| An error naming `WISDOM_CONFIG`                  | Correct or delete that Actions variable, then start a new run                                                                               |
| `WISDOM_CONFIG has changed since the review`     | Only part of the run was re-run. Restore the old value, or start a new run                                                                  |
| `the GitHub App is only partly set up`           | Set whatever it lists as missing, and check that your workflow file passes it on                                                            |
| `Act as the GitHub App` failed                   | Check the client ID and key, and that the app is installed on this repository. Then re-run the failed job: the review is not paid for again |
| `app-slug should be ...` (a warning)             | Set `WISDOM_APP_SLUG` to the name shown                                                                                                     |
| `the result belongs to a different pull request` | Start a new run instead of re-running part                                                                                                  |

## The review looks wrong

- **"Incomplete".** The review says why: too few models finished or named the commit they
  reviewed, the spending cap was reached, or a file was too large. Raise the limit concerned, or
  comment `/wisdom review` to try again.
- **It commented but didn't approve or request changes.** Approvals are off by default. Wisdom also
  only comments when the branch has moved on since the review, or when GitHub refuses its verdict.
- **Findings are in the summary, not on the lines.** GitHub accepts comments only on lines near a
  change. Everything else goes in the summary.
- **A finding is marked "Not checked".** The adjudicator stopped early or gave no usable decision.
  The review says why when it knows. Judge it yourself, or raise the limit if that was the cause.
- **A reviewer was skipped.** Its provider no longer offers that model. Choose another in the
  configuration.
- **It never posts, but the run is green.** There was nothing to review. The run's summary lists the
  files that were left out.

## It costs too much

Lower `max_usd`, exclude generated files, or
[review less often](github-setup.md#choosing-how-often-it-runs). Each run's summary shows the cost of
each model.

## The review was cancelled

With `when` set to `"every_push"`, the owner's next push replaces a review that is still running, and
so does reopening the pull request or marking it ready. With `"first"` a push doesn't, and with
`"manual"`, the default, none of them do. While one runs, only the newest further request waits, so
an older waiting one is cancelled. If neither explains it, remove any `concurrency` setting from your
own workflow file. Wisdom has its own.
