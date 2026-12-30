"""The reusable workflow and its examples."""

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from wisdom.config import Config, parse_config

ROOT = Path(__file__).parent.parent
REVIEW = (ROOT / ".github/workflows/review.yml").read_text(encoding="utf-8")


def test_only_the_review_step_receives_provider_keys():
    steps = re.split(r"\n(?=      - )", REVIEW.split("\njobs:")[1])
    # `secrets.X && 'set'` says whether a key exists without passing its value.
    holders = [s for s in steps if re.search(r"secrets\.\w+_API_KEY }}", s)]
    assert len(holders) == 1
    assert "name: Review\n" in holders[0]
    assert "github.token" not in holders[0]


def test_the_pull_request_is_never_checked_out():
    refs = re.findall(r"^ +ref: (.+)$", REVIEW, re.MULTILINE)
    wisdom, base = "fromJSON(toJSON(job)).workflow_sha", "needs.resolve.outputs.base"
    assert set(refs) == {f"${{{{ {ref} }}}}" for ref in (wisdom, base)}
    checkouts = [s for s in re.split(r"\n +- ", REVIEW) if "uses: actions/checkout@" in s]
    assert len(checkouts) == len(refs)
    for step in checkouts:
        assert re.search(r"^ +persist-credentials: false$", step, re.MULTILINE)
    # The only shell command that gets code, compared whole so that adding a checkout fails.
    script = re.sub(r"\\\n +", "", re.sub(r"^ *#.*\n", "", REVIEW, flags=re.MULTILINE))
    assert re.findall(r"\b(?:git|gh pr|gh repo) .+", script) == [
        'git -C target -c credential.helper= -c credential.helper="$helper" '
        'fetch --no-tags --no-recurse-submodules origin "$HEAD_SHA"'
    ]


def test_the_engine_is_installed_without_running_its_scripts():
    # The whole command, because a later flag could turn the scripts back on.
    install = "npm ci --ignore-scripts --no-audit --no-fund --prefix wisdom/engine"
    assert re.findall(r"npm .+", REVIEW) == [install]


def test_each_job_can_write_only_what_it_needs():
    # Every job lists its permissions one per line, so none is missed below.
    headers = re.findall(r"^ *permissions:.*$", REVIEW, re.MULTILINE)
    assert headers == ["permissions: {}"] + ["    permissions:"] * 5
    jobs = re.split(r"\n(?=  \w+:\n)", REVIEW.split("\njobs:")[1])[1:]
    writes = {
        job.split(":")[0].strip(): re.findall(r"^      ([\w-]+): write", job, re.MULTILINE)
        for job in jobs
    }
    assert writes == {
        "resolve": [],
        "seen": ["pull-requests", "statuses"],
        "clear": ["pull-requests", "statuses"],
        "review": [],  # talks to the models
        "publish": ["pull-requests"],
    }


def test_every_declared_key_reaches_the_review():
    declared = re.findall(r"^      (\w+_API_KEY):$", REVIEW, re.MULTILINE)
    assert declared
    for name in declared:
        assert f"{name}: ${{{{ secrets.{name} }}}}" in REVIEW
        assert f"{name}: ${{{{ secrets.{name} && 'set' }}}}" in REVIEW


def test_the_result_cannot_overwrite_the_publishing_code():
    publish = REVIEW.split("\n  publish:")[1]
    assert "name: wisdom-result\n          path: result\n" in publish
    assert "--result result/result.json" in publish


def test_example_configuration_is_valid():
    text = (ROOT / "examples/wisdom.toml").read_text(encoding="utf-8")
    assert parse_config(text).limits == Config().limits
    privacy = parse_config(re.sub(r"^# (?=\[|\w+ = )", "", text, flags=re.MULTILINE))
    provider = privacy.provider("openrouter")
    assert provider.extra_body == {"provider": {"data_collection": "deny", "zdr": True}}
    assert provider.model_copy(update={"extra_body": {}}) == Config().provider("openrouter")


def test_every_job_applies_the_same_settings():
    commands = re.findall(r"bin/wisdom (resolve|check|review|publish) ", REVIEW)
    assert sorted(commands) == ["check", "publish", "resolve", "review"]
    assert REVIEW.count("WISDOM_CONFIG: ${{ secrets.WISDOM_CONFIG }}") == len(commands)


def test_only_publishing_receives_the_app_key():
    before, publish = REVIEW.split("\n  publish:")
    assert "secrets.WISDOM_APP_PRIVATE_KEY }}" not in before
    assert publish.count("secrets.WISDOM_APP_PRIVATE_KEY }}") == 1
    assert "steps.app.outputs.token" not in before


def test_only_the_person_already_checked_can_re_run_a_paid_review():
    review = REVIEW.split("\n  review:")[1].split("\n    steps:")[0]
    condition = " ".join(review.split("if: >-")[1].split("runs-on:")[0].split())
    assert condition == (
        "needs.resolve.outputs.proceed == 'true' && "
        "(inputs.preflight || github.triggering_actor == github.actor)"
    )
    # The concurrency group too, or a refused re-run could cancel a paid review.
    assert review.count("github.triggering_actor == github.actor") == 2


def test_the_check_and_the_owl_start_only_when_a_review_will_run():
    seen = REVIEW.split("\n  seen:")[1].split("\n  clear:")[0]
    condition = " ".join(seen.split("if: >-")[1].split("runs-on:")[0].split())
    assert condition == (
        "!inputs.preflight && "
        "needs.resolve.outputs.proceed == 'true' && "
        "github.triggering_actor == github.actor"
    )
    owl = seen.split("- name: Post the owl")[1]
    assert "if: github.event_name == 'issue_comment'" in owl


