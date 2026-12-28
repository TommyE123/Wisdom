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

## Format

Begin with one status for the whole review. It summarises the outcome and is not a score:

- 🟢 **GREEN — READY:** no actionable issues found.
- 🟠 **AMBER — CHANGES RECOMMENDED:** nothing blocks, but worthwhile improvements remain.
- 🔴 **RED — CHANGES REQUIRED:** a genuine correctness, security, reliability or regression issue
  must be resolved first.

Tag each finding too: 🔴 must be fixed before merge, 🟠 worth fixing, or 🟢 something the PR gets
right or a minor observation. Green findings aren't actionable and don't change the status. Report
at most 5 🟠 findings, and prefer fewer that you are sure of.

For each 🔴 or 🟠 finding, give:

- exact `file:line`
- what is wrong
- why it matters
- the smallest correct fix
- whether this PR introduced it or it is pre-existing
- whether a regression test is required

Inspect the surrounding repository, not just the changed lines. Do not treat the PR description or a
passing test suite as proof of correctness.

End with exactly one verdict:

- ✅ **APPROVE** — safe to merge
- ⚠️ **APPROVE WITH MINOR CHANGES** — no blocking (RED) issue
- ❌ **CHANGES REQUIRED** — at least one RED (blocking) issue found

Review only — do not push commits to the PR.

## Evidence Threshold

Only raise a finding when the issue can be reasonably demonstrated from the changed code and
represents a realistic failure scenario, and is introduced or materially worsened by the PR. Avoid
speculation — point to the specific code path that produces the problem. A GREEN review is preferred
over a weak, speculative, or low-confidence finding.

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

## Trust Boundaries

Wisdom reads untrusted pull requests, holds provider keys, and writes to GitHub. Pay particular
attention to:

- Pull request content that could be executed, checked out, or used as configuration.
- Provider keys or GitHub tokens reaching the OCR process, logs, artifacts, or published text.
- The review step gaining write access, or the publish step gaining a provider key.
- `pull_request_target`, or any other route to secrets from a fork.
- Model or pull request text published without being neutralised (mentions, HTML, links).
- The publish step trusting anything in `result.json` that it could check itself.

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

## Cost and Reliability

- Model calls that bypass the gateway, its spending limit, or its call limit.
- Unbounded loops or retries.
- One reviewer's failure stopping the others.
- Recorded usage, cost, duration, or status that doesn't match what happened.

## CI

- Incorrect behaviour, missing or excessive permissions, or exposed secrets.
- Unsafe dependency or action changes.
- OCR version or lockfile changes that bypass the exact pin.
- Configuration that could trigger an unintended deployment.
- A change that needs whoever deploys or runs it to do something but doesn't say so.

## Tests

- Missing regression coverage for an important bug fix, or for an important new error path.
- Tests that pass without verifying the claimed behaviour, or that check implementation details
  where observable behaviour matters.

Do not request tests for mechanical or low-risk changes where they add little.

## Documentation

Flag documentation only when the PR makes it inaccurate or misleading, above all about configuration
and defaults, providers and models, cost controls, the security model, workflow permissions and
secrets, or setup. Do not ask for more documentation merely because there could be more.

## Scope and Noise

Review the changes made by the PR, not the repository as a whole.

Do not:

- Report unrelated cleanup opportunities.
- Report issues already fully covered by automated tooling.
- Report hypothetical problems without a credible failure scenario.
- Duplicate findings.

Prefer a small number of high-confidence findings over a large number of speculative ones.
