# Releasing

[Release Please](https://github.com/googleapis/release-please) keeps one release pull request open.
It collects everything merged since the last release, and works out the next version from the pull
request titles:

- `feat!:`, or any other type with a `!`, raises the first number.
- `feat:` raises the middle number.
- Everything else raises the last number, because other repositories run Wisdom's workflows directly
  and need those changes too. Only `mutation:`, the mutation score update, doesn't count.

Merging that pull request updates the version in the code, tags it and creates the GitHub release with
its notes. **Weekly Release** does that every week, once the required checks pass. To release sooner,
merge it yourself. To skip a week, turn off the job in cron-job.org.

## Set it up once

Do the first two steps before the workflows reach `main`. A workflow that names a missing environment
creates it without the limit to `main`.

1. **Create the environment.** Under **Settings > Environments**, create `release`. Under **Deployment
   branches and tags**, allow only `main`.
2. **Add the token.** Create a [fine-grained token][token] for this repository only, with **Contents**,
   **Issues** and **Pull requests** set to **Read and write**. Add it to that environment as a secret
   called `RELEASE_PLEASE_TOKEN`.
3. **Schedule the weekly run.** Create a second fine-grained token for this repository only, with just
   **Actions** set to **Read and write**. In [cron-job.org](https://cron-job.org), create a weekly job:

   - **URL:**

     ```text
     https://api.github.com/repos/TommyE123/Wisdom/actions/workflows/release-please-auto-merge.yml/dispatches
     ```

   - **Method:** `POST`
   - **Headers:** `Authorization` is `Bearer`, a space and the second token. `Accept` is
     `application/vnd.github+json`.
   - **Body:** `{"ref":"main"}`

4. **Use pull request titles.** Under **Settings > General > Pull Requests**, set the default message
   for squash merging to the pull request title. Otherwise a pull request with one commit uses that
   commit's title, which nothing checks, and the change can be missing from the release.

Never give cron-job.org the first token, which can change the code. The second can still start any
workflow with a **Run workflow** button, including a paid review.

**Allow auto-merge** must be on in the repository settings, and any ruleset that blocks force pushes
must exclude `release-please--**`, because Release Please rewrites its branch. When a token expires,
releases stop until you replace it. Reviews aren't affected.

[token]: https://github.com/settings/personal-access-tokens/new
