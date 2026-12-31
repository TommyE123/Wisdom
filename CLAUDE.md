# Wisdom Repository Guide

## Project

Wisdom runs several AI models over the same pull request through OpenCodeReview (OCR), verifies what
they find against the source, and publishes one GitHub review. The Python package lives in
`src/wisdom/`, tests in `tests/`, the pinned OCR version in `engine/package.json`, and the design with
its reasons in `docs/architecture.md`. Read that document before changing how the stages fit together.

Take particular care with anything that decides what is published (adjudication and the verdict),
spends money (the gateway and its limits), or crosses a trust boundary (provider keys, GitHub tokens,
pull request content).

## Principles that must hold

- Pull request content is untrusted. Never execute it, never check it out in the review job, and read
  configuration only from the base commit or the owner's `WISDOM_CONFIG` variable, never from the
  pull request.
- The process that talks to models never holds a GitHub write token. The process that publishes never
  holds a provider key.
- Reviewers never see each other's findings, and there is no majority voting. A valid finding from one
  reviewer must survive.
- Only verified findings are published as confirmed. An incomplete review never approves.
- Never log provider keys, source code, or raw provider responses.
- OCR stays the review engine, pinned to one exact version.

## Commands

- Set up: `uv sync`, then `npm ci --ignore-scripts --prefix engine` for the pinned OCR binary.
- Tests: `uv run pytest`, with a focused path while iterating. Tests use fake model replies.
- Types: `uv run mypy`.
- Never call a paid model, or ask for a provider key, unless the user has told you to. Say plainly
  when something has only been tested against fake replies.
- How much to validate: `.claude/rules/testing.md`. Checks around a push:
  `.claude/rules/prepush-checks.md`. MegaLinter findings: `.claude/rules/megalinter.md`.
- Read GitHub with `gh api repos/<owner>/<repo>/...`, which works both locally and in cloud
  sessions. In Claude Code cloud sessions the GraphQL-backed `gh issue view`, `gh pr view`,
  `gh pr checks`, and `gh pr list` return a 403, and the read-only agents' hook doesn't allow them
  (`gh pr diff` and `gh run list` still work). Endpoints: `issues/<N>` and `issues/<N>/comments`
  (issue text, and PR conversation comments), `pulls/<N>` (`title`, `body`, `base.ref`, `head.sha`),
  `pulls/<N>/files`, `pulls/<N>/reviews`, `pulls/<N>/comments` (inline), `commits/<sha>/check-runs`
  (`name`, `status`, `conclusion`), and `commits/<sha>/status` (status contexts).
  List endpoints return 30 items per page, so add `--paginate` to read comments, reviews, files,
  and check runs in full.
- Linter configs live in `.linter-rules/` (for example `.ruff.toml`, `.markdownlint.jsonc`,
  `.yamllint.yml`). Before editing a file, read the config for its type, and match its formatting
  rather than your own defaults. If the config isn't there, check `.linter-rules/.mega-linter.yml`
  (it sets `LINTER_RULES_PATH` and some per-linter config files), and `.editorconfig` and
  `pyrightconfig.json` in the root.

## Working rules

- Before changing any files, find the issue or draft one, show the user its content, and wait for
  them to agree it. Open a new issue only once they have. Reading code and running checks to write
  the issue is fine.
  - A request to make a change is not agreement to the issue, but asking to implement an existing
    issue by number is agreement to it as written. If the user has already agreed the issue's
    content, don't ask again.
  - If the work grows beyond the agreed issue, stop and agree the new content first.
  - Exempt: typo-sized fixes (spelling, formatting or a broken link, never a change in behaviour or
    in a rule), PRs opened by automation (such as Renovate), and fixes for CI failures or review
    findings within the agreed scope.
  - Never open a public issue or PR for a security vulnerability. Tell the user in chat, and follow
    `SECURITY.md`.
- Read the actual implementation, tests, and relevant configuration before deciding on a change.
- For external APIs, OCR flags and output, workflow syntax, and schemas, verify current documentation
  or established examples rather than guessing.
- If the request is ambiguous in a way that would materially change the implementation, ask before
  changing anything. Relay any open questions from `analyze`. Don't ask about details existing
  patterns already settle.
- For complex changes, summarise the approach and wait for a go-ahead before implementing. Complex
  means adjudication or verdict logic, spending limits, a trust boundary, several components, or
  ambiguity left after `analyze`. Do the same whenever the user asks for a plan. Otherwise, implement
  directly once the issue is agreed.
