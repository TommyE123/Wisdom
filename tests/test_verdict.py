import pytest

from wisdom.config import Publish
from wisdom.models import Severity, Verdict
from wisdom.pipeline import decide

from .factories import finding


@pytest.mark.parametrize(
    ("findings", "complete", "expected"),
    [
        ([], True, Verdict.approve),
        ([], False, Verdict.comment),
        ([finding(status="rejected")], True, Verdict.approve),
        ([finding(status="needs_human")], True, Verdict.comment),
        ([finding(status="unverified")], True, Verdict.comment),
        ([finding(severity="low", status="answered")], True, Verdict.comment),
        ([finding(severity="medium")], True, Verdict.comment),
        ([finding(severity="high")], True, Verdict.request_changes),
        ([finding(severity="critical")], False, Verdict.request_changes),
        ([finding(severity="critical", status="needs_human")], True, Verdict.comment),
    ],
)
def test_verdict(findings, complete, expected):
    assert decide(findings, complete, Publish()) is expected


def test_an_earlier_comment_that_is_still_open_only_rules_out_approving():
    assert decide([], True, Publish(), earlier_open=True) is Verdict.comment


def test_threshold_is_configurable():
    policy = Publish(request_changes_at=Severity.critical)
    assert decide([finding(severity="high")], True, policy) is Verdict.comment
