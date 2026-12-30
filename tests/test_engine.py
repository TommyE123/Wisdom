import json
import logging
import os
import signal
import subprocess
from types import SimpleNamespace

import pytest

from wisdom.engine import Engine, EngineError, parse_output
from wisdom.gateway import REQUEST_TIMEOUT_S
from wisdom.models import ReviewerState, Severity

from .fake_engine import VERSION, report

HEAD = "a" * 40


def output(terminal="complete", comments=(), completed=1, selected=1, **manifest):
    items = [{"item_id": str(i), "path": "a.py"} for i in range(selected)]
    failed = [{"item_id": "x", "path": "a.py", "classification": "provider"}] * (
        selected - completed
    )
    return json.dumps(
        {
            "status": "ok",
            "comments": list(comments),
            "manifest": {
                "terminal_state": terminal,
                "input": {"resolved_head": HEAD},
                "coverage": {"selected": items, "completed": items[:completed], "failed": failed},
            }
            | manifest,
        }
    )


COMMENT = {
    "path": "./a.py",
    "content": " bad ",
    "start_line": 3,
    "end_line": 1,
    "severity": "MAJOR",
    "category": "Bug",
}


def test_complete():
    result = parse_output(output(comments=[COMMENT]), 0, "A", HEAD)
    assert result.state is ReviewerState.complete
    finding = result.findings[0]
    assert (finding.path, finding.start_line, finding.end_line) == ("a.py", 3, 3)
    assert (finding.severity, finding.category, finding.message) == (Severity.high, "bug", "bad")
    assert (finding.existing_code, finding.suggestion) == ("", "")


def test_the_engines_code_and_lines_are_kept():
    comment = {
        "path": "a.py", "content": "x", "start_line": 3, "end_line": 5, "existing_code": "old",
        "suggestion_code": "new",
    }  # fmt: skip
    finding = parse_output(output(comments=[comment]), 0, "A", HEAD).findings[0]
    assert (finding.start_line, finding.end_line, finding.category) == (3, 5, "other")
    assert (finding.existing_code, finding.suggestion) == ("old", "new")


def test_unlocated_comment_and_unknown_severity():
    comment = {"path": "a.py", "content": "x", "start_line": 0, "end_line": 0, "severity": "spicy"}
    finding = parse_output(output(comments=[comment]), 0, "A", HEAD).findings[0]
    assert (finding.start_line, finding.severity) == (0, Severity.medium)


def test_partial_keeps_findings_despite_the_exit_code():
    result = parse_output(output("partial", [COMMENT], 1, 3), 1, "A", HEAD)
    assert (result.state, len(result.findings)) == (ReviewerState.partial, 1)
    assert result.error == "1 of 3 files reviewed"
    assert not result.retryable


def test_failed_is_retryable():
    result = parse_output(output("failed", (), 0, 1), 1, "A", HEAD)
    assert (result.state, result.error, result.retryable) == (
        ReviewerState.failed,
        "engine failed (provider)",
        True,
    )


@pytest.mark.parametrize(
    "text",
    ["", "{", "[]", "{}", '{"manifest": null}', '{"manifest": {"terminal_state": "complete"}}'],
)
def test_unusable_output_is_a_failure_not_a_clean_review(text):
    assert parse_output(text, 0, "A", HEAD).state is ReviewerState.failed


@pytest.mark.parametrize(
    ("named", "sure"),
    [({"resolved_head": HEAD}, True), ({"resolved_head": ""}, False), ({}, False)],
)
def test_findings_are_kept_when_the_commit_is_not_named(named, sure):
    outcome = parse_output(output(comments=[COMMENT], input=named), 0, "A", HEAD)
    assert (outcome.state, len(outcome.findings)) == (ReviewerState.complete, 1)
    assert outcome.commit_confirmed is sure


def test_wrong_commit_is_a_failure():
    result = parse_output(output(input={"resolved_head": "b" * 40}), 0, "A", HEAD)
    assert result.state is ReviewerState.failed


