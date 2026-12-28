"""Renovate moves every place that sets the Python version together. This fails if one is missed."""

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent

PLACES = {
    "pyproject.toml": r'^requires-python = "==([\d.]+)\.\*"$',
    "uv.lock": r'^requires-python = "==([\d.]+)\.\*"$',
    "pyrightconfig.json": r'"pythonVersion": "([\d.]+)"',
    ".linter-rules/.ruff.toml": r'^target-version = "py(\d+)"$',
    ".sonarcloud.properties": r"^sonar\.python\.version=([\d.]+)$",
    ".devcontainer/Dockerfile": r"^FROM mcr\.microsoft\.com/devcontainers/python:([\d.]+)-",
}


def test_every_place_sets_the_same_python_version():
    found = {
        path: re.findall(pattern, (ROOT / path).read_text(encoding="utf-8"), re.MULTILINE)
        for path, pattern in PLACES.items()
    }
    assert all(len(versions) == 1 for versions in found.values()), found
    # Ruff writes 3.15 as py315.
    assert len({versions[0].replace(".", "") for versions in found.values()}) == 1, found
