"""A release has to update the version everywhere it is written."""

import tomllib
from pathlib import Path

import wisdom

ROOT = Path(__file__).parent.parent


def test_the_version_is_the_same_everywhere() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    locked = next(package for package in packages if package["name"] == project["name"])

    assert wisdom.__version__ == project["version"] == locked["version"]
