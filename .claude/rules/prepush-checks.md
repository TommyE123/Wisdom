# Pre-push checks

Targeted checks around a push, so that CI doesn't find what you could have found locally.
`.claude/rules/testing.md` says how much to run.

## 1. Sync first

Before the first push of a session, and after any pause, run `git fetch origin <branch>` if the branch
already exists on the remote. If the remote has commits you don't have, merge them with
`git merge origin/<branch>`, not a rebase. This is separate from merging `origin/main`, which
`.claude/rules/branch-currency.md` covers.

## 2. Lint the file types you changed

`.linter-rules/.mega-linter.yml` lists the linters, and most configs are in `.linter-rules/`. Run every
linter for each file type you changed. If you changed a linter's config, run that linter on the files
it affects. Only comment-only edits are exempt, as `.claude/rules/testing.md` defines them.

- **Markdown:** markdownlint, which limits lines to 100 characters (`MD013`), and
  `npx markdown-table-formatter --check <file>`. A table can pass the first and fail the second.
- **Python:** pyright, including on files that use the code you changed, and ruff on the files you
  changed only (unless you changed its config), with `--config .linter-rules/.ruff.toml`. Without
  that option ruff uses its defaults and reformats unrelated code.
- **Static analysis:** what the repository's rules flag in the code you touched, such as Semgrep's on
  logging calls.

## 3. Tests

Run `uv run pytest <path>` and `uv run mypy`. Test new branches, including failure paths. When
behaviour changes, check that existing tests still reach the paths they were written for: a test can
keep passing without exercising its error path.

## 4. The OCR contract

After changing `engine/`, how Wisdom runs OCR or how it reads OCR's output, install the pinned binary
with `npm ci --ignore-scripts --prefix engine` and run the integration tests. If they can't run, say
so, and don't report the contract as verified.

## 5. Docs, searched by concept

When behaviour changes, search `docs/` and the README for the concept (for example "spending limit"),
not only the phrases you expect. Update any statement the change makes false.

## 6. PR descriptions

State only what is true when you write it, and update the description when the work changes, including
figures such as the number of tests. Don't describe a check you have replaced, and don't promise to
report results later.
