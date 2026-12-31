"""The workflow that labels new issues."""

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).parent.parent
WORKFLOW = (ROOT / ".github/workflows/label-issues.yml").read_text(encoding="utf-8")
CHOOSE, LABEL = WORKFLOW.split("\n  label:\n")
LABELS = json.loads((ROOT / ".github/labels.json").read_text(encoding="utf-8"))

# Each writes down how it was called. `gh` prints ISSUES, and `curl` answers with ANSWER, with
# nothing if that is empty, or fails for an issue that says so.
FAKE_GH = """\
import json, os, sys
with open("gh.jsonl", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
print(os.environ.get("ISSUES", ""))
"""
FAKE_CURL = """\
import json, os, sys
request = json.load(sys.stdin)
with open("curl.jsonl", "a") as log:
    log.write(json.dumps(request) + "\\n")
if "unanswerable" in request["input"]:
    sys.exit(22)
if not os.environ["ANSWER"]:
    sys.exit()
content = [{"type": "text", "text": os.environ["ANSWER"]}]
steps = [{"type": "thought"}, {"type": "model_output", "content": content}]
print(json.dumps({"status": "completed", "steps": steps}))
"""


def _run(step: str, folder: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """Run a step's own script, with a fake `gh` and `curl`."""
    for name, code in (("gh", FAKE_GH), ("curl", FAKE_CURL)):
        (folder / name).write_text(f"#!{sys.executable}\n{code}", encoding="utf-8")
        (folder / name).chmod(0o755)
    (folder / ".github").mkdir(exist_ok=True)
    (folder / ".github/labels.json").write_text(json.dumps(LABELS), encoding="utf-8")
    script = textwrap.dedent(re.split(r"\n\n(?= {6}[#-]|  \w)", step.split("run: |\n")[1])[0])
    return subprocess.run(  # noqa: S603
        ["bash", "-eo", "pipefail", "-c", script],  # noqa: S607
        cwd=folder,
        env={
            "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_REPOSITORY": "o/r",
            "GH_REPO": "o/r",
            "GITHUB_OUTPUT": str(folder / "output"),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )


def _lines(path: Path) -> list[Any]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _issue(number: int, *labels: str, login: str = "someone", **more: Any) -> dict[str, Any]:
    names = [{"name": name} for name in labels]
    return {
        "number": number,
        "title": "T",
        "body": None,
        "labels": names,
        "user": {"login": login},
        **more,
    }


def _read(folder: Path, issue: str, answer: Any) -> list[int]:
    step = CHOOSE.split("- name: Read the issues")[1]
    _run(step, folder, ISSUE=issue, ISSUES=json.dumps(answer)).check_returncode()
    return [found["number"] for found in _lines(folder / "issues.jsonl")]


def test_the_key_and_write_access_are_in_different_jobs():
    assert WORKFLOW.count("secrets.") == CHOOSE.count("secrets.GEMINI_API_KEY }}") == 1
    assert re.findall(r"^ +([\w-]+): write", CHOOSE, re.MULTILINE) == []
    assert re.findall(r"^ +([\w-]+): write", LABEL, re.MULTILINE) == ["issues"]


def test_one_issue_is_read_even_if_it_has_labels(tmp_path: Path):
    assert _read(tmp_path, "7", _issue(7, "kind:bug")) == [7]
    assert _lines(tmp_path / "gh.jsonl") == [["api", "repos/o/r/issues/7"]]


def test_without_a_number_only_unlabelled_issues_are_read(tmp_path: Path):
    pages = [
        [_issue(1), _issue(2, "kind:bug"), _issue(3, "status:needs-triage")],
        [_issue(4, "help wanted"), _issue(5, pull_request={}), _issue(6, login="renovate[bot]")],
    ]
    assert _read(tmp_path, "", pages) == [1, 4]


def test_an_issue_that_fails_does_not_stop_the_others(tmp_path: Path):
    issues = [
        {"number": 1, "title": "unanswerable", "body": ""},
        {"number": 2, "title": 'It\'s "$(id)"', "body": "`x`\nsecond line"},
    ]
    (tmp_path / "issues.jsonl").write_text(
        "".join(json.dumps(issue) + "\n" for issue in issues), encoding="utf-8"
    )
    answer = {
        "kind": "kind:bug",
        "areas": ["area:judge", "area:github", "area:tests", "area:config"],
    }
    step = CHOOSE.split("- name: Ask Gemini")[1]
    env = {"GEMINI_API_KEY": "k", "MODEL": "m", "PROMPT": "p", "ANSWER": json.dumps(answer)}
    result = _run(step, tmp_path, **env)

    assert result.returncode == 1
    assert "no usable answer for issue 1\n" in result.stdout
    chosen = (tmp_path / "output").read_text(encoding="utf-8").removeprefix("chosen=")
    labels = ["kind:bug", "area:judge", "area:github", "area:tests"]  # three areas at most
    assert json.loads(chosen) == [{"number": 2, "labels": labels}]

    request = _lines(tmp_path / "curl.jsonl")[1]
    assert request["input"] == 'Title: It\'s "$(id)"\n\n`x`\nsecond line'
    assert "kind:bug: Something fails" in request["system_instruction"]
    choices = request["response_format"]["schema"]["properties"]
    offered = choices["kind"]["enum"] + choices["areas"]["items"]["enum"]
    assert sorted(offered) == sorted(label["name"] for label in LABELS)
    assert "status:needs-triage" in choices["kind"]["enum"]


@pytest.mark.parametrize("answer", ["", "not JSON", '{"areas": []}', '{"kind": "kind:bug"}'])
def test_an_unusable_answer_fails_without_being_logged(tmp_path: Path, answer: str):
    (tmp_path / "issues.jsonl").write_text('{"number": 1, "title": "T", "body": ""}\n')
    step = CHOOSE.split("- name: Ask Gemini")[1]
    result = _run(step, tmp_path, GEMINI_API_KEY="k", MODEL="m", PROMPT="p", ANSWER=answer)
    assert result.returncode == 1
    error = "::error::Gemini gave no usable answer for issue 1\n"
    assert (result.stdout, result.stderr) == (error, "")
    assert (tmp_path / "output").read_text(encoding="utf-8") == "chosen=[]\n"


def test_only_listed_labels_are_added(tmp_path: Path):
    chosen = [{"number": 2, "labels": ["kind:bug", "autorelease: pending", "x\n3\tkind:chore"]}]
    _run(LABEL.split("name: Add the labels")[-1], tmp_path, CHOSEN=json.dumps(chosen))
    bug = LABELS[0]
    create = ["label", "create", "kind:bug", "--color", bug["color"]]
    assert _lines(tmp_path / "gh.jsonl") == [
        [*create, "--description", bug["description"], "--force"],
        ["api", "repos/o/r/issues/2/labels", "--silent", "-f", "labels[]=kind:bug"],
    ]
