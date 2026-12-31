import json
import time
from types import SimpleNamespace

import httpx
import pytest

from wisdom.config import parse_config
from wisdom.engine import Engine
from wisdom.gateway import Gateway
from wisdom.models import EarlierComment, ReviewerState, Severity, Status, Usage, Verdict
from wisdom.panel import background
from wisdom.pipeline import gaps, review, reviewable_files, total_usage
from wisdom.report import render

from .conftest import CONFIG, KEY
from .factories import finding, result, run
from .fake_engine import VERSION, report

PATH = "shop/pricing.py"
FILES = [{"path": PATH, "will_review": True}, {"path": "logo.png", "will_review": False}]
BUG = {"path": PATH, "content": "Division by zero", "start_line": 10, "end_line": 10}


def judge(request):
    """An adjudicator that confirms everything, and accepts any reply."""
    decision = {
            "id": "C1", "status": "confirmed", "severity": "high", "title": "Crashes", "problem": "p",
            "impact": "i", "steps": [{"source": "a", "target": "b", "text": "c"}] * 2, "reason": "r", "path": PATH, "code": "    return total(items) / len(items)",
        }  # fmt: skip
    status = "answered" if b"the owner's reply:" in request.content else "fixed"
    earlier = {"id": "E1", "status": status, "reason": "gone"}
    answer = {"decisions": [decision, earlier]}
    call = {"id": "1", "function": {"name": "submit", "arguments": json.dumps(answer)}}
    usage = {"prompt_tokens": 10, "completion_tokens": 1, "cost": 0.01}
    body = {"choices": [{"message": {"tool_calls": [call]}}], "usage": usage}
    return httpx.Response(200, json=body)


@pytest.fixture
def go(repo, pr, fake_engine):
    def run_review(files=FILES, extra="", **reviews):
        fake_engine.play(files, **reviews)
        config = parse_config(CONFIG.format(port=1) + extra)
        client = httpx.Client(transport=httpx.MockTransport(judge))
        with Gateway(config, {"FAKE_API_KEY": KEY}, client) as gateway:
            return review(repo, config, fake_engine.load(), gateway, pr)

    return run_review


@pytest.mark.parametrize(
    ("path", "status", "expected"),
    [
        (PATH, Status.fixed, Verdict.approve),
        ("shop/cart.py", Status.needs_human, Verdict.comment),  # unchanged, so not fixed
    ],
)
def test_earlier_comments_reach_the_result_but_not_the_reviewers(go, pr, path, status, expected):
    old = EarlierComment(
        id=1,
        url="u",
        path=path,
        commit=pr.base_sha,
        severity=Severity.high,
        claim="Old",
        fingerprint="",
    )
    pr.earlier.append(old)
    clean = report(head=pr.head_sha)
    outcome = go(alpha=clean, beta=clean, gamma=clean)
    assert [e.status for e in outcome.pr.earlier] == [status]
    assert (outcome.findings, outcome.verdict) == ([], expected)
    assert "Old" not in background(pr, parse_config(CONFIG.format(port=1)))


def test_an_answered_comment_rules_out_approving(go, pr):
    old = {"id": 1, "url": "u", "path": PATH, "commit": pr.base_sha, "severity": "low"}
    said = {"claim": "Old", "fingerprint": "", "reply": "On purpose"}
    pr.earlier.append(EarlierComment.model_validate(old | said))
    clean = report(head=pr.head_sha)
    outcome = go(alpha=clean, beta=clean, gamma=clean)
    assert [e.status for e in outcome.pr.earlier] == [Status.answered]
    assert (outcome.findings, outcome.verdict) == ([], Verdict.comment)


def test_a_whole_review(go, repo, pr):
    clean, bug = report(head=repo.head), report(BUG, head=repo.head)
    outcome = go(alpha=bug, beta=clean, gamma=clean)
    assert (outcome.complete, outcome.verdict) == (True, Verdict.request_changes)
    assert [(f.status, f.reviewers) for f in outcome.findings] == [(Status.confirmed, ["Alpha"])]
    assert [(r.name, r.state, len(r.findings)) for r in outcome.reviewers] == [
        ("Alpha", ReviewerState.complete, 1),
        ("Beta", ReviewerState.complete, 0),
        ("Gamma", ReviewerState.complete, 0),
    ]
    first = outcome.reviewers[0]
    assert (first.provider, first.model, first.attempts) == ("fake", "lab/alpha", 1)
    assert (first.files_selected, first.files_completed) == (1, 1)
    assert (outcome.files_reviewed, outcome.files_excluded) == ([PATH], ["logo.png"])
    assert (outcome.pr, outcome.merge_base, outcome.engine_version) == (pr, repo.base, VERSION)
    assert (outcome.total.calls, outcome.total.input_tokens) == (1, 10)
    assert outcome.total.cost_usd == pytest.approx(0.01)
    assert outcome.budget_usd == 5


