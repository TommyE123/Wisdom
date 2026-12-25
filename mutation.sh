#!/usr/bin/env bash
# Run mutation testing from a clean state (see docs/mutation-testing.md).
#
# Usage:
#   ./mutation.sh                         full run
#   UPDATE_MUTATION_BADGE=1 ./mutation.sh full run that also rewrites .github/badges/mutation.json
#   ./mutation.sh "wisdom.pipeline*"      focused run on some mutants
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

# Mutmut keeps old verdicts when only the tests change, so never reuse them.
rm -rf mutants
uv run --locked --group mutation mutmut run "$@"
# Hide what a focused run didn't select; grep exits 1 when nothing is left.
results=$(uv run --locked --group mutation mutmut results)
grep -v ': not checked$' <<< "$results" || true

# A focused run scores only part of the code, so only a full run may update the badge.
if [[ "$#" -eq 0 && "${UPDATE_MUTATION_BADGE:-}" == "1" ]]; then
  # An interrupted run ends normally too, and its score would be too low.
  if grep -q ': not checked$' <<< "$results"; then
    echo "The run did not finish; the badge is unchanged." >&2
    exit 1
  fi
  uv run --locked --group mutation mutmut export-cicd-stats
  uv run --locked --group mutation mutmut badge --label Mutation --output mutants/mutation-badge.json
  mkdir -p .github/badges
  python3 -m json.tool --indent 2 mutants/mutation-badge.json .github/badges/mutation.json
fi