@pytest.mark.parametrize("version", ["^1.15.1", "latest", "1.15", "~1.15.1"])
def test_engine_must_be_pinned_exactly(tmp_path, version):
    manifest = {"dependencies": {"@alibaba-group/open-code-review": version}}
    (tmp_path / "package.json").write_text(json.dumps(manifest))
    with pytest.raises(EngineError, match="pinned exactly"):
        Engine.load(tmp_path)


def test_engine_not_installed(tmp_path):
    manifest = {"dependencies": {"@alibaba-group/open-code-review": "1.2.3"}}
    (tmp_path / "package.json").write_text(json.dumps(manifest))
    with pytest.raises(EngineError, match="not installed"):
        Engine.load(tmp_path)


def test_skipping_everything_does_not_count_as_a_review():
    outcome = parse_output(output("skipped"), 0, "A", HEAD)
    assert outcome.state is ReviewerState.failed


LANE = SimpleNamespace(url="http://127.0.0.1:9", token="throwaway")


def changed(config, section, **values):
    """The configuration with some values of one table replaced."""
    return config.model_copy(update={section: getattr(config, section).model_copy(update=values)})


def test_installed_version_must_match_the_pin(fake_engine):
    assert fake_engine.load() == Engine(fake_engine.binary, VERSION)
    manifest = fake_engine.directory / "package.json"
    manifest.write_text(manifest.read_text().replace(VERSION, "9.9.9"))
    with pytest.raises(EngineError, match=r"is 1\.2\.3 but 9\.9\.9 is pinned"):
        fake_engine.load()


def test_engine_gets_a_throwaway_token_and_nothing_secret(monkeypatch, fake_engine, repo, config):
    monkeypatch.setenv("FAKE_API_KEY", "sk-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghs-secret")
    fake_engine.play(alpha=report(COMMENT, head=repo.head))
    config = changed(config, "review", exclude=["*.md", "gen/**"])
    outcome = fake_engine.load().review(repo, config, config.panel[0], LANE, "context")
    assert (outcome.state, len(outcome.findings)) == (ReviewerState.complete, 1)

    [call] = fake_engine.calls
    assert "secret" not in json.dumps(call)
    assert set(call["env"]) <= {
        "PATH", "HOME", "TMPDIR", "LANG", "OCR_HOME", "OCR_NO_UPDATE", "GIT_TERMINAL_PROMPT", "LC_CTYPE",
    }  # fmt: skip
    assert call["env"]["OCR_NO_UPDATE"] == "1"
    assert call["env"]["HOME"] != os.environ.get("HOME")
    assert call["cwd"] == str(repo.path)
    assert call["background"] == "context"
    provider = call["config"]["custom_providers"]["wisdom"]
    assert (provider["url"], provider["api_key"]) == (LANE.url, LANE.token)
    assert provider["model"] == "lab/alpha"
    # The gateway must give up first, or it would charge for a call the engine has abandoned.
    assert provider["timeout_sec"] > REQUEST_TIMEOUT_S
    options = dict(zip(call["args"], call["args"][1:], strict=False))
    assert (options["--from"], options["--to"]) == (repo.base, repo.head)
    assert options["--repo"] == str(repo.path)
    assert options["--format"] == "json"
    assert options["--exclude"] == "*.md,gen/**"
    assert (options["--effort"], options["--concurrency"]) == ("low", "4")
    assert options["--timeout"] == "20"


def test_only_deepwikis_question_tool_is_added_and_only_when_on(fake_engine, repo, config):
    fake_engine.play(alpha=report(head=repo.head))
    engine = fake_engine.load()
    for on in (False, True):
        chosen = changed(config, "review", deepwiki=on)
        engine.review(repo, chosen, config.panel[0], LANE, "")
    off, on = (call["config"] for call in fake_engine.calls)
    assert "mcp_servers" not in off
    server = on["mcp_servers"]["deepwiki"]
    assert (server["type"], server["tools"]) == ("remote", ["ask_wiki_question"])
    # Through the gateway, which limits what the engine doesn't.
    assert server["url"] == f"{LANE.url}/deepwiki"
    assert server["headers"] == {"Authorization": f"Bearer {LANE.token}"}


