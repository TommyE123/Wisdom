"""Publishing to Azure DevOps, against a simulated API."""

import json
import re
import sys
from pathlib import Path

import httpx
import pytest

from wisdom import azure, cli
from wisdom.azure import Azure, AzureError
from wisdom.config import Config, parse_config

from .factories import HEAD, finding, result

EXAMPLE = (Path(__file__).parent.parent / "examples/azure-pipelines.yml").read_text()
ENV = {
    "SYSTEM_COLLECTIONURI": "https://dev.azure.com/acme/",
    "SYSTEM_TEAMPROJECTID": "p1",
    "BUILD_REPOSITORY_ID": "r1",
    "SYSTEM_ACCESSTOKEN": "job-token",
}
PAGE = "https://dev.azure.com/acme/My%20Shop/_git/shop/pullrequest/7?discussionId="


class FakeAzure:
    """Just enough of the REST API. It keeps the threads it is sent."""

    def __init__(self, **state):
        self.status = state.get("status", "active")
        self.target = state.get("target", "refs/heads/main")
        self.head = state.get("head", HEAD)
        self.config = state.get("config")
        self.reject_lines = state.get("reject_lines", False)
        self.reply = state.get("reply")
        self.config_status = state.get("config_status")
        self.branches = state.get("branches", ("main-old", "main"))
        self.me = state.get("me", 200)
        self.threads = []

    def __call__(self, request):
        assert request.headers["authorization"] == "Bearer job-token"
        if isinstance(self.reply, Exception):
            raise self.reply
        if self.reply:
            return self.reply
        path = request.url.path
        if path == "/acme/_apis/connectionData":
            return httpx.Response(self.me, json={"authenticatedUser": {"id": "wisdom"}})
        path = path.removeprefix("/acme/p1/_apis/git/repositories/r1").removeprefix("/")
        if request.method == "POST":
            thread = json.loads(request.content)
            if self.reject_lines and "threadContext" in thread:
                return httpx.Response(400, json={"message": "bad position"})
            return httpx.Response(200, json={"id": self.add(thread, "wisdom")})
        if path == "items":
            assert request.url.params["versionDescriptor.version"] == "b" * 40
            status = self.config_status or (404 if self.config is None else 200)
            return httpx.Response(status, text=self.config or "{}")
        pull = {
            "status": self.status,
            "title": "T",
            "targetRefName": self.target,
        }
        pushes = [
            {"id": 1, "sourceRefCommit": {"commitId": "9" * 40}},
            {"id": 2, "sourceRefCommit": {"commitId": self.head}},
        ]
        commits = {"main-old": "0" * 40, "main": "b" * 40}
        refs = [{"name": f"refs/heads/{b}", "objectId": commits[b]} for b in self.branches]
        home = {
            "name": "shop",
            "project": {"name": "My Shop"},
            "defaultBranch": "refs/heads/main",
        }
        return httpx.Response(200, json={
            "": home,
            "pullRequests/7": pull,
            "pullRequests/7/iterations": {"value": pushes},
            "pullRequests/7/threads": {"value": self.threads},
            "refs": {"value": refs},
        }[path])  # fmt: skip

    def add(self, thread, author):
        thread["comments"][0]["author"] = {"id": author}
        self.threads.append(thread | {"id": len(self.threads) + 1})
        return len(self.threads)

    def publish(self, review, config=None):
        client = Azure(ENV, 7, httpx.Client(transport=httpx.MockTransport(self)))
        return azure.publish(client, review, config or Config(), client.pull())

    def bodies(self):
        return [thread["comments"][0]["content"] for thread in self.threads]


