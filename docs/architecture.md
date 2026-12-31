# Architecture

> Many minds. One considered verdict.

## Flow

```text
 PR event / manual run / comment
        |
 [resolve job: read-only token, no provider key]
        |
  may this run, and is a review due? -> base SHA, head SHA (pinned once, used everywhere)
        |
 [review job: read-only token, provider key in one step]
        |
  check out BASE commit; fetch HEAD objects only (PR files never hit the disk)
        |
   +----+----+----+----+----+        one OpenCodeReview process per reviewer,
   | OpenAI  Gemini  DeepSeek ...    separate OCR_HOME, clean environment,
   +----+----+----+----+----+        no knowledge of each other
        |            \
        |             +--> metering gateway (localhost, in the Wisdom process)
        |                  holds the key, pins the model, meters cost, enforces caps
        v
  normalise -> fill in missing lines, sort by file and line
        v
  drop findings whose file or line doesn't exist (plain code)
        v
  adjudicate: check each finding against source, merge duplicates, blind to who raised it
        v
  verdict (plain code, not a model) -> result.json (artifact)
        |
 [publish job: pull-requests: write, NO provider key, NO PR source]
        v
  one GitHub review

 [seen and clear jobs: pull-requests and statuses: write, NO provider key]
   start a check once `resolve` accepts the request, and end it however the review ends
   if the owner asked by comment, post an owl too, and remove it at the end
```

## Modules

| Module          | Responsibility                                                  |
|-----------------|-----------------------------------------------------------------|
| `cli.py`        | The commands that the workflows run                             |
| `config.py`     | Typed TOML configuration and defaults                           |
| `models.py`     | JSON contracts shared by every stage, including `result.json`   |
| `repo.py`       | Read-only git access at fixed SHAs, diff and changed-line index |
| `gateway.py`    | Provider access: key custody, metering, budget, call limits     |
| `engine.py`     | OpenCodeReview: version check, isolated run, output parsing     |
| `panel.py`      | Parallel, failure-tolerant execution of the reviewers           |
| `findings.py`   | Locates, sorts and numbers the findings                         |
| `adjudicate.py` | Verification of the findings                                    |
| `pipeline.py`   | Ties the stages together and computes the verdict               |
| `report.py`     | Renders the review; neutralises untrusted text                  |
| `github.py`     | GitHub API access and publishing                                |
| `azure.py`      | Azure DevOps API access and publishing                          |

## Decisions and why

**OpenCodeReview is the review engine.** Wisdom never asks a model to "review this diff" itself.
OCR selects files, groups them, runs its agent loop and locates comments. OCR's own concurrency
parallelises files within one model; Wisdom's panel is separate OCR processes.

**The adjudicator doesn't look for bugs.** It makes one pass over what the reviewers found: it merges
duplicates, rejects what is clearly wrong and leaves what it can't settle as a question. An earlier
version also searched the diff for bugs that everyone had missed. That cost more model calls and made
the adjudicator the judge of its own findings.

**Findings must point at a real place before the adjudicator sees them.** Plain code rejects a finding
only if its file or line doesn't exist, neither at the head commit nor among what the pull request
removed. It doesn't compare the quoted code: reviewers quote loosely, and every rule tried for that
also dropped valid findings. The adjudicator settles those, and `confirmed` still needs an exact
quote. Rejected findings are listed near the end of the review, folded, with the reason. They never
affect the verdict.

**The adjudicator can't drop a serious claim on its own.** It has wrongly rejected a real bug that a
reviewer called high. So if it rejects a critical or high finding, a person is asked to check: the
finding becomes `needs_human`, in the reviewer's words and with the adjudicator's reason. It rules out
approving but never requests changes. The reviewer's severity counts, or the highest one among
duplicates, because an adjudicator that is wrong about the bug is also wrong about how serious it is.
Claims it merged as duplicates share one entry that keeps each reviewer's words, in case they were
different bugs after all.
This doesn't apply when the file or line doesn't exist, which plain code decides.