def test_reviewers_are_told_the_description_is_untrusted(go, repo, fake_engine):
    clean = report(head=repo.head)
    go(alpha=clean, beta=clean, gamma=clean)
    told = [c["background"] for c in fake_engine.calls]
    assert len(told) == 3
    assert all("untrusted" in t and "Title: Add average\n\nSimplify" in t for t in told)


def test_the_description_can_be_left_out(go, repo, fake_engine):
    clean = report(head=repo.head)
    go(alpha=clean, beta=clean, gamma=clean, extra="[review]\ninclude_pr_description = false\n")
    assert not any("background" in c for c in fake_engine.calls)


def test_one_reviewer_failing_leaves_the_others(go, repo):
    clean = report(head=repo.head)
    outcome = go(alpha={"exit": 1}, beta=clean, gamma=clean)
    assert [r.state for r in outcome.reviewers].count(ReviewerState.complete) == 2
    assert (outcome.complete, outcome.verdict) == (True, Verdict.approve)


def test_a_reviewer_without_a_model_is_skipped_and_named(repo, pr, fake_engine):
    clean = report(head=repo.head)
    fake_engine.play(FILES, beta=clean, gamma=clean)
    config = parse_config(CONFIG.format(port=1))
    client = httpx.Client(transport=httpx.MockTransport(judge))
    with Gateway(config, {"FAKE_API_KEY": KEY}, client) as gateway:
        del gateway.reviewers["Alpha"]
        gateway.unavailable["Alpha"] = "model 'lab/alpha' is not offered"
        outcome = review(repo, config, fake_engine.load(), gateway, pr)
    alpha = outcome.reviewers[0]
    assert (alpha.state, alpha.attempts) == (ReviewerState.failed, 0)
    assert (outcome.complete, len(fake_engine.calls)) == (True, 2)
    shown = render(outcome, show_reviewers=False)
    assert "> 1 of 3 reviewers were skipped: model 'lab/alpha' is not offered." in shown


def test_too_few_reviewers_never_approves(go, repo):
    outcome = go(alpha={"exit": 1}, beta={"exit": 1}, gamma=report(head=repo.head))
    assert not outcome.complete
    assert outcome.incomplete_reasons == ["only 1 of 3 reviewers finished (2 required)"]
    assert outcome.verdict is Verdict.comment


def test_a_failed_reviewer_is_tried_again(monkeypatch, repo, pr, fake_engine):
    waits = []
    clock = SimpleNamespace(sleep=waits.append, monotonic=time.monotonic)
    monkeypatch.setattr("wisdom.panel.time", clock)
    clean = report(head=repo.head)
    fake_engine.play(FILES, alpha={"exit": 1}, beta=clean, gamma=clean)
    monkeypatch.setattr("wisdom.panel.ATTEMPTS", 3)
    config = parse_config(CONFIG.format(port=1))
    client = httpx.Client(transport=httpx.MockTransport(judge))
    with Gateway(config, {"FAKE_API_KEY": KEY}, client) as gateway:
        outcome = review(repo, config, fake_engine.load(), gateway, pr)
    assert [r.attempts for r in outcome.reviewers] == [3, 1, 1]
    assert waits == [5, 10]


def test_a_reviewer_that_crashes_or_runs_out_of_money_says_so(monkeypatch, go, repo, caplog):
    real, detail = Engine.review, "secret detail"

    def play(self, *args):
        *_, reviewer, lane, _ = args
        if reviewer.name == "Alpha":
            raise KeyError(detail)
        lane.usage.refused_calls = 1
        return real(self, *args)

    monkeypatch.setattr(Engine, "review", play)
    alpha, beta, gamma = go(beta={"exit": 1}, gamma=report(head=repo.head)).reviewers
    assert (alpha.state, alpha.error) == (ReviewerState.failed, "internal error: KeyError")
    crash = next(r.getMessage() for r in caplog.records if "crashed" in r.getMessage())
    assert crash.startswith('Alpha crashed: KeyError\n  File "')
    assert crash.count('\n  File "') == 2  # the call in `run`, then where it happened
    assert "in play" in crash
    assert "secret detail" not in caplog.text
    assert beta.error.startswith("reached its spending or call limit; ")
    assert beta.usage.refused_calls == 1
    # Reaching the limit does not matter to a reviewer that finished anyway.
    assert (gamma.state, gamma.error) == (ReviewerState.complete, "")