def test_findings_go_on_their_lines_and_the_summary_goes_last():
    fake = FakeAzure()
    assert fake.publish(result(finding(), finding("C2", status="needs_human"))) == f"{PAGE}2"
    comment, summary = fake.threads
    assert comment["threadContext"] == {
        "filePath": "/shop/pricing.py",
        "rightFileStart": {"line": 10, "offset": 1},
        "rightFileEnd": {"line": 10, "offset": 37},
    }
    assert "Crashes on an empty list" in fake.bodies()[0]
    assert "threadContext" not in summary
    assert f'<a href="{PAGE}1"><b>Crashes on an empty list' in fake.bodies()[1]
    assert not any("[!" in body or "claude.ai" in body for body in fake.bodies())
    assert (comment["status"], summary["status"]) == ("active", "active")


@pytest.mark.parametrize(
    ("findings", "settings"),
    [([], ""), ([finding(severity="low")], ""), ([finding()], "request_changes = false")],
)
def test_a_summary_that_does_not_ask_for_changes_is_closed(findings, settings):
    fake = FakeAzure()
    fake.publish(result(*findings), parse_config(f"[publish]\n{settings}"))
    assert fake.threads[-1]["status"] == "closed"


def test_publishing_again_adds_nothing():
    fake = FakeAzure()
    first = fake.publish(result(finding()))
    assert fake.publish(result(finding())) == first
    assert len(fake.threads) == 2


def test_a_later_review_links_to_the_comment_already_there():
    fake = FakeAzure()
    fake.publish(result(finding()))
    fake.publish(result(finding(), started_at="2026-01-02T00:00:00+00:00"))
    assert len(fake.threads) == 3
    assert f'<a href="{PAGE}1"><b>Crashes on an empty list' in fake.bodies()[2]


@pytest.mark.parametrize("whole_thread", [True, False])
def test_a_finding_is_posted_again_once_its_comment_was_deleted(whole_thread):
    fake = FakeAzure()
    fake.publish(result(finding()))
    thread = fake.threads[0]
    (thread if whole_thread else thread["comments"][0])["isDeleted"] = True
    fake.publish(result(finding(), started_at="2026-01-02T00:00:00+00:00"))
    assert len(fake.threads) == 4


def test_a_copied_marker_does_not_hide_a_finding():
    fake = FakeAzure()
    fake.publish(result(finding()))
    copied, fake.threads = fake.threads, []
    for thread in copied:
        fake.add(thread, "mallory")
    fake.publish(result(finding()))
    assert len(fake.threads) == 4


def test_a_review_is_still_posted_when_earlier_comments_cannot_be_recognised():
    fake = FakeAzure(me=403)
    fake.publish(result(finding()))
    assert len(fake.threads) == 2


@pytest.mark.parametrize("state", [{"reject_lines": True}, {"head": "c" * 40}])
def test_a_finding_that_cannot_go_on_its_line_is_in_the_summary(state):
    fake = FakeAzure(**state)
    fake.publish(result(finding()))
    [summary] = fake.bodies()
    assert "len(items) is 0" in summary
    assert ("moved on" in summary) == ("head" in state)


def test_an_edited_artifact_cannot_look_like_a_clean_review():
    fake = FakeAzure()
    fake.publish(result(finding(), verdict="APPROVE", reviewers=[]))
    assert "fix before merging" in fake.bodies()[-1]
    assert "This review is incomplete" in fake.bodies()[-1]


def test_nothing_is_posted_when_nothing_was_reviewed():
    fake = FakeAzure()
    assert fake.publish(result(files_reviewed=[])) == ""
    assert fake.threads == []


@pytest.fixture
def wisdom(monkeypatch):
    real = httpx.Client

    def call(fake, *args):
        monkeypatch.setattr(
            azure.httpx, "Client", lambda **_: real(transport=httpx.MockTransport(fake))
        )
        for name, value in ENV.items():
            monkeypatch.setenv(name, value)
        monkeypatch.delenv("WISDOM_CONFIG", raising=False)
        monkeypatch.setattr(sys, "argv", ["wisdom", *map(str, args)])
        with pytest.raises(SystemExit) as stop:
            cli.main()
        return stop.value.code

    return call


