# Upgrading OpenCodeReview

Wisdom depends on OpenCodeReview's flags, its output format and the names of the tools it offers to
models. Any release can change those, so the engine is pinned to one exact version in
`engine/package.json`, with hashes in `engine/package-lock.json`. Wisdom refuses to run if the
installed binary reports another version.

Renovate opens a pull request of its own for each new version, once it is seven days old. It is never
merged automatically.

## Before merging one

1. Read the [release notes](https://github.com/alibaba/open-code-review/releases). Look for changes
   to the `review` command, the JSON output, file selection, rule files and self-updating.
2. Check that the **Unit Tests** workflow is green. Its integration tests run the new binary against
   simulated models, and break if the flags, the output or the tool names changed.
3. Consider one real review with a small spending cap. The tests can't tell whether new prompts find
   more bugs or fewer, or cost more.

## By hand

```bash
npm install --prefix engine --ignore-scripts --save-exact @alibaba-group/open-code-review@X.Y.Z
uv run pytest tests/integration
```

Commit both files in `engine/`.

If a test fails, the code to change is nearly always `src/wisdom/engine.py`: everything Wisdom knows
about the engine's command line and output is there. `docs/architecture.md` names the version in which
some behaviour was observed. If the new version behaves differently, update it.

## Going back

Revert the pull request. Results from different versions can be compared, because every result records
the engine version.