def test_an_answer_cut_short_to_save_money_is_not_a_full_review(monkeypatch, go, repo):
    real = Engine.review

    def play(self, *args):
        *_, reviewer, lane, _ = args
        lane.cut_short = reviewer.name == "Alpha"
        return real(self, *args)

    monkeypatch.setattr(Engine, "review", play)
    clean = report(head=repo.head)
    alpha, beta, _ = go(alpha=clean, beta=clean, gamma=clean).reviewers
    assert (alpha.state, beta.state) == (ReviewerState.partial, ReviewerState.complete)
    assert alpha.error == "an answer was cut short to stay within its spending limit"


def test_nothing_reviewable_is_not_a_clean_result(go):
    outcome = go(files=FILES[1:])
    assert (outcome.reviewers, outcome.findings, outcome.total.calls) == ([], [], 0)
    assert outcome.incomplete_reasons == ["nothing was reviewed"]
    assert outcome.verdict is Verdict.comment


@pytest.mark.parametrize(
    ("path", "reason", "hides"),
    [
        ("big.py", "too_large", True),
        ("nul.py", "binary", True),
        ("logo.PNG", "binary", False),
        ("prices.xlsx", "binary", False),
        ("tool.jar", "binary", True),
        ("docs/old.md", "binary", False),  # deleted
        ("notes.xyz", "unsupported_ext", False),
    ],
)
def test_a_file_that_could_hide_code_blocks_approval(go, repo, path, reason, hides):
    clean = report(head=repo.head)
    left_out = {"path": path, "will_review": False, "exclude_reason": reason}
    outcome = go(files=[*FILES, left_out], alpha=clean, beta=clean, gamma=clean)
    gap = ["1 changed file(s) too large or unreadable"] if hides else []
    assert outcome.incomplete_reasons == gap
    assert outcome.verdict is (Verdict.comment if hides else Verdict.approve)


@pytest.mark.parametrize("path", ["caf\ufffd.py", "not/in/the/diff.py"])
def test_a_reviewed_file_no_quote_can_be_checked_in_blocks_approval(go, repo, path):
    clean = report(head=repo.head)
    odd = {"path": path, "will_review": True}
    outcome = go(files=[*FILES, odd], alpha=clean, beta=clean, gamma=clean)
    assert outcome.incomplete_reasons == ["1 changed file(s) too large or unreadable"]
    assert outcome.verdict is Verdict.comment


def test_preview_without_files(fake_engine, repo, config):
    fake_engine.play_preview(text='{"files": null}')
    assert reviewable_files(fake_engine.load(), repo, config) == ([], [], [])


def test_every_gap_is_reported(config):
    record = result().adjudication
    assert gaps([run("Alpha"), run("Beta")], record, config) == []
    unfinished = record.model_copy(update={"verified": False, "error": "timed out"})
    assert gaps([run("Alpha"), run("Beta", state="partial")], unfinished, config) == [
        "only 1 of 2 reviewers finished (2 required)",
        "not every finding could be adjudicated",
        "adjudication stopped: timed out",
    ]


def test_a_clean_result_needs_enough_reviewers_with_a_confirmed_commit(go, repo):
    clean, unnamed = report(head=repo.head), report(head=None)
    enough = go(alpha=clean, beta=clean, gamma=unnamed)
    assert (enough.complete, enough.verdict) == (True, Verdict.approve)
    short = go(alpha=clean, beta=unnamed, gamma=unnamed)
    assert short.incomplete_reasons == [
        "only 1 of 3 reviewers finished on a confirmed commit (2 required)"
    ]
    assert short.verdict is Verdict.comment


def test_an_unnamed_commit_loses_no_finding(go, repo):
    clean = report(head=repo.head)
    outcome = go(alpha=report(BUG, head=None), beta=clean, gamma=clean)
    assert [f.reviewers for f in outcome.findings] == [["Alpha"]]
    assert outcome.verdict is Verdict.request_changes


def test_one_reviewer_listed_twice_counts_once(config):
    twice = [run("Alpha"), run("Alpha")]
    assert "only 1 of 2" in gaps(twice, result(finding()).adjudication, config)[0]


def test_usage_adds_up():
    one = Usage(
        calls=1, failed_calls=2, refused_calls=3, input_tokens=4, output_tokens=5, cost_usd=6
    )
    both = total_usage([one, one.model_copy(update={"cost_estimated": True}), one])
    assert both == Usage(
        calls=3, failed_calls=6, refused_calls=9, input_tokens=12, output_tokens=15, cost_usd=18,
        cost_estimated=True,
    )  # fmt: skip