def test_the_check_and_owl_jobs_receive_no_secret_and_cannot_hold_up_a_review():
    jobs = REVIEW.split("\n  seen:")[1].split("\n  review:")[0]
    assert "secrets." not in jobs
    assert " uses:" not in jobs
    # `always()`, so that a failed or cancelled review ends the check too.
    assert "if: always() && needs.seen.result != 'skipped'" in jobs
    for job in ("review", "publish"):
        needs = REVIEW.split(f"\n  {job}:")[1].split("needs: ")[1].splitlines()[0]
        assert "seen" not in needs
        assert "clear" not in needs


def test_the_owl_gives_the_same_reason_as_the_check():
    owl = REVIEW.split("- name: Delete the owl")[1].split("\n  review:")[0]
    assert "SUMMARY: ${{ needs.publish.outputs.summary }}" in owl
    assert 'body="🦉 $SUMMARY. [See the run]($run)."' in owl


FAKE_GH = """\
import json, os, pathlib, subprocess, sys
log = pathlib.Path(os.environ["STATUSES"])
statuses, args = json.loads(log.read_text()), sys.argv[1:]
if "--jq" in args:
    if os.environ.get("UNREADABLE"):
        sys.exit(1)
    jq = ["jq", "-r", args[args.index("--jq") + 1]]
    sys.exit(subprocess.run(jq, input=json.dumps(statuses), text=True).returncode)
new = dict(a.split("=", 1) for flag, a in zip(args, args[1:]) if flag == "-f")
log.write_text(json.dumps([new, *statuses]))
"""


def _status(state: str, url: str) -> dict[str, str]:
    return {"context": "Wisdom", "state": state, "target_url": url}


RUNS = "https://github.com/o/r/actions/runs"
OLDER, NEWER = _status("pending", f"{RUNS}/1"), _status("pending", f"{RUNS}/2")
DONE = _status("success", "another-review")


@pytest.mark.parametrize(
    ("statuses", "unreadable", "written"),
    [
        ([OLDER], "", True),
        ([NEWER, OLDER], "", False),
        ([DONE, NEWER, OLDER], "", False),
        ([_status("error", "another-review"), NEWER, OLDER], "", False),
        # The newer one was cancelled, so it has no review to show.
        ([_status("error", f"{RUNS}/2"), NEWER, OLDER], "", True),
        # Re-run after a newer review ended.
        ([OLDER, DONE, NEWER, OLDER], "", True),
        # `seen` couldn't start the check, with and without an earlier review.
        ([], "", True),
        ([DONE, _status("pending", f"{RUNS}/0")], "", True),
        ([OLDER], "yes", True),
    ],
)
def test_a_review_ends_the_check_unless_a_newer_one_has_it(
    tmp_path: Path, statuses: list[dict[str, str]], unreadable: str, written: bool
):
    after = _end_the_check(tmp_path, statuses, UNREADABLE=unreadable)
    if not written:
        assert after == statuses
        return
    assert after[1:] == statuses
    assert (after[0]["state"], after[0]["target_url"]) == ("failure", "older-review")


@pytest.mark.parametrize("ended", ["failure", "cancelled", "skipped"])
def test_a_review_that_did_not_finish_shows_an_error(tmp_path: Path, ended: str):
    nothing = {"STATE": "", "SUMMARY": "", "REVIEW_URL": ""}
    after = _end_the_check(tmp_path, [OLDER], RESULT=ended, **nothing)
    error = {**_status("error", f"{RUNS}/1"), "description": "The review didn't finish"}
    assert after == [error, OLDER]


def _end_the_check(
    tmp_path: Path, statuses: list[dict[str, str]], **changes: str
) -> list[dict[str, str]]:
    """Run the workflow's own script against a fake `gh`, and return the statuses it leaves."""
    end = REVIEW.split("- name: End the check")[1].split("\n      - name:")[0]
    gh = tmp_path / "gh"
    gh.write_text(f"#!{sys.executable}\n{FAKE_GH}", encoding="utf-8")
    gh.chmod(0o755)
    log = tmp_path / "statuses.json"
    log.write_text(json.dumps(statuses), encoding="utf-8")
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "STATUSES": str(log),
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_RUN_ID": "1",
        "HEAD_SHA": "abc",
        "RESULT": "success",
        "STATE": "failure",
        "SUMMARY": "Changes requested: 1 finding",
        "REVIEW_URL": "older-review",
        **changes,
    }
    script = textwrap.dedent(end.split("run: |\n")[1])
    subprocess.run(["bash", "-e", "-c", script], env=env, check=True)  # noqa: S603, S607
    left: list[dict[str, str]] = json.loads(log.read_text(encoding="utf-8"))
    return left


def test_only_the_jobs_without_code_or_keys_can_set_the_check():
    jobs = re.split(r"\n(?=  \w+:\n)", REVIEW.split("\njobs:")[1])
    allowed = [j.split(":")[0].strip() for j in jobs if "statuses: write" in j]
    assert allowed == ["seen", "clear"]


def test_every_caller_grants_what_the_workflow_asks_for():
    asked = set(re.findall(r"^      ([\w-]+): write", REVIEW, re.MULTILINE))
    assert asked == {"pull-requests", "statuses"}
    callers = [ROOT / "examples/wisdom.yml"]
    callers += [ROOT / f".github/workflows/{n}.yml" for n in ("wisdom", "wisdom-preflight")]
    for caller in callers:
        text = caller.read_text(encoding="utf-8")
        assert set(re.findall(r"^      ([\w-]+): write", text, re.MULTILINE)) == asked