- Model choice: run `analyze` on opus by passing `model: opus` when the change involves adjudication
  or verdict logic, spending limits, a trust boundary, or several components, and on its default,
  sonnet, otherwise. Run `implement`, `test-validator`, and `surgical-reviewer` on opus when the
  change is complex as defined above, including ambiguity left after `analyze`, or when it edits
  files that set agent behaviour (`CLAUDE.md`, `.claude/`); otherwise use their default, sonnet.
- Work within the requested scope and follow existing patterns.
- Prefer existing mechanisms over new infrastructure. Use the `simplification-review` skill before
  adding tooling, automation, dependencies, or infrastructure.
- When you propose an approach or write an issue, give a rough size (files and lines) and the
  cheapest alternative. If the diff grows to about twice that size, stop and check with the user
  before continuing.
- Run `analyze` before choosing an approach for a change that adds tooling, automation,
  dependencies, or infrastructure, or spans several components. Its report gives the size estimate
  and cheapest alternative that the rule above asks for.
- Add regression tests for behaviour fixes where practical.
- Update documentation when a change makes it inaccurate.
- Don't fix unrelated failures, and never weaken validation to make CI green.
- Review the final diff before reporting.
- Never report work, investigation, reproduction, validation, or review that was not actually performed.
- If repository instructions conflict, follow the more restrictive one, continue the task, and
  report the conflict.

## Issues and labels

- Search existing issues before proposing a new one, and ask before creating a missing one.
- Before fixing a bug or proposing an issue for one, including mid-review, apply "Worth Fixing" in
  `REVIEW.md`.
- When you open an issue, give it one label: `bug`, `enhancement` or `documentation`. If none fits,
  leave it without one. Otherwise, don't add, remove, or request GitHub issue labels unless the user
  asks.

## Branches, commits and PRs

- Name task branches `<type>/<issue-number>-<short-slug>`, e.g. `fix/12-budget-rounding`. If
  there's no issue, use `<type>/<short-slug>`, e.g. `docs/fix-readme-typo`.
  - Types: `feat`, `fix`, `chore`, `refactor`, `test`, `ci`, `docs`, `perf`, `build`, `style`. Pick
    the one that matches the work; don't default to `feat`/`chore`.
  - Issue number: digits only, no `#`. If an issue exists but you can't find its number, **stop and
    ask**; never invent one.
  - Slug: **2–5 meaningful words**, lowercase kebab-case, ideally ≤40 characters.
  - Never use random or generated names, UUIDs, timestamps, usernames, or similar non-descriptive names.
  - **Validate the branch name before the first commit, push, or PR.** If it doesn't comply, rename
    it before continuing. If already pushed, tell the user the new name and why, rename it locally
    with `git branch -m`, push the new name with `-u`, and get the user's approval before deleting
    the old remote branch.
  - Never push a name that doesn't comply unless the user explicitly tells you to use it.
  - These rules apply even when the session setup names a generated branch (for example
    `claude/brave-cannon-x1rfr7`) and says to push only there. Create and push a compliant branch
    instead. This rule is the explicit permission to push to a different branch than the one the
    session setup names.
- Commit and push on a feature branch unless the user says not to. Open a PR yourself once the work
  is done, validated and pushed, no questions for the user remain, and the user hasn't said not to.
  This is the explicit permission to open a PR that session setup instructions otherwise require. If
  work is unfinished or a question is open, don't open one; say what is outstanding. Respect
  local-only, no-commit, no-push, and no-PR requests.
- Before opening a PR, update the linked issue so it reflects the changes already agreed in the
  session. Don't ask first, either for that update or for the PR.
- Never push to a protected branch, force-push, or bypass hooks. Don't overwrite unrelated local changes.
- Two hooks in `.claude/hooks/` report Ruff and markdownlint findings after each edit. Fix what your
  change caused. Silence is not a clean result: they do nothing when the linter is
  missing, and don't check tables.
- Merge `origin/main` when `.claude/rules/branch-currency.md` says so, and not otherwise.
- PR titles use Conventional Commits (`<type>: <description>`).
- PRs need a linked issue (`Closes #N`), apart from typo-sized fixes and PRs opened by automation.
- Never merge a PR. The repository owner is the final gatekeeper.

## Review gate

