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
    try:
        with open(path, encoding="utf-8") as file:
            config = json.load(file)
    except FileNotFoundError:
        config = {}
    config.setdefault("projects", {}).setdefault(folder, {})["hasTrustDialogAccepted"] = True
except (OSError, ValueError, AttributeError, TypeError) as exc:
    print(f"warning: left {path} alone, so Claude Code may ask to trust this folder: {exc}", file=sys.stderr)
    sys.exit(0)
# Replaced in one step, so an interrupted write can't damage the settings.
flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
with open(os.open(f"{path}.tmp", flags, 0o600), "w", encoding="utf-8") as file:
    json.dump(config, file, indent=2)
os.replace(f"{path}.tmp", path)
PY
