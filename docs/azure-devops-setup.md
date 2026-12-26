# Add Wisdom to an Azure DevOps repository

Wisdom reviews a pull request in Azure Repos when you ask, and posts a summary and comments on the
changed lines. Nobody else can spend your money: no pull request starts a review, and each one waits
for your approval before it gets your key.

> **Not yet tried on a real Azure DevOps project.** It is tested against a simulated one.

You need a project administrator's access and an [OpenRouter](https://openrouter.ai) key made just for
Wisdom, with a credit limit on it.

## Set it up

1. **Store the key.** Under **Pipelines > Library**, add a variable group called `wisdom`. Create it
   yourself, because its creator always stays an administrator. Add a variable called
   `OPENROUTER_API_KEY` and lock it, so that it is secret.
2. **Require your approval.** In that group, open **Approvals and checks**, add **Approvals** and
   name only yourself. Allow approvers to approve their own runs.
3. **Be the group's only administrator.** Its administrators can bypass the approval, and by
   default they include the project, build and release administrators. Open **Security** in the
   group, turn off inheritance and remove everyone else. A project administrator may still be able
   to undo this.
4. **Add the pipeline.** Copy [`examples/azure-pipelines.yml`](../examples/azure-pipelines.yml) to
   your default branch as `wisdom.yml`, with `main` in `WISDOM_COMMIT` replaced by a full commit
   SHA from this repository. Under **Pipelines**, create a pipeline from that file.
5. **Lock the pipeline's settings.** In the pipeline, open **Manage security**, turn off inheritance
   and allow only yourself to **Edit build pipeline**. By default every contributor can, and a
   variable added there reaches the step that holds your key.
6. **Let it comment.** Under **Project settings > Repositories > Security**, give the account named
   *your project* **Build Service** the **Contribute to pull requests** permission. If posting is
   still refused, give it to **Project Collection Build Service** too.

## Review a pull request

Open the pipeline, press **Run pipeline**, keep the default branch and enter the pull request's
number. Then approve the run.

**Approve only runs you started yourself, from the default branch.** Editing the pipeline file can't
remove the approval, but someone could edit it on another branch and ask you to approve a run that
copies your key.

If posting fails, for example because step 6 was missed, fix the cause and re-run only the failed
**Publish** stage. The review isn't paid for again.

## What is different from GitHub

- **It only comments.** It never votes, so it can't approve or reject. To stop a merge while comments
  are open, turn on **Check for comment resolution** in the branch policy. The summary is left open
  only when it asks for changes.
- **You always start it by hand**, so `when` under `[review]` does nothing. Neither does `approve` or
  `diagrams` under `[publish]`.
- **It reviews only pull requests into the branch you run it from.** Whoever opens a pull request
  picks its target, and that branch's settings decide where your key is sent.
- **Settings come only from `.github/wisdom.toml`** on the target branch, with the same
  [options](configuration.md). `WISDOM_CONFIG` isn't used. A key for another provider needs its own
  line beside `OPENROUTER_API_KEY` in the pipeline file.
