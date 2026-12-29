"""The scripts and workflow that keep the mutation score up to date.

If it isn't certain that a pull request only updates the score, every check must run. A damaged score
file must never pass. The real scripts run here, with only `gh` replaced.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
BADGE = ".github/badges/mutation.json"
UPDATER = (ROOT / ".github/workflows/update-mutation-results.yml").read_text(encoding="utf-8")

needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")

# Applies the script's own --jq filter to a saved reply.
GH = """#!/usr/bin/env bash
[ -z "${FAIL:-}" ] || exit 1
while [ "$1" != --jq ]; do shift; done
jq -r "$2" "$REPLY_FILE"
"""


def run(script, *args, env=None):
    return subprocess.run(  # noqa: S603 - the repository's own scripts
        [ROOT / ".github/scripts" / script, *args], env=env, capture_output=True, check=False
    ).returncode


def detect(tmp_path, files, event="pull_request", fail=""):
    gh = tmp_path / "gh"
    gh.write_text(GH)
    gh.chmod(0o755)
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps(files))
    output = tmp_path / "output"
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "EVENT_NAME": event,
        "PR": "1",
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_OUTPUT": str(output),
        "REPLY_FILE": str(reply),
        "FAIL": fail,
    }
    assert run("badge-only.sh", env=env) == 0
    return output.read_text().strip()


@needs_jq
def test_a_score_update_is_recognised(tmp_path):
    assert detect(tmp_path, [{"filename": BADGE}]) == "badge-only=true"


@needs_jq
@pytest.mark.parametrize(
    ("files", "options"),
    [
        ([], {}),
        ([{"filename": "src/wisdom/cli.py"}], {}),
        ([{"filename": BADGE}, {"filename": "src/wisdom/cli.py"}], {}),
        ([{"filename": BADGE + ".bak"}], {}),
        ([{"filename": BADGE + "\n"}], {}),
        ([{"filename": BADGE, "previous_filename": "src/wisdom/cli.py"}], {}),
        ([{"filename": BADGE}], {"event": "push"}),
        ([{"filename": BADGE}], {"fail": "1"}),
    ],
    ids=[
        "empty",
        "code",
        "score-and-code",
        "similar-name",
        "newline",
        "renamed",
        "push",
        "api-failure",
    ],
)
def test_anything_else_gets_every_check(tmp_path, files, options):
    assert detect(tmp_path, files, **options) == "badge-only=false"


@needs_jq
@pytest.mark.parametrize(
    "change",
    [
        {"schemaVersion": 2},
        {"label": ""},
        {"message": "66%"},
        {"message": "100.1%"},
        {"message": None},
        {"color": "red"},
    ],
)
def test_a_damaged_score_is_refused(tmp_path, change):
    good = {"schemaVersion": 1, "label": "Mutation", "message": "66.0%", "color": "#adff00"}
    badge = tmp_path / "mutation.json"
    badge.write_text(json.dumps(good))
    assert run("validate-badge.sh", badge) == 0
    badge.write_text(json.dumps(good | change))
    assert run("validate-badge.sh", badge) != 0
    badge.write_text(json.dumps(good)[:-1])
    assert run("validate-badge.sh", badge) != 0


def test_only_the_steps_that_open_and_merge_the_update_get_the_token():
    steps = re.split(r"\n(?=      - )", UPDATER)
    holders = [step for step in steps if "BADGE_PUSH_TOKEN }}" in step]
    assert [re.findall(r"name: (.+)", step)[0] for step in holders] == [
        "Create or update the pull request",
        "Enable auto-merge",
    ]
    assert "add-paths: .github/badges/mutation.json\n" in holders[0]
    assert '[ "$files" = "$BADGE_FILE" ] || {' in holders[1]
    assert '--match-head-commit "$SHA"' in holders[1]


def test_the_update_does_not_start_itself_again():
    assert '    paths-ignore:\n      - ".github/badges/mutation.json"\n' in UPDATER
