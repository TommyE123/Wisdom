import json

import pytest

from wisdom.engine import Engine, EngineError, parse_output
from wisdom.models import ReviewerState, Severity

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