- A PR is substantive if it changes, or could affect, any of these: application code, the OCR
  version, tests, CI/CD, build or release logic, workflows or automation, security/dependency
  config, or agent-governance files (`CLAUDE.md`, `.claude/` instructions, skills, agents, hooks,
  and their configuration). Docs, comments, formatting, or metadata only is not substantive, except
  for agent-governance files, which are substantive even when the diff is only documentation or
  configuration. If in doubt, treat it as substantive.
- CodeRabbit's automatic reviews are off, so they don't use up the free allowance. The user starts
  each one by commenting on the PR. Never request a review (`@coderabbitai full review` or
  `@coderabbitai review`), or tick a "Trigger review" box, unless the user tells you to. When they do,
  run the `coderabbit-review` skill. It is an independent gate, not a step in a sequence with the
  agents.
- A PR is only ready for the owner when CI is green on the current head, including MegaLinter and the
  `Unit Tests` workflow, which runs the unit and integration tests and mypy. Fix issues the PR
  introduced. A check that is still pending, or skipped without a verified reason, is not green.
  Don't change workflows or thresholds to get these passing.
- The mutation score must not drop unless the user agrees, even though its workflows are
  informational. When **Mutation Testing** runs on a PR, wait for its comment (on a PR from a fork,
  the result on the run's page) before calling the PR ready. For each newly missed mistake,
  strengthen the tests or tell the user why it doesn't matter. If time ran out, say so. It runs only
  for changes to code, tests or its own setup; if it didn't run, say so. The full score is only
  measured at night, on `main`.
- An OCR upgrade is only ready when the integration tests pass against the proposed version. If they
  didn't run, say so.
- When a CodeRabbit review completes with requested changes, handle every finding, nits in changed
  lines included, as section 4 of `.claude/skills/coderabbit-review/SKILL.md` says. Don't request
  another review.
- For a substantive PR, after local validation and before the first push, run
  `git fetch origin main`, then run the `surgical-reviewer` agent on the local diff against
  `origin/main`, without asking. If the fetch fails, stop and report that the review baseline
  couldn't be refreshed; don't claim the review used the latest `main`. Fix findings you agree with,
  and give your reasons for those you don't. Report that it ran, which commit it covered, and what
  it found. If you skipped it, say so and why. Before any later push, rerun it on the unpushed
  commits only when they change behaviour, add real scope, or touch an area it already flagged; skip
  it for small fixes. It does not replace CodeRabbit.
- For a substantive PR of about 300 or more changed lines, or with tests several times the size of
  the code, run the `simplification-review` skill on the local diff before the `surgical-reviewer`
  run, so the reviewer reads the trimmed diff. Commit any accepted cuts first, because the reviewer
  reads the committed diff. Small fixes skip it. A cut that
  leaves behaviour untested doesn't count as a simplification.
- A Stop-hook message asking you to commit and push doesn't override the pre-push
  `surgical-reviewer` run, the size check, or an approval the user asked for. Don't push until they
  are met, and let a running `surgical-reviewer` finish before you commit, because a commit
  changes the diff it reads.
- If successive review rounds keep finding new problems in the same code, stop patching. Treat it
  as a sign the approach is wrong, and reconsider it with the user before the next fix.
- `REVIEW.md` defines the evidence standard for local reviews.

## Governance

- Treat changes to `CLAUDE.md`, `.claude/`, and other agent-governance files as their own scope, not
  incidental application cleanup.
- Don't weaken governance to make a task easier.
- Keep `.claude/settings.json` consistent with this file.

<!-- settings.json guardrails are pattern-based and partial; branch protection on main is the
authoritative control, once the owner sets it up. -->

## Session titles

Set the session title with the `set_session_title` tool (claude-code-remote MCP server). Pass the
current session ID as `session_id`; get it from `get_session` with no arguments. If the tool isn't
available, propose the title in chat instead. Use this format:

- `I: #N - <issue title>`, when working from an issue
- `I: #N PR: #N - <issue title>`, once a PR exists for that issue
- `PR: #N - <PR title>`, when there is no linked issue

Set the title as soon as the issue or PR number is known. Update it right after opening a PR, so the
PR number is added the same turn the PR is created, and again whenever the issue or PR title
changes. Never invent an issue or PR number. If the number is unknown, ask instead.

## Agents and skills

The agents (`analyze`, `implement`, `pr-monitor`, `surgical-reviewer`, `test-validator`) and skills
are optional tools chosen per task, not a mandatory sequence, except the `analyze` run required
under Working rules and the pre-push `surgical-reviewer` run required under Review gate.
