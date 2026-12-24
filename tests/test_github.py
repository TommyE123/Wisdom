import json

import httpx
import pytest

from wisdom.config import Config, Publish
from wisdom.github import BOT, GitHub, GitHubError, publish, resolve
from wisdom.report import REVIEW_MARK, finding_mark

from .factories import HEAD, finding, result, run


class FakeGitHub:
    """Just enough of the REST API, recording every write."""

    def __init__(self, **state):
        self.head = state.get("head", HEAD)
        self.fork = state.get("fork", False)
        self.reviews = state.get("reviews", [])
        self.comments = state.get("comments", [])
        self.permission = state.get("permission", "read")
        self.reject = state.get("reject", 0)
        self.writes = []

    def __call__(self, request):
        path = request.url.path.removeprefix("/repos/acme/shop/")
        if request.method != "GET":
            body = json.loads(request.content)
            self.writes.append((request.method, path, body))
            if self.reject:
                self.reject -= 1
                return httpx.Response(422, json={"message": "Line could not be resolved"})
            return httpx.Response(200, json={"html_url": "https://github.com/r"})
        if path == "pulls/7":
            repo = {"full_name": "acme/shop"}
            head_repo = {"full_name": "mallory/shop"} if self.fork else repo
            pull = {
                "state": "open",
                "title": "T",
                "body": None,
                "head": {"sha": self.head, "repo": head_repo},
                "base": {"sha": "b" * 40, "repo": repo},
            }
            return httpx.Response(200, json=pull)
        if path.startswith("collaborators/"):
            return httpx.Response(200, json={"permission": self.permission})
        if path.startswith("contents/"):
            return httpx.Response(404, json={"message": "Not Found"})
        page = int(request.url.params["page"])
        items = {"pulls/7/reviews": self.reviews, "pulls/7/comments": self.comments}[path]
        return httpx.Response(200, json=items[(page - 1) * 100 : page * 100])

    @property
    def github(self):
        return GitHub(
            "acme/shop", "token", client=httpx.Client(transport=httpx.MockTransport(self))
        )


def mine(state="COMMENTED", mark="0", **kw):
    user = {"login": kw.pop("login", BOT)}
    body = f"x {REVIEW_MARK}{mark} -->"
    return {"id": 5, "state": state, "body": body, "html_url": "old", "user": user} | kw


def test_one_review_with_inline_comments():
    fake = FakeGitHub()
    outside = finding("C2", title="Elsewhere")
    assert outside.anchor
    outside.anchor.in_diff = False
    publish(fake.github, result(finding(), outside, finding("C3", status="needs_human")), Config())
    [(method, path, body)] = fake.writes
    assert (method, path) == ("POST", "pulls/7/reviews")
    assert (body["event"], body["commit_id"]) == ("REQUEST_CHANGES", HEAD)
    assert len(body["comments"]) == 1
    assert "Elsewhere" in body["body"]


def test_approval_is_off_by_default():
    fake = FakeGitHub()
    publish(fake.github, result(), Config())
    assert fake.writes[0][2]["event"] == "COMMENT"
    assert "Wisdom: Approve" in fake.writes[0][2]["body"]
    fake = FakeGitHub()
    publish(fake.github, result(), Config(publish=Publish(approve=True)))
    assert fake.writes[0][2]["event"] == "APPROVE"


def test_forged_verdict_in_the_artifact_is_ignored():
    fake = FakeGitHub()
    publish(
        fake.github, result(finding(), verdict="APPROVE"), Config(publish=Publish(approve=True))
    )
    assert fake.writes[0][2]["event"] == "REQUEST_CHANGES"


def test_forged_completeness_in_the_artifact_is_ignored():
    fake = FakeGitHub()
    down = [run("Alpha", state="failed"), run("Beta", state="failed")]
    publish(fake.github, result(reviewers=down), Config(publish=Publish(approve=True)))
    assert fake.writes[0][2]["event"] == "COMMENT"
    assert "only 0 of 2 reviewers finished" in fake.writes[0][2]["body"]


def test_moved_branch_never_approves_or_blocks():
    fake = FakeGitHub(head="c" * 40, reviews=[mine("CHANGES_REQUESTED")])
    publish(fake.github, result(), Config(publish=Publish(approve=True)))
    assert len(fake.writes) == 1
    assert fake.writes[0][2]["event"] == "COMMENT"
    assert "moved on" in fake.writes[0][2]["body"]


