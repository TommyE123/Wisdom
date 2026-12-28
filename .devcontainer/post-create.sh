#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

uv sync --locked
npm ci --ignore-scripts --no-audit --prefix engine

# Trust this folder for Claude Code, so it doesn't ask in a new container.
python3 -I - "$CLAUDE_CONFIG_DIR/.claude.json" "$PWD" <<'PY'
import json
import os
import sys

path, folder = sys.argv[1:]
try:
    with open(path, encoding="utf-8") as file:
        config = json.load(file)
except FileNotFoundError:
    config = {}
config.setdefault("projects", {}).setdefault(folder, {})["hasTrustDialogAccepted"] = True
flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
with open(os.open(path, flags, 0o600), "w", encoding="utf-8") as file:
    json.dump(config, file, indent=2)
PY
