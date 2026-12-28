# Code Review Guidance

This document defines repository-specific review guidance for Wisdom.

Review the actual changes in the PR and focus on issues that could affect correctness, reliability,
security, maintainability, observability, or production behaviour.

Do not manufacture findings. If no actionable issue exists, state that clearly.

**Audience:** this document is addressed to the reviewing agent producing a local PR review, and
applies in full whenever Claude is asked to review a PR itself. CodeRabbit's GitHub review may use a
different format; assess its findings against the Evidence Threshold and Scope and Noise sections
rather than assuming it follows the status and verdict format below. When Claude is instead
_assessing and fixing_ another reviewer's findings, the review status, per-finding tag, and verdict
formats do not apply to it, and neither does "Review only — do not push commits to the PR."

---

## Review Status

Every review must begin with one of the following statuses.

### 🟢 GREEN — READY

No actionable issues found.

The PR is safe to proceed from a code review perspective.

### 🟠 AMBER — CHANGES RECOMMENDED

No blocking issue was found, but worthwhile actionable improvements remain.

### 🔴 RED — CHANGES REQUIRED

A genuine correctness, security, reliability, or regression issue must be resolved before the PR is
ready.

The status is a summary of the review outcome, not a score. Do not invent findings simply to avoid a
GREEN review.

---

## Per-Finding Reporting Format

Every individual finding also gets its own tag, separate from the overall review status above:

- 🔴 **RED** — must be fixed before merge (blocking)
- 🟠 **AMBER** — worth fixing, not necessarily blocking
- 🟢 **GREEN** — something the PR gets right, or a minor/non-blocking observation worth noting

Only 🔴 RED and 🟠 AMBER findings are actionable. A 🟢 GREEN finding does not affect the overall review
status — a review can carry GREEN call-outs and still conclude an overall GREEN — READY status,
since GREEN findings are not actionable.

Report at most 5 🟠 AMBER findings per review; prefer fewer, high-confidence findings over an
exhaustive list.

For each 🔴/🟠 finding, give:

- exact `file:line`
- what is wrong
- why it matters
- the smallest correct fix
- whether this PR introduced it or it is pre-existing
- whether a regression test is required

Inspect the surrounding repository, not just the changed lines. Do not treat the PR description or a
passing test suite as proof of correctness.

End every review with exactly one verdict:

- ✅ **APPROVE** — safe to merge
- ⚠️ **APPROVE WITH MINOR CHANGES** — no blocking (RED) issue
- ❌ **CHANGES REQUIRED** — at least one RED (blocking) issue found

Review only — do not push commits to the PR.

---

## Evidence Threshold

Only raise a finding when the issue can be reasonably demonstrated from the changed code and
represents a realistic failure scenario, and is introduced or materially worsened by the PR. Avoid
speculation — point to the specific code path that produces the problem. A GREEN review is preferred
over a weak, speculative, or low-confidence finding.

---

## Worth Fixing

A test that forces a failure shows that a bug is possible, not that it is likely. Before fixing a
bug or proposing an issue for one, state:

- **Trigger:** what a real user would have to do or hit, and whether anyone has reported it.
- **Likelihood:** common, plausible, uncommon, or rare.
- **Harm:** for example a key leaked, a false approval, a lost finding, money overspent, or a
  nuisance.
- **Verdict:** fix, smallest fix only, or leave, weighing likelihood and harm against the fix's
  size. If the verdict on an issue the user asked for is to leave it, ask them before going further.

What happens next depends on where the bug came from:

- **Introduced or worsened by the PR:** fix it in the PR. If it is rare, low harm, and needs more
  than a few lines, it can be left with the reason stated. This exception applies wherever the
  instructions say to fix a review finding, including one that isn't a bug, such as a refactor.
- **Already there:** don't fix it in an unrelated PR. List it in the report to the user with the
  four points above, grouping bugs that share a cause, and let the user pick which become issues.
  Report serious harm straight away, with its likelihood. In a review, list these separately from
  the findings; they don't affect the status or verdict.

This does not excuse anything the CI or linter rules require, even
when the check itself passes.

---

## Trust Boundaries

Wisdom reads untrusted pull requests, holds provider keys, and writes to GitHub. Pay particular
attention to:

- Pull request content that could be executed, checked out, or used as configuration.
- Provider keys or GitHub tokens reaching the OCR process, logs, artifacts, or published text.
- The review step gaining write access, or the publish step gaining a provider key.
- `pull_request_target`, or any other route to secrets from a fork.
- Model or pull request text published without being neutralised (mentions, HTML, links).
- The publish step trusting anything in `result.json` that it could check itself.

---

## Findings and Verdicts

A wrong verdict is worse than no verdict. Pay particular attention to:

- A path that loses a finding silently, for example in deduplication, parsing, or error handling.
- Failed, partial, or unreadable reviewer output treated as a clean review.
- An incomplete review that could approve.
- A finding published as confirmed without being checked against the source.
- Reviewer names, or a count of them, given to the adjudicator, or repeated claims treated as votes.
  It sees repeated claims, because merging duplicates is its job.
- Reviewers seeing different commits, or each other's findings.
- Lost or wrong attribution of a finding to its reviewers.

---

## Cost and Reliability

- Model calls that bypass the gateway, its spending limit, or its call limit.
- Unbounded loops or retries.
- One reviewer's failure stopping the others.
- Recorded usage, cost, duration, or status that doesn't match what happened.

---

## CI, Release and Deployment

Review workflow and deployment changes for:

- Incorrect CI/CD behaviour.
- Excessive permissions.
- Missing permissions.
- Secret exposure.
- Unsafe dependency or action changes.
- OCR version or lockfile changes that bypass the exact pin.
- Release automation regressions.
- Configuration that could trigger unintended deployments.
- Changes that require operational action but do not make that requirement clear.

---

## Tests

Tests should provide meaningful confidence for the behaviour being changed.

Look for:

- Missing regression coverage for an important bug fix.
- Tests that pass without verifying the claimed behaviour.
- Tests that only verify implementation details where observable behaviour matters.
- Missing coverage for important error paths introduced by the change.

Do not request new tests for purely mechanical or low-risk changes where additional coverage
provides little value.

---

## Documentation

Flag documentation only when the PR introduces behaviour that makes existing documentation
inaccurate or misleading.

Pay particular attention to:

- Configuration.
- Defaults.
- Supported providers and models.
- Cost controls.
- The security model.
- Workflow permissions and secrets.
- Setup requirements.
- Operational procedures.

Do not request documentation updates purely because documentation could be expanded.

---

## Scope and Noise

Review the changes made by the PR, not the repository as a whole.

Do not:

- Report unrelated cleanup opportunities.
- Report issues already fully covered by automated tooling.
- Report hypothetical problems without a credible failure scenario.
- Duplicate findings.

Prefer a small number of high-confidence findings over a large number of speculative ones.

---

## When No Issues Are Found

A GREEN review is a valid outcome.

If no actionable issue exists, state that clearly rather than inventing minor concerns.
