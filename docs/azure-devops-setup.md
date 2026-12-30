# Add Wisdom to an Azure DevOps repository

Wisdom adds a check to each pull request that you start with a button. It then posts a summary and
comments on the changed lines. No pull request starts a review by itself, and each review waits for
your approval before it gets your key.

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
   your default branch as `wisdom.yml`. Put your project and repository in `name`, and the full
   commit SHA of the [latest release](https://github.com/TommyE123/wisdom/releases/latest) in
   `WISDOM_COMMIT`. If your default branch isn't `main`, change `ref`.
   Under **Pipelines**, create a pipeline from that file. Then, in the variable group's **Pipeline
   permissions**, add this pipeline. Don't choose **Open access**.
5. **Lock the pipeline's settings.** In the pipeline, open **Manage security**, turn off inheritance
   and allow only yourself to **Edit build pipeline**. By default every contributor can, and a
   variable added there reaches the step that holds your key.
6. **Let it comment.** Under **Project settings > Repositories > Security**, give the account named
   *your project* **Build Service** the **Contribute to pull requests** permission. If posting is
   still refused, give it to **Project Collection Build Service** too.
7. **Add the button.** Under **Project settings > Repositories**, open the policies of your default
   branch and add a **Build validation** policy. Choose the pipeline, set the trigger to **Manual**
   and the requirement to **Optional**, and call it `Wisdom`.

## Review a pull request

1. Look at the pull request's files. **If it changes `wisdom.yml`, don't review it.** Azure uses the
   pull request's own version of that file, which could copy your key.
2. In the pull request's checks, find **Wisdom** and queue it.
3. Open the run and approve it.

Anyone allowed to queue builds can press the button too, but nothing is spent until you approve.
The run keeps the version of `wisdom.yml` it started with, even if the pull request changes
afterwards. So if you didn't start it, reject it and start your own.

If posting fails, for example because step 6 was missed, fix the cause and re-run only the failed
**Publish** stage. The review isn't paid for again.

## What is different from GitHub

- **It only comments.** It never votes, so it can't approve or reject. To stop a merge while comments
  are open, turn on **Check for comment resolution** in the branch policy. The summary is left open
  only when it asks for changes.
- **It looks plainer.** There are no coloured boxes, diagrams or links to Claude, because Microsoft
  doesn't document the first two for pull requests, and the links need a repository on GitHub.
- **You always start it by hand**, so `when` under `[review]` does nothing. Neither does `approve` or
  `diagrams` under `[publish]`.
- **It reviews only pull requests into the default branch.** Whoever opens a pull request picks its
  target, and that branch's settings decide where your key is sent. For the same reason, look twice
  before you merge a change to `.github/wisdom.toml`.
- **Settings come only from `.github/wisdom.toml`** on the default branch, with the same
  [options](configuration.md). `WISDOM_CONFIG` isn't used. A key for another provider needs its own
  line beside `OPENROUTER_API_KEY` in the pipeline file.
