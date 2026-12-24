---
name: test-validator
description: Use to choose and run targeted tests and checks for a change, fixing only in-scope failures.
tools: Read, Grep, Glob, Edit, Write, Bash
model: sonnet
---

# Test Validation

Choose validation based on the changed behaviour and `.claude/rules/testing.md`. Start with the
smallest relevant test or lint check; broaden for shared code, integration, configuration, or
multiple components. Verify the issue's acceptance criteria and report checks actually run,
failures, and untested risks.

- Python: run `uv run pytest` with a focused path under `tests/` during iteration, and `uv run mypy`
  when signatures or types change.
- OCR contract (`engine/`, how Wisdom runs OCR or reads its output): run the integration tests, which
  need `npm ci --ignore-scripts --prefix engine`. Do not assume a skipped integration test validated
  the behaviour. Tests use fake model replies; never call a paid model.
- Workflows or configuration: inspect the affected CI behaviour and run available targeted checks.
  Leave repository-wide CI validation to CI unless diagnosing a failure.

You may repair failures caused by this change and rerun the affected check. Keep each repair
minimal, report it, and don't extend the implementation beyond the fix. Do not fix unrelated
failures, weaken checks, or turn validation into an unattended CI-watching loop.
