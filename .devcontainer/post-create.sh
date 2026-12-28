#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

uv sync --locked
npm ci --ignore-scripts --no-audit --prefix engine
