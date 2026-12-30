"""A release has to update the version everywhere it is written."""

import json
import tomllib
from pathlib import Path

import wisdom

ROOT = Path(__file__).parent.parent


def test_the_version_is_the_same_everywhere() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    locked = next(package for package in packages if package["name"] == project["name"])

    assert wisdom.__version__ == project["version"] == locked["version"]


def test_the_weekly_merge_looks_for_the_branch_that_release_please_uses() -> None:
    package = json.loads((ROOT / "release-please-config.json").read_text())["packages"]["."]
    merge = (ROOT / ".github/workflows/release-please-auto-merge.yml").read_text()

    # A package name, or a release type that finds one, adds it to the end of the branch's name.
    assert package["release-type"] == "simple"
    assert "package-name" not in package
    assert "--head release-please--branches--main " in merge
