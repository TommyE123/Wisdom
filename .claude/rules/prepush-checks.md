# Pre-push checks

Checks to run around a push, so CI doesn't find what you could have found locally. They are
targeted: follow `.claude/rules/testing.md` and don't reproduce the whole CI pipeline locally. CI
remains authoritative.

## 1. Sync first

Run `git fetch origin <branch>` before the first push of a session and after any pause, when the
branch already exists on the remote. A brand-new branch has nothing to fetch (the fetch fails with
"couldn't find remote ref"), so go straight to the push. If the remote branch has commits you don't
have, merge them with `git merge origin/<branch>` (merge, not rebase, as in
`.claude/rules/branch-currency.md`). This is separate from merging `origin/main`, which only happens
when `branch-currency.md` says it matters.

## 2. Lint the file types you changed

`.linter-rules/.mega-linter.yml` lists which linters run, and most configs are in `.linter-rules/`.
Run the linters for each file type you changed, not just one. Skip this for comment-only edits, as
`.claude/rules/testing.md` allows. Prose-only Markdown edits are not exempt, because `MD013` limits
lines to 100 characters. For example, Markdown has more than one linter, and a table can pass
markdownlint and still fail the table formatter, so also run
`npx markdown-table-formatter --check <file>` on the files you changed. Also check what the repo's static
analysis flags in the code you touched, such as Semgrep rules on logging calls. For Python, run
pyright as well as ruff, and run ruff with `--config .linter-rules/.ruff.toml` on the files you
changed only, because the config isn't in the root, so the default settings reformat unrelated
code, and repo-wide runs report or fix findings the PR didn't introduce.

## 3. Tests

```bash
uv run pytest <path>
uv run mypy
```

When you add or change Python code, test the new branches, including failure paths. When behaviour
changes, check that the existing tests still reach the paths they were written for, since a test can
keep passing and no longer exercise its error path.

## 4. The OCR contract

After changing `engine/`, how Wisdom runs OCR, or how it reads OCR's output, install the pinned binary
with `npm ci --ignore-scripts --prefix engine` and run the integration tests. If they can't run, say
so; don't report the contract as verified.

## 5. Docs, searched by concept

When behaviour changes, search `docs/` and the README for the concept (for example
"spending limit"), not only the phrases you expect. Update any statement the change makes false.

## 6. PR descriptions

State only what is true when you write it, and update the description when the work changes,
including figures such as the number of tests. Don't describe a check you have replaced, and don't
promise to report results later.