def test_publishing_twice_posts_once():
    fake = FakeGitHub()
    publish(fake.github, result(finding()), Config())
    posted = {"id": 1, "body": fake.writes[0][2]["body"], "html_url": "u", "user": {"login": BOT}}
    again = FakeGitHub(reviews=[posted])
    assert publish(again.github, result(finding()), Config()) == "u"
    assert again.writes == []


def test_open_comment_is_linked_not_repeated():
    f = finding()
    comment = {
        "body": finding_mark(f),
        "line": 10,
        "html_url": "https://old",
        "user": {"login": BOT},
    }
    fake = FakeGitHub(comments=[comment])
    publish(fake.github, result(f), Config())
    body = fake.writes[0][2]
    assert body["comments"] == []
    assert "https://old" in body["body"]
    assert "len(items) is 0" in body["body"]


@pytest.mark.parametrize("change", [{"line": None}, {"user": {"login": "mallory"}}])
def test_outdated_or_foreign_markers_do_not_suppress_a_finding(change):
    f = finding()
    comment = {
        "body": finding_mark(f),
        "line": 10,
        "html_url": "u",
        "user": {"login": BOT},
    } | change
    fake = FakeGitHub(comments=[comment])
    publish(fake.github, result(f), Config())
    assert len(fake.writes[0][2]["comments"]) == 1


def test_old_request_for_changes_is_dismissed_once_clean():
    reviews = [mine("CHANGES_REQUESTED"), mine("CHANGES_REQUESTED", login="human", id=6)]
    fake = FakeGitHub(reviews=reviews)
    publish(fake.github, result(), Config())
    assert [w[1] for w in fake.writes] == ["pulls/7/reviews", "pulls/7/reviews/5/dismissals"]


def test_incomplete_review_does_not_lift_a_block():
    fake = FakeGitHub(reviews=[mine("CHANGES_REQUESTED")])
    publish(fake.github, result(complete=False), Config())
    assert len(fake.writes) == 1


def test_block_stays_while_a_blocking_finding_remains():
    fake = FakeGitHub(reviews=[mine("CHANGES_REQUESTED")])
    publish(fake.github, result(finding()), Config(publish=Publish(request_changes=False)))
    assert [w[0] for w in fake.writes] == ["POST"]


def test_refused_request_for_changes_is_still_published():
    fake = FakeGitHub(reject=2)
    publish(fake.github, result(finding()), Config())
    events = [w[2]["event"] for w in fake.writes]
    assert events == ["REQUEST_CHANGES", "REQUEST_CHANGES", "COMMENT"]


def test_refused_three_times_is_an_error():
    with pytest.raises(GitHubError):
        publish(FakeGitHub(reject=3).github, result(finding()), Config())


def test_rejected_positions_fall_back_to_the_body():
    fake = FakeGitHub(reject=1)
    publish(fake.github, result(finding()), Config())
    assert len(fake.writes) == 2
    assert fake.writes[1][2]["comments"] == []
    assert "**Impact:** Checkout fails" in fake.writes[1][2]["body"]


def test_writes_are_not_retried():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(502, json={})

    github = GitHub("acme/shop", "t", client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(GitHubError):
        github.request("POST", "pulls/7/reviews", json={})
    assert len(calls) == 1


def test_nothing_reviewed_publishes_nothing():
    fake = FakeGitHub()
    assert publish(fake.github, result(files_reviewed=[]), Config()) == ""
    assert fake.writes == []


@pytest.mark.parametrize(
    ("event", "fork", "permission", "allowed"),
    [
        ("pull_request", False, "read", True),
        ("pull_request", True, "admin", False),
        ("workflow_dispatch", True, "read", True),
        ("issue_comment", True, "write", True),
        ("issue_comment", False, "read", False),
        ("pull_request_target", False, "admin", False),
    ],
)
def test_who_may_start_a_review(event, fork, permission, allowed):
    fake = FakeGitHub(fork=fork, permission=permission)
    pr, reason = resolve(fake.github, 7, event, "someone")
    assert (pr is not None) is allowed
    assert bool(reason) is not allowed


def test_repository_and_user_names_are_checked():
    with pytest.raises(GitHubError):
        GitHub("../evil", "t")
    assert not FakeGitHub(permission="admin").github.can_write("a/../b")
