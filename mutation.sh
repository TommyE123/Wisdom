#!/usr/bin/env bash
# Run mutation testing from a clean state (see docs/mutation-testing.md).
#
# Usage:
#   ./mutation.sh                         full run
#   ./mutation.sh "wisdom.pipeline*"      focused run on some mutants
#   UPDATE_MUTATION_BADGE=1 ./mutation.sh full run that also rewrites .github/badges/mutation.json
#                                         (update-mutation-results.yml does this)
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

mutmut() { uv run --locked --group mutation mutmut "$@"; }

# Mutmut keeps old verdicts when only the tests change, so never reuse them.
rm -rf mutants
mutmut run "$@"
# Hide what a focused run didn't select; grep exits 1 when nothing is left.
mutmut results | grep -v ': not checked$' || true

# A focused run scores only part of the code, so only a full run may update the badge.
if [[ "$#" -eq 0 && "${UPDATE_MUTATION_BADGE:-}" == "1" ]]; then
  mutmut export-cicd-stats
  mutmut badge --label Mutation --output mutants/mutation-badge.json
  mkdir -p .github/badges
  python3 -m json.tool --indent 2 mutants/mutation-badge.json .github/badges/mutation.json
fi
