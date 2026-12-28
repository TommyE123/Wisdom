"""The Dev Container's setup script, as far as it can be tested without a container."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / ".devcontainer" / "post-create.sh"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the script runs on Linux")


def trust(config: Path) -> str:
    """Run the step that trusts the folder, and return its warnings."""
    step = SCRIPT.read_text(encoding="utf-8").split("<<'PY'\n")[1].split("\nPY\n")[0]
    cmd = [sys.executable, "-I", "-", str(config), "/work"]
    done = subprocess.run(  # noqa: S603 - the repository's own script
        cmd, input=step, capture_output=True, text=True, check=True
    )
    return done.stderr


@pytest.mark.parametrize("before", [None, {"theme": "dark", "projects": {"/other": {}}}])
def test_the_folder_is_trusted_and_other_settings_are_kept(tmp_path, before):
    config = tmp_path / ".claude.json"
    if before:
        config.write_text(json.dumps(before), encoding="utf-8")
        config.chmod(0o644)
    assert trust(config) == ""
    after = json.loads(config.read_text(encoding="utf-8"))
    assert after["projects"].pop("/work") == {"hasTrustDialogAccepted": True}
    assert after == (before or {"projects": {}})
    assert config.stat().st_mode & 0o777 == 0o600
    assert list(tmp_path.iterdir()) == [config]


@pytest.mark.parametrize("damaged", ["", '{"theme": "da', "[]", '{"projects": []}'])
def test_settings_that_cannot_be_read_are_left_alone(tmp_path, damaged):
    config = tmp_path / ".claude.json"
    config.write_text(damaged, encoding="utf-8")
    assert "warning: left" in trust(config)
    assert config.read_text(encoding="utf-8") == damaged