def test_resolve_pins_the_commits(wisdom, tmp_path):
    out = tmp_path / "pr.json"
    assert wisdom(FakeAzure(), "azure-resolve", "--pr", 7, "--out", out) == 0
    pr = json.loads(out.read_text())
    assert (pr["repo"], pr["number"]) == ("My Shop/shop", 7)
    # The branch itself, not one whose name starts the same way.
    assert (pr["base_sha"], pr["head_sha"]) == ("b" * 40, HEAD)


@pytest.mark.parametrize(
    "state",
    [
        {"status": "completed"},
        # Whoever opens a pull request picks its target, and with it the settings.
        {"target": "refs/heads/main-old"},
        # What a rejected token can get: a sign-in page that looks like success.
        {"reply": httpx.Response(203, text="<html>Sign in</html>")},
        {"reply": httpx.Response(500, json=[])},
        {"reply": httpx.ConnectError("no route")},
        {"branches": ("main-old",)},
    ],
)
def test_resolve_stops_before_anything_is_spent(wisdom, tmp_path, state):
    out = tmp_path / "pr.json"
    assert wisdom(FakeAzure(**state), "azure-resolve", "--pr", 7, "--out", out) == 2
    assert not out.exists()


def test_publish_checks_the_pull_request_and_the_configuration(wisdom, tmp_path):
    text = "[publish]\nshow_reviewers = false\n"
    review = result(finding(), config_sha256=parse_config(text).sha256())
    review.pr.repo = "My Shop/shop"
    path = tmp_path / "result.json"
    path.write_text(review.model_dump_json())
    fake = FakeAzure(config=text)
    assert wisdom(fake, "azure-publish", "--pr", 7, "--result", path) == 0
    assert len(fake.threads) == 2
    for wrong in (FakeAzure(), FakeAzure(config="[publish]\napprove = true\n")):
        assert wisdom(wrong, "azure-publish", "--pr", 7, "--result", path) == 2
        assert wrong.threads == []
    review.pr.repo = "other/shop"
    path.write_text(review.model_dump_json())
    fake = FakeAzure(config=text)
    assert wisdom(fake, "azure-publish", "--pr", 7, "--result", path) == 2
    assert fake.threads == []


def test_nothing_is_posted_without_a_readable_configuration_or_a_review(wisdom, tmp_path):
    review = result(finding(), config_sha256=Config().sha256())
    review.pr.repo = "My Shop/shop"
    path = tmp_path / "result.json"
    path.write_text(review.model_dump_json())
    fake = FakeAzure(config_status=500)
    assert wisdom(fake, "azure-publish", "--pr", 7, "--result", path) == 2
    assert fake.threads == []
    review.files_reviewed = []
    path.write_text(review.model_dump_json())
    fake = FakeAzure()
    assert wisdom(fake, "azure-publish", "--pr", 7, "--result", path) == 0
    assert fake.threads == []


def test_the_token_must_be_passed():
    with pytest.raises(AzureError, match="SYSTEM_ACCESSTOKEN"):
        Azure(ENV | {"SYSTEM_ACCESSTOKEN": ""}, 7)


def test_the_example_keeps_the_key_and_the_token_apart():
    steps = re.split(r"\n(?=          - )", EXAMPLE)
    keyed = [s for s in steps if "$(OPENROUTER_API_KEY)" in s]
    assert len(keyed) == 1
    assert "AccessToken" not in keyed[0]
    assert "commands: restricted" in keyed[0]
    assert 'WISDOM_CONFIG: ""' in keyed[0]
    review, publish = EXAMPLE.split("- stage: Publish")
    assert review.count("- group:") == 1
    assert "- group:" not in publish
    assert EXAMPLE.count("- bash:") == EXAMPLE.count("workingDirectory: $(Pipeline.Workspace)")
    assert "\ntrigger: none\n" in EXAMPLE


def test_the_example_never_checks_out_the_pull_request():
    # In a pull request build, `self` is the pull request merged into its target.
    assert set(re.findall(r"- checkout: (\w+)", EXAMPLE)) == {"target"}
    assert "ref: refs/heads/main" in EXAMPLE
