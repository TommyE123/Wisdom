#!/usr/bin/env bash
# Run mutation testing from a clean state (see docs/mutation-testing.md).
#
# Usage:
#   ./mutation.sh                         full run
#   ./mutation.sh "wisdom.pipeline*"      focused run on some mutants
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

# Some mutants loop forever and fill the memory, which has killed GitHub's machine. This limits each
# process to 3 GB. macOS has no such limit.
ulimit -v $((3 * 1024 * 1024)) 2>/dev/null || true

# If the machine dies anyway, the log shows whether it ran out of memory.
if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
  vmstat --timestamp --unit M 30 &
  trap 'kill "$!" 2>/dev/null || true' EXIT
fi

mutmut() { uv run --locked --group mutation mutmut "$@"; }

# Mutmut keeps old verdicts when only the tests change, so never reuse them.
rm -rf mutants
mutmut run "$@"
# Hide what a focused run didn't select.
mutmut results | sed '/: not checked$/d'