def test_the_version_check_and_the_preview_get_nothing_secret(
    monkeypatch, fake_engine, repo, config
):
    monkeypatch.setenv("FAKE_API_KEY", "sk-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghs-secret")
    fake_engine.play()
    fake_engine.load().preview(repo, config)
    [(version, _), (preview, _)] = fake_engine.environments
    assert version == ["version"]
    assert "--preview" in preview
    seen = json.dumps(fake_engine.environments)
    assert "sk-secret" not in seen
    assert "ghs-secret" not in seen


def test_effort_shares_the_deadline_between_rounds(fake_engine, repo, config):
    fake_engine.play(alpha=report(head=repo.head))
    config = changed(config, "engine", effort="high", concurrency=2)
    fake_engine.load().review(repo, config, config.panel[0], LANE, "")
    [call] = fake_engine.calls
    assert call["args"][call["args"].index("--timeout") + 1] == "6"
    assert call["args"][call["args"].index("--concurrency") + 1] == "2"
    assert "--background-file" not in call["args"]


def test_a_reviewer_that_hangs_is_stopped(fake_engine, repo, config):
    fake_engine.play(alpha={"sleep": 30})
    config = changed(config, "limits", reviewer_timeout_minutes=0.3 / 60)
    outcome = fake_engine.load().review(repo, config, config.panel[0], LANE, "")
    assert (outcome.state, outcome.error) == (ReviewerState.failed, "timed out")
    assert not outcome.retryable


def test_an_engine_that_ignores_the_interrupt_is_killed(monkeypatch, fake_engine, repo, config):
    monkeypatch.setattr("wisdom.engine.INTERRUPT_GRACE_S", 0.2)
    fake_engine.play(alpha=report(COMMENT, head=repo.head) | {"hang": 30})
    engine = fake_engine.load()
    processes = []
    popen = subprocess.Popen

    def spy(*args, **options):
        processes.append(popen(*args, **options))
        return processes[-1]

    monkeypatch.setattr("wisdom.engine.subprocess.Popen", spy)
    config = changed(config, "limits", reviewer_timeout_minutes=2 / 60)
    outcome = engine.review(repo, config, config.panel[0], LANE, "")
    assert processes[0].returncode == -signal.SIGKILL
    # What it had written counts, but not as a finished review.
    assert (outcome.state, outcome.error) == (ReviewerState.partial, "timed out")
    assert len(outcome.findings) == 1


def test_what_the_engine_prints_during_a_review_is_never_shown(
    capfd, caplog, fake_engine, repo, config
):
    # It can quote source code.
    caplog.set_level(logging.DEBUG, logger="wisdom")
    printed = {"stdout": "quoted code", "stderr": "quoted code"}
    fake_engine.play(alpha=report(head=repo.head) | printed)
    fake_engine.load().review(repo, config, config.panel[0], LANE, "")
    assert capfd.readouterr() == ("", "")
    assert "quoted code" not in caplog.text


def test_a_crash_without_output_is_a_retryable_failure(fake_engine, repo, config):
    fake_engine.play(alpha={"exit": 7})
    outcome = fake_engine.load().review(repo, config, config.panel[0], LANE, "")
    assert outcome.state is ReviewerState.failed
    assert outcome.error == "engine exited with status 7 and no output"
    assert outcome.retryable


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ({"exit": 1, "stderr": "no such commit"}, "engine preview failed: no such commit"),
        ({"text": "{"}, "not valid JSON"),
        ({"text": "[]"}, "not a JSON object"),
    ],
)
def test_unusable_preview_is_an_error(fake_engine, repo, config, script, message):
    fake_engine.play_preview(**script)
    with pytest.raises(EngineError, match=message):
        fake_engine.load().preview(repo, config)


def test_failed_run_keeps_what_it_found():
    text = output("failed", [COMMENT], 0, 2, run_failure={"classification": "auth"})
    outcome = parse_output(text, 1, "A", HEAD)
    assert (outcome.state, outcome.error) == (
        ReviewerState.partial,
        "engine failed (auth, provider)",
    )
    assert (outcome.selected, outcome.completed, outcome.retryable) == (2, 0, False)