**A reviewer that doesn't name its commit is kept, with a note.** OCR reports the commit it reviewed.
If that is another commit, the reviewer failed. If it is missing, throwing the findings away could
lose a real bug, so they go through the same checks and the review says that the commit couldn't be
confirmed. Such a reviewer doesn't count towards the `min_reviewers` that a complete review needs, so
it can never be what makes a review clean.

**The base commit is checked out, never the head.** OCR 1.15.2 loads `.opencodereview/rule.json`
from the working tree. With the PR head checked out, a PR can add an `exclude` rule and hide its own
files from review; this was reproduced. In range mode OCR reads file contents from the `--to` commit
through git, so reviewing the head does not need it on disk. Wisdom's own configuration is read from
base for the same reason.

**Settings can also come from a variable.** `WISDOM_CONFIG` is laid over the file, and the merged
result goes through the same strict validation. It travels through the workflow's `secrets`, although
it isn't one, because GitHub prints a step's environment in the log and masks only secrets. Each job
applies it, and `publish` refuses if its configuration differs from the one recorded in the result,
which can happen when one job is re-run after an edit.

**A file OCR can't read makes the review incomplete.** That means one that is too large, or that OCR
takes for binary without an image, font, archive or similar extension. Otherwise padding a file or
adding a NUL byte would hide it. A reviewed file whose name isn't UTF-8 counts too, because no quote
from it could be checked. Other files OCR leaves out (deleted, excluded by its rules, or of a
type it doesn't support) don't: the review says how many there were and lists them.

**A metering gateway sits between OCR and the provider.** OCR reports tokens but not money, and its
budget is counted in tokens. The gateway gives each OCR process a throwaway token, so the real key
never enters its environment or configuration. It pins the model, records the provider-reported cost
and refuses calls that could cross a cap. Before each call it reserves a worst-case estimate;
concurrent calls wait for reservations to settle instead of overshooting together. When the full
estimate no longer fits, the gateway lowers the call's output limit, down to 4,096 tokens, rather than
stop a reviewer that has spent little. A reviewer whose answer hits a lowered limit counts as partial.

The gateway also puts back `reasoning_details`, which OCR drops between tool calls. OpenRouter's
documentation says to return them unmodified, and some models may refuse the request otherwise.

**Part of the budget is reserved for adjudication**, because unverified findings are worthless to
Wisdom.

**Adjudication is blind.** The adjudicator is not told which reviewer raised a finding. It can see
that several findings make the same claim, because merging them is its job. Its instructions say that
a defect only one reviewer noticed is no less real, and that a repeated claim is no more likely to be
true. Attribution is re-attached afterwards.

**A model's word is not enough for `confirmed`.** The adjudicator must quote the offending code.
Plain code checks that the quote exists at the head SHA and that the finding is tied to a line the
PR changed. Anything failing that is downgraded to `needs_human`.

**Only the adjudicator merges duplicates.** Merging by similar wording in plain code lost a finding
when two sentences differed by one name, and merging only identical wording matched nothing in real
reviews. The adjudicator credits every reviewer. Findings reach it in file and line order, so likely
duplicates are judged together. It is also shown what it decided in earlier batches, rejections
included, so that a repeat can join the original.

**Earlier comments are checked again, because silence proves nothing.** Models vary: two reviews of
the same commit by different models matched only 11 of 23 comments. So after the new findings, the
adjudicator also decides about Wisdom's own earlier comments on the code: fixed, still there,
unsure, wrong, answered by the owner, or the same as a new finding. `resolve` reads them, and the
adjudicator isn't told who raised them. They come last, so they never use up money that new findings
need, and failing to check them doesn't make the review incomplete.

- "Fixed" is a separate answer from "rejected", because the adjudicator sometimes changes its mind
  about code that hasn't changed. It also needs the comment's file to have changed since.
- The adjudicator is also shown what changed in the comment's file since it was posted. A bug that one
  push adds and the next one fixes is in neither the base nor the head, so without this it looks like
  a claim that was never right. After a force push the old version may be gone, and it is told so.
- It is told that each comment was confirmed when it was posted. If it still says "rejected" and the
  file has changed since, it is asked once more, and its second answer stands. In a real review it
  rejected a fixed comment even though it had been shown the fix.
- A medium or low comment that the adjudicator now calls wrong is closed. The review lists it with the
  other rejected findings, so that a mistake can be spotted. The comment itself isn't edited.
- A critical or high comment that the adjudicator now calls wrong stays open, for the same reason as
  a new finding does. Deleting the comment clears it.
- One that is still open rules out approving. If it is serious, it also keeps an earlier request for
  changes. It never requests changes by itself: a person may have decided against fixing it.
- "Answered" needs a reply from someone with admin access that says why the code stays as it is. The
  adjudicator judges only whether the reply says that and still applies, not whether it agrees. A new
  finding that it matches with the comment is folded away with it, in full. A reply can't settle
  anything critical, high or at `request_changes_at`, because tools such as Claude reply under the
  owner's name. For the same reason, Wisdom doesn't approve if a comment with a reply was answered or
  rejected.
- `publish` edits only comments that it finds on the pull request under Wisdom's own account.
- Threads aren't resolved. GitHub reportedly requires write access to the code for that.

**The adjudicator never writes Mermaid.** For a serious bug it may list a few steps as data, and plain
code draws them. Each piece of text becomes a label made of characters that Mermaid, HTML and Markdown
don't act on. Unusable steps are dropped without a retry, and never affect the finding or the verdict.

**The verdict is computed by plain code.** `REQUEST_CHANGES` when a confirmed finding reaches the
configured severity; `APPROVE` only if nothing was found *and* the review was complete; otherwise
`COMMENT`. An incomplete review never approves.

**What wasn't checked is shown, not hidden.** If adjudication stops early, the findings it didn't reach
come last in the review, marked as not checked. They never affect the verdict. An earlier request
for changes also stays while a serious finding is left for a person to settle, because the model may
only be less sure than last time about the same bug.

**Three jobs.** The first checks access and pins the commits before anything can be spent, so an
outsider's comment cannot cancel or replace a running review. The job that talks to models cannot
write to GitHub. The job that writes to GitHub has no provider key and no PR source, and treats
`result.json` as untrusted input.

**A check and an owl show that a review is running.** GitHub doesn't list a run started by a
comment with the pull request's checks, because it belongs to the default branch. So two more
small jobs set a commit status on the commit under review: `seen` starts it, and `clear` ends it
whatever happened. For a request made by comment they also post an owl, and remove it once the
review is posted. The owl is a comment because GitHub has no owl reaction. The jobs are separate
so that `resolve` stays read-only, and they run no code of Wisdom's.

**The check is information, not a gate.** Reviews are optional, so a required check would block
every pull request that was never reviewed. A status also belongs to a commit, not to the base it
was compared with, so it can't carry the rule that only a review against the default branch
approves.

**No server, no database.** Every run's `result.json` is a workflow artifact.

**Azure DevOps only comments, and only when asked.** A vote would have to be withdrawn later, while
Azure can already block merging on open comments. It starts from a check that someone queues
on the pull request. Azure takes that run's pipeline file from the pull request itself, so the key is
behind an approval that no pipeline file can remove. That approval also decides who may spend, so
Wisdom has no setting for it. Two stages replace GitHub's three jobs, because nothing needs checking
before the review can start.

## Assumptions

- GitHub.com. `job.workflow_sha`, used to check out Wisdom at the version the caller pinned, is not
  available on GitHub Enterprise Server.
- Providers speak the OpenAI chat-completions protocol. All the default panel's vendors do, directly
  or via OpenRouter.
- The default models are starting points, not measured winners.

## GitHub App (optional)

With the owner's own GitHub App, `publish` posts under the app's name and picture. It uses the app's
token only to post, and reads the configuration with the job's own token, so the app needs just one
permission. `resolve` has no app key, which is why the app's name is a setting of its own: `"first"`
mode has to recognise the app's earlier reviews.

### Buttons (later)

An App could also own a check run with up to three buttons (for example "Re-run Wisdom") shown after
the check completes. Only GitHub Apps can create check runs with actions, and a click arrives as a
`check_run.requested_action` webhook, so **something must be hosted to receive it**. GitHub offers
no way to add an arbitrary button beside Checks. v1 therefore uses what needs no server: the Actions
"Re-run" button, a manual "Run workflow" button and a `/wisdom review` comment.
