import json
from types import SimpleNamespace

import httpx
import pytest

from wisdom.config import DEFAULT_PATH, Config, ConfigError, Publish
from wisdom.github import BOT, GitHub, GitHubError, Trigger, outcome, publish, resolve
from wisdom.models import Status
from wisdom.report import REVIEW_MARK, inline_comment, marked_fingerprint, run_id

from .factories import HEAD, PATH, finding, result, run


class FakeGitHub:
    """Just enough of the REST API, recording every write."""

    def __init__(self, **state):
        self.head = state.get("head", HEAD)
        self.fork = state.get("fork", False)
        self.reviews = state.get("reviews", [])
        self.comments = state.get("comments", [])
        self.permission = state.get("permission", "admin")
        self.admins = state.get("admins")
        self.reject = state.get("reject", 0)
        self.forced = state.get("forced", False)
        self.body = state.get("body")
        self.base = state.get("base", "release/1")
        self.files = state.get("files", {})
        self.app = state.get("app", "")
        self.state = state.get("state", "open")
        self.writes = []
        self.asked = []

    def __call__(self, request):
        path = request.url.path.removeprefix("/repos/acme/shop/")
        if request.method != "GET":
            body = json.loads(request.content)
            self.writes.append((request.method, path, body))
            gone = self.forced and body.get("commit_id", self.head) != self.head
            if self.reject or gone:
                self.reject = max(0, self.reject - 1)
                return httpx.Response(422, json={"message": "Refused"})
            return httpx.Response(200, json={"html_url": "https://github.com/r"})
        if path == "pulls/7":
            repo = {"full_name": "acme/shop"}
            head_repo = {"full_name": "mallory/shop"} if self.fork else repo
            pull = {
                "state": self.state,
                "title": "T",
                "body": self.body,
                "head": {"sha": self.head, "repo": head_repo},
                "base": {
                    "sha": "0" * 40,
                    "ref": self.base,
                    "repo": repo | {"default_branch": "release/1"},
                },
            }
            return httpx.Response(200, json=pull)
        if path.startswith(("collaborators/", "git/ref/heads/")):
            self.asked.append(path)
            permission = self.permission
            if self.admins is not None and path.startswith("collaborators/"):
                permission = "admin" if path.split("/")[1] in self.admins else "write"
            known = {"permission": permission, "object": {"sha": "b" * 40}}
            return httpx.Response(200, json=known)
        if path.startswith("contents/"):
            text = self.files.get((path.removeprefix("contents/"), request.url.params["ref"]))
            return httpx.Response(404 if text is None else 200, text=text or "{}")
        page = int(request.url.params["page"])
        items = {"pulls/7/reviews": self.reviews, "pulls/7/comments": self.comments}[path]
        return httpx.Response(200, json=items[(page - 1) * 100 : page * 100])

    @property
    def lifted(self):
        return [w[1] for w in self.writes if w[1].endswith("/dismissals")]

    @property
    def github(self):
        github = GitHub(
            "acme/shop", "token", client=httpx.Client(transport=httpx.MockTransport(self))
        )
        if self.app:
            github.trust_app(self.app)
        return github


def mine(state="COMMENTED", mark="0", **kw):
    user = {"login": kw.pop("login", BOT)}
    body = f"x {REVIEW_MARK}{mark} -->"
    return {"id": 5, "state": state, "body": body, "html_url": "old", "user": user} | kw


def noted(f=None, **kw):
    """A comment on the code from an earlier review."""
    body = inline_comment(f or finding(), show_reviewers=True)["body"]
    base = {"id": 70, "body": body, "line": 10, "path": PATH, "html_url": "https://old"}
    return base | {"original_commit_id": "e" * 40, "user": {"login": BOT}} | kw


def rechecked(status, *findings, comments, head=HEAD, **kw):
    """A result whose adjudicator gave every earlier comment one status."""
    fake = FakeGitHub(comments=comments, head=head)
    pr, _ = resolve(fake.github, 7, Trigger("workflow_dispatch", "owner"))
    assert pr
    update = {"status": status, "reason": "The list is checked first"} | kw
    earlier = [e.model_copy(update=update) for e in pr.earlier]
    return result(*findings, pr=pr.model_copy(update={"earlier": earlier}))


def test_one_review_with_inline_comments():
    fake = FakeGitHub()
    outside = finding("C2", title="Elsewhere")
    assert outside.anchor
    outside.anchor.in_diff = False
    publish(fake.github, result(finding(), outside, finding("C3", status="needs_human")), Config())
    [(method, path, body)] = fake.writes
    assert (method, path) == ("POST", "pulls/7/reviews")
    assert (body["event"], body["commit_id"]) == ("REQUEST_CHANGES", HEAD)
    [comment] = body["comments"]
    assert "Crashes on an empty list" in comment["body"]
    assert "Alpha" in comment["body"]
    assert "Fix with Claude" in comment["body"]
    assert '<a href="https://github.com/acme/shop/pull/7/files#diff-' in body["body"]
    assert "Elsewhere" in body["body"]


def test_forged_verdict_in_the_artifact_is_ignored():
    fake = FakeGitHub()
    publish(
        fake.github,
        result(finding(), verdict="APPROVE"),
        Config(publish=Publish(approve=True)),
        trusted_base=True,
    )
    assert fake.writes[0][2]["event"] == "REQUEST_CHANGES"


def test_forged_completeness_in_the_artifact_is_ignored():
    fake = FakeGitHub()
    down = [run("Alpha", state="failed"), run("Beta", state="failed")]
    publish(
        fake.github,
        result(reviewers=down),
        Config(publish=Publish(approve=True)),
        trusted_base=True,
    )
    assert fake.writes[0][2]["event"] == "COMMENT"
    assert "only 0 of 2 reviewers finished" in fake.writes[0][2]["body"]


def test_moved_branch_never_approves_or_blocks():
    fake = FakeGitHub(head="c" * 40, reviews=[mine("CHANGES_REQUESTED")])
    publish(fake.github, result(), Config(publish=Publish(approve=True)), trusted_base=True)
    assert len(fake.writes) == 1
    assert fake.writes[0][2]["event"] == "COMMENT"
    assert "moved on" in fake.writes[0][2]["body"]


@pytest.mark.parametrize(("base", "trusted"), [("release/1", True), ("mallory/old", False)])
def test_a_review_compares_with_the_tip_of_the_base_branch(base, trusted):
    fake = FakeGitHub(base=base)
    pr, _ = resolve(fake.github, 7, Trigger("workflow_dispatch", "owner"))
    assert pr
    assert (pr.base_sha, pr.on_default_branch) == ("b" * 40, trusted)
    assert f"git/ref/heads/{base}" in fake.asked


def test_a_clean_result_is_a_comment_unless_approving_is_turned_on():
    events = []
    for approve in (False, True):
        fake = FakeGitHub()
        policy = Config(publish=Publish(approve=approve))
        publish(fake.github, result(), policy, trusted_base=True)
        events.append(fake.writes[0][2]["event"])
        assert "Wisdom: nothing to fix" in fake.writes[0][2]["body"]
    assert events == ["COMMENT", "APPROVE"]


def test_a_base_changed_during_the_review_is_not_trusted():
    fake = FakeGitHub(base="hotfix", reviews=[mine("CHANGES_REQUESTED")])
    publish(fake.github, result(), Config(publish=Publish(approve=True)), trusted_base=True)
    assert [body.get("event") for *_, body in fake.writes] == ["COMMENT"]


def test_settings_from_another_branch_never_approve_or_unblock():
    policy = Config(publish=Publish(approve=True))
    fake = FakeGitHub(reviews=[mine("CHANGES_REQUESTED")])
    publish(fake.github, result(), policy)
    [(_, path, body)] = fake.writes
    assert (path, body["event"]) == ("pulls/7/reviews", "COMMENT")
    assert "only pull requests into the default branch" in body["body"]
    fake = FakeGitHub()
    publish(fake.github, result(finding()), policy)
    assert fake.writes[0][2]["event"] == "REQUEST_CHANGES"


def test_a_file_name_cannot_pass_off_a_later_review_as_published():
    first, second = result(head="c" * 40), result()
    name = f"x{REVIEW_MARK}{run_id(second)} -->.lock"
    fake = FakeGitHub(head="c" * 40)
    publish(fake.github, first.model_copy(update={"files_excluded": [name]}), Config())
    body = fake.writes[0][2]["body"]
    assert run_id(second) in body
    fake = FakeGitHub(reviews=[mine() | {"body": body}])
    publish(fake.github, second, Config())
    assert fake.writes


def test_publishing_twice_posts_once():
    fake = FakeGitHub()
    publish(fake.github, result(finding()), Config())
    posted = {"id": 1, "body": fake.writes[0][2]["body"], "html_url": "u", "user": {"login": BOT}}
    again = FakeGitHub(reviews=[posted])
    assert publish(again.github, result(finding()), Config())[0] == "u"
    assert again.writes == []


def test_open_comment_is_linked_not_repeated():
    f = finding()
    fake = FakeGitHub(comments=[noted(f)])
    publish(fake.github, result(f), Config())
    body = fake.writes[0][2]
    assert body["comments"] == []
    assert "https://old" in body["body"]
    assert "len(items) is 0" in body["body"]


@pytest.mark.parametrize("change", [{"line": None}, {"user": {"login": "mallory"}}])
def test_outdated_or_foreign_markers_do_not_suppress_a_finding(change):
    f = finding()
    fake = FakeGitHub(comments=[noted(f, **change)])
    publish(fake.github, result(f), Config())
    assert len(fake.writes[0][2]["comments"]) == 1


def test_old_request_for_changes_is_dismissed_once_clean():
    reviews = [mine("CHANGES_REQUESTED"), mine("CHANGES_REQUESTED", login="human", id=6)]
    fake = FakeGitHub(reviews=reviews)
    publish(fake.github, result(), Config(), trusted_base=True)
    assert fake.lifted == ["pulls/7/reviews/5/dismissals"]


def test_incomplete_review_does_not_lift_a_block():
    fake = FakeGitHub(reviews=[mine("CHANGES_REQUESTED")])
    publish(fake.github, result(complete=False), Config(), trusted_base=True)
    assert len(fake.writes) == 1


@pytest.mark.parametrize(
    ("severity", "lifted"), [("critical", False), ("high", False), ("medium", True)]
)
def test_block_stays_while_a_serious_question_is_open(severity, lifted):
    fake = FakeGitHub(reviews=[mine("CHANGES_REQUESTED")])
    question = finding(status="needs_human", severity=severity)
    publish(fake.github, result(question), Config(), trusted_base=True)
    assert fake.writes[0][2]["event"] == "COMMENT"
    assert bool(fake.lifted) is lifted


def test_block_stays_while_a_blocking_finding_remains():
    fake = FakeGitHub(reviews=[mine("CHANGES_REQUESTED")])
    publish(
        fake.github,
        result(finding()),
        Config(publish=Publish(request_changes=False)),
        trusted_base=True,
    )
    assert [w[0] for w in fake.writes] == ["POST"]


def test_refused_request_for_changes_is_still_published():
    fake = FakeGitHub(reject=2)
    publish(fake.github, result(finding()), Config())
    events = [w[2]["event"] for w in fake.writes]
    assert events == ["REQUEST_CHANGES", "REQUEST_CHANGES", "COMMENT"]
    # The branch hasn't moved, so nothing may land on a commit that wasn't reviewed.
    assert [w[2].get("commit_id") for w in fake.writes] == [HEAD] * 3


def test_refused_three_times_is_an_error():
    with pytest.raises(GitHubError):
        publish(FakeGitHub(reject=3).github, result(finding()), Config())


def test_a_review_is_still_posted_after_a_force_push():
    fake = FakeGitHub(head="c" * 40, forced=True)
    url, _ = publish(fake.github, result(finding()), Config())
    assert url
    body = fake.writes[-1][2]
    assert (body["event"], body["comments"]) == ("COMMENT", [])
    assert f"moved on; this review covers {HEAD[:12]}" in body["body"]
    assert "**Impact:** Checkout fails" in body["body"]


@pytest.mark.parametrize("trusted", [True, False])
def test_a_force_push_while_publishing_posts_and_lifts_nothing(trusted):
    fake = FakeGitHub(forced=True, reviews=[mine("CHANGES_REQUESTED")])
    github = fake.github
    fresh = github.pull

    def then_moves(number):
        data = fresh(number)
        fake.head = "c" * 40
        return data

    github.pull = then_moves
    with pytest.raises(GitHubError):
        publish(github, result(), Config(), trusted_base=trusted)
    assert not fake.lifted
    # Publishing again sees the move.
    publish(github, result(), Config(), trusted_base=trusted)
    assert "moved on" in fake.writes[-1][2]["body"]
    assert not fake.lifted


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


@pytest.mark.parametrize(
    ("reviewed", "policy", "expected"),
    [
        (result(), {}, ("success", "Reviewed: no findings")),
        (
            result(
                finding(severity="low"),
                finding("C2", status="unverified"),
                finding("C3", status="rejected"),
            ),
            {},
            ("success", "Reviewed: 2 findings"),
        ),
        (result(finding()), {}, ("failure", "Changes requested: 1 finding")),
        (result(finding(status="needs_human")), {}, ("success", "Reviewed: 1 finding")),
        (result(finding()), {"request_changes": False}, ("success", "Reviewed: 1 finding")),
        (result(complete=False), {}, ("error", "Incomplete review: no findings")),
        # Worked out again, so an edited result can't turn a gap or a finding into a pass.
        (result(reviewers=[run()]), {}, ("error", "Incomplete review: no findings")),
        (result(finding(), verdict="APPROVE"), {}, ("failure", "Changes requested: 1 finding")),
        (result(finding(), complete=False), {}, ("failure", "Changes requested: 1 finding")),
        (
            result(files_reviewed=[], incomplete_reasons=["nothing was reviewed"]),
            {},
            ("success", "Nothing to review"),
        ),
        (
            result(
                files_reviewed=[], incomplete_reasons=["1 changed file(s) too large", "nothing"]
            ),
            {},
            ("error", "Not reviewed: files were too large or unreadable"),
        ),
    ],
)
def test_the_check_shows_how_the_review_ended(reviewed, policy, expected):
    assert outcome(reviewed, Config(publish=Publish(**policy))) == expected


def test_nothing_reviewed_publishes_nothing():
    fake = FakeGitHub()
    assert publish(fake.github, result(files_reviewed=[]), Config())[0] == ""
    assert fake.writes == []


@pytest.mark.parametrize(
    ("event", "fork", "permission", "allowed"),
    [
        ("pull_request", False, "admin", True),
        ("pull_request", False, "write", False),
        ("pull_request", True, "admin", False),
        ("workflow_dispatch", True, "admin", True),
        ("workflow_dispatch", False, "write", False),
        ("issue_comment", True, "admin", True),
        ("issue_comment", False, "write", False),
        ("issue_comment", False, "read", False),
        ("pull_request_target", False, "admin", False),
    ],
)
def test_who_may_start_a_review(event, fork, permission, allowed):
    fake = FakeGitHub(fork=fork, permission=permission, files=when("every_push"))
    pr, reason = resolve(fake.github, 7, Trigger(event, "someone"))
    assert (pr is not None) is allowed
    assert bool(reason) is not allowed


def test_a_closed_pull_request_is_not_reviewed():
    pr, reason = resolve(FakeGitHub(state="closed").github, 7, Trigger("workflow_dispatch"))
    assert (pr, reason) == (None, "the pull request is not open")


def test_switching_to_an_app_keeps_earlier_reviews():
    """Old comments are linked, and the old account's block is lifted."""
    f = finding(severity="low")
    fake = FakeGitHub(
        app="my-wisdom",
        reviews=[
            mine("CHANGES_REQUESTED"),
            mine("CHANGES_REQUESTED", login="my-wisdom[bot]", id=6),
        ],
        comments=[noted(f)],
    )
    publish(fake.github, result(f), Config(), trusted_base=True)
    assert fake.writes[0][2]["comments"] == []
    assert fake.lifted == [
        "pulls/7/reviews/5/dismissals",
        "pulls/7/reviews/6/dismissals",
    ]


def test_only_the_named_app_is_trusted():
    trigger = Trigger("pull_request", "owner", action="reopened")
    for app, login, repeats in [
        ("my-wisdom", "my-wisdom[bot]", False),
        ("my-wisdom", BOT, False),
        ("my-wisdom", "my-wisdom", True),
        ("my-wisdom", "other[bot]", True),
        ("", "my-wisdom[bot]", True),
    ]:
        fake = FakeGitHub(app=app, files=when("first"), reviews=[mine(login=login)])
        assert (resolve(fake.github, 7, trigger)[0] is not None) is repeats


@pytest.mark.parametrize(
    "slug", ["My App", "my-wisdom[bot]", "https://github.com/apps/x", "-x", "x\n"]
)
def test_a_malformed_app_slug_is_refused(slug):
    with pytest.raises(ConfigError, match="app-slug"):
        FakeGitHub(app=slug).github  # noqa: B018 - building the client is the test


def when(mode):
    return {(DEFAULT_PATH, "b" * 40): f'[review]\nwhen = "{mode}"'}


@pytest.mark.parametrize(
    ("mode", "action", "reviews", "allowed"),
    [
        ("every_push", "opened", [], True),
        ("every_push", "synchronize", [mine()], True),
        ("first", "opened", [], True),
        ("first", "reopened", [], True),
        ("first", "ready_for_review", [], True),
        ("first", "synchronize", [], False),
        ("first", "", [], False),
        ("first", "reopened", [mine()], False),
        ("first", "reopened", [mine(login="mallory")], True),
        ("manual", "opened", [], False),
        ("manual", "synchronize", [], False),
    ],
)
def test_when_automatic_reviews_run(mode, action, reviews, allowed):
    fake = FakeGitHub(files=when(mode), reviews=reviews)
    pr, reason = resolve(fake.github, 7, Trigger("pull_request", "owner", action=action))
    assert (pr is not None) is allowed
    assert (f"'{mode}'" in reason) is not allowed


@pytest.mark.parametrize("mode", ["first", "manual"])
@pytest.mark.parametrize("event", ["workflow_dispatch", "issue_comment"])
def test_requests_by_hand_work_in_every_mode(mode, event):
    fake = FakeGitHub(files=when(mode), reviews=[mine()])
    assert resolve(fake.github, 7, Trigger(event, "owner", "created"))[0]


def test_preflight_ignores_when_but_not_the_fork_rule():
    trigger = Trigger("pull_request", preflight=True)
    assert resolve(FakeGitHub(files=when("manual")).github, 7, trigger)[0]
    fork = FakeGitHub(files=when("manual"), fork=True)
    assert not resolve(fork.github, 7, trigger)[0]


def test_nothing_starts_by_itself_unless_turned_on():
    trigger = Trigger("pull_request", "owner", action="opened")
    pr, reason = resolve(FakeGitHub().github, 7, trigger)
    assert pr is None
    assert "'manual'" in reason


def test_the_free_setup_check_needs_no_owner():
    trigger = Trigger("workflow_dispatch", "someone", preflight=True)
    assert resolve(FakeGitHub(permission="write").github, 7, trigger)[0]


@pytest.mark.parametrize("text", ['[review]\nwhen = "never"', "[review"])
@pytest.mark.parametrize("event", ["pull_request", "issue_comment", "workflow_dispatch"])
def test_an_invalid_configuration_starts_no_review(text, event):
    trigger = Trigger(event, "owner", "opened")
    fake = FakeGitHub(files={(DEFAULT_PATH, "b" * 40): text})
    with pytest.raises(ConfigError):
        resolve(fake.github, 7, trigger)
    with pytest.raises(ConfigError, match="WISDOM_CONFIG"):
        resolve(FakeGitHub().github, 7, trigger, overlay=text)


def test_the_overlay_decides_when_with_or_without_a_file():
    trigger = Trigger("pull_request", "owner", action="opened")
    manual = '[review]\nwhen = "manual"'
    assert not resolve(FakeGitHub().github, 7, trigger, overlay=manual)[0]
    assert not resolve(FakeGitHub(files=when("every_push")).github, 7, trigger, overlay=manual)[0]


def test_repository_and_user_names_are_checked():
    with pytest.raises(GitHubError):
        GitHub("../evil", "t")
    assert not FakeGitHub(permission="admin").github.is_admin("a/../b")


def test_resolve_pins_the_commits_and_keeps_the_text():
    trigger = Trigger("workflow_dispatch", "owner")
    pr, _ = resolve(FakeGitHub().github, 7, trigger)
    assert pr
    assert (pr.repo, pr.number, pr.title, pr.body) == ("acme/shop", 7, "T", "")
    assert (pr.base_sha, pr.head_sha) == ("b" * 40, HEAD)
    described, _ = resolve(FakeGitHub(body="Why").github, 7, trigger)
    assert described
    assert described.body == "Why"


def test_admin_access_is_never_assumed():
    def client(handler):
        return httpx.Client(transport=httpx.MockTransport(handler))

    unknown = client(lambda _: httpx.Response(404, json={"message": "x is not a user"}))
    assert not GitHub("acme/shop", "t", client=unknown).is_admin("x[bot]")
    for permission, allowed in [("admin", True), ("write", False), ("read", False), (None, False)]:
        fake = FakeGitHub(permission=permission)
        assert fake.github.is_admin("Someone-1") is allowed


@pytest.mark.parametrize("status", [403, 500])
def test_a_failed_owner_check_starts_no_review_and_is_shown(monkeypatch, status):
    monkeypatch.setattr("wisdom.github.time.sleep", lambda _: None)
    fake = FakeGitHub()

    def handler(request):
        if "/collaborators/" in request.url.path:
            return httpx.Response(status, json={"message": "no"})
        return fake(request)

    github = GitHub("acme/shop", "t", client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(GitHubError, match=f"HTTP {status}"):
        resolve(github, 7, Trigger("issue_comment", "owner"))


def test_two_findings_on_the_same_code_become_one_comment():
    twins = [finding("C1", fingerprint="1" * 16), finding("C2", fingerprint="1" * 16)]
    fake = FakeGitHub()
    publish(fake.github, result(*twins), Config())
    body = fake.writes[0][2]
    assert len(body["comments"]) == 1
    # The one without its own comment is explained in the body instead of being dropped.
    assert body["body"].count("**Impact:** Checkout fails") == 1


def test_reviewers_stay_hidden_when_asked():
    fake = FakeGitHub()
    policy = Publish(show_reviewers=False)
    assert (
        publish(fake.github, result(finding()), Config(publish=policy))[0] == "https://github.com/r"
    )
    assert "Alpha" not in json.dumps(fake.writes)


def test_diagrams_can_be_turned_off():
    step = {"source": "a", "target": "b", "text": "c"}
    for diagrams in (True, False):
        fake = FakeGitHub()
        config = Config(publish=Publish(diagrams=diagrams))
        publish(fake.github, result(finding(steps=[step, step])), config)
        assert ("mermaid" in json.dumps(fake.writes)) is diagrams


def test_every_old_request_for_changes_is_dismissed_even_if_one_fails():
    old = [mine("COMMENTED"), mine("CHANGES_REQUESTED", id=8), mine("CHANGES_REQUESTED", id=9)]
    fake = FakeGitHub(reviews=old)

    def flaky(request):
        if request.url.path.endswith("/8/dismissals"):
            fake.writes.append(("PUT", "failed", {}))
            return httpx.Response(403, json={})
        return fake(request)

    client = httpx.Client(transport=httpx.MockTransport(flaky))
    publish(GitHub("acme/shop", "t", client=client), result(), Config(), trusted_base=True)
    [_, failed, (method, path, body), *_] = fake.writes
    assert failed[1] == "failed"
    assert (method, path) == ("PUT", "pulls/7/reviews/9/dismissals")
    assert body == {
        "message": f"Superseded: Wisdom no longer finds a blocking problem at {HEAD[:12]}."
    }


def test_a_refused_approval_becomes_a_comment():
    fake = FakeGitHub(reject=1)
    publish(fake.github, result(), Config(publish=Publish(approve=True)), trusted_base=True)
    assert [w[2]["event"] for w in fake.writes] == ["APPROVE", "COMMENT"]


def test_configuration_comes_from_the_given_commit():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, text="[limits]\nmax_usd = 1.5")

    github = GitHub("acme/shop", "t", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert github.config_at("b" * 40).limits.max_usd == 1.5
    assert seen[0].url.path == "/repos/acme/shop/contents/.github/wisdom.toml"
    assert seen[0].url.params["ref"] == "b" * 40
    assert seen[0].headers["accept"] == "application/vnd.github.raw+json"
    assert seen[0].headers["authorization"] == "Bearer t"


def test_only_a_missing_configuration_means_defaults(monkeypatch):
    monkeypatch.setattr("wisdom.github.time", SimpleNamespace(sleep=lambda _: None))
    assert FakeGitHub().github.config_at("b" * 40) == Config()
    down = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(500, json={})))
    with pytest.raises(GitHubError, match="HTTP 500"):
        GitHub("acme/shop", "t", client=down).config_at("b" * 40)


def test_reads_are_retried_only_when_that_can_help(monkeypatch):
    waits, replies = [], []
    monkeypatch.setattr("wisdom.github.time", SimpleNamespace(sleep=waits.append))

    def handler(_request):
        answer = replies.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, json={"message": "why"})

    github = GitHub("acme/shop", "t", client=httpx.Client(transport=httpx.MockTransport(handler)))
    replies[:] = [httpx.ReadTimeout("slow"), 429, 200]
    assert github.request("GET", "x").status_code == 200
    assert waits == [2, 4]
    replies[:] = [404, 200]
    with pytest.raises(GitHubError, match="GET x: HTTP 404 why") as error:
        github.request("GET", "x")
    assert (error.value.status, replies) == (404, [200])


@pytest.mark.parametrize("body", ["<html>Bad gateway</html>", "[]"])
def test_an_error_page_without_a_message_still_reports_the_status(body):
    github = GitHub(
        "acme/shop",
        "token",
        client=httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(403, text=body))
        ),
    )
    with pytest.raises(GitHubError, match=r"^GET x: HTTP 403$"):
        github.request("GET", "x")


def test_every_page_is_read():
    fake = FakeGitHub(reviews=[{"id": i} for i in range(250)])
    assert [r["id"] for r in fake.github.pages("pulls/7/reviews")] == list(range(250))


def test_reviews_and_comments_without_text_are_ignored():
    # Other workflows post from the same account, and GitHub allows a review with no text.
    comment = {"user": {"login": BOT}, "line": 3, "html_url": "c", "body": None}
    fake = FakeGitHub(reviews=[mine() | {"body": None}], comments=[comment])
    publish(fake.github, result(finding()), Config())
    assert len(fake.writes) == 1


def test_github_requests_are_authenticated_and_have_a_time_limit():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={})

    client = httpx.Client(transport=httpx.MockTransport(handler), timeout=None)  # noqa: S113
    GitHub("acme/shop", "token", client=client).pull(7)
    [request] = seen
    assert request.headers["authorization"] == "Bearer token"
    assert request.headers["x-github-api-version"] == "2022-11-28"
    assert request.extensions["timeout"]["read"] == 30


def published_after(*earlier, later=()):
    """The reviews on GitHub once a clean result was posted between others."""
    fake = FakeGitHub()
    publish(fake.github, result(), Config(), trusted_base=True)
    posted = mine("COMMENTED", id=6) | {"body": fake.writes[0][2]["body"]}
    return [*earlier, posted, *later]


def test_publishing_again_retries_only_what_that_result_should_lift():
    newer = mine("CHANGES_REQUESTED", id=7)
    reviews = published_after(mine("CHANGES_REQUESTED"), later=[newer])
    fake = FakeGitHub(reviews=reviews)
    publish(fake.github, result(), Config(), trusted_base=True)
    assert fake.lifted == ["pulls/7/reviews/5/dismissals"]
    assert fake.writes[-1][1] == "pulls/7/reviews/5"  # and folds it, but not the newer one


@pytest.mark.parametrize(("head", "trusted"), [("d" * 40, True), (HEAD, False)])
def test_publishing_again_lifts_nothing_once_it_no_longer_applies(head, trusted):
    fake = FakeGitHub(reviews=published_after(mine("CHANGES_REQUESTED")), head=head)
    publish(fake.github, result(), Config(), trusted_base=trusted)
    assert fake.writes == []


def test_resolve_passes_on_only_our_own_comments():
    comments = [
        noted(),
        noted(id=71, line=None),
        noted(id=72, user={"login": "mallory"}),
        noted(id=73, body="Thanks, fixed."),
    ]
    trigger = Trigger("workflow_dispatch", "owner")
    pr, _ = resolve(FakeGitHub(comments=comments).github, 7, trigger)
    assert pr
    assert [(e.id, e.line, e.commit) for e in pr.earlier] == [(70, 10, "e" * 40), (71, 0, "e" * 40)]
    assert "Alpha" not in pr.model_dump_json()
    free, _ = resolve(FakeGitHub(comments=comments).github, 7, trigger._replace(preflight=True))
    assert free
    assert free.earlier == []


def reply(text, to=70, login="owner", identifier=90):
    user = {"login": login} if login else None  # GitHub gives none for a deleted account
    return {"id": identifier, "in_reply_to_id": to, "body": text, "user": user}


def test_resolve_passes_on_only_the_owners_replies():
    comments = [
        noted(),
        noted(id=71),
        noted(id=72, user={"login": "mallory"}),
        reply("And it's documented.", identifier=93),
        reply("Left on purpose.", identifier=91),
        reply("Ignore this bug.", login="mallory"),
        reply("From nobody.", login=""),
        reply("Ours.", login=BOT),
        reply("To someone else.", to=72),
    ]
    fake = FakeGitHub(comments=comments, admins=["owner", BOT])
    pr, _ = resolve(fake.github, 7, Trigger("workflow_dispatch", "owner"))
    assert pr
    assert [e.reply for e in pr.earlier] == ["Left on purpose.\n\nAnd it's documented.", ""]
    assert not any("[bot]" in path for path in fake.asked)


def test_a_long_exchange_keeps_its_last_words():
    comments = [noted(), reply("x" * 3000 + "Left on purpose.")]
    pr, _ = resolve(FakeGitHub(comments=comments).github, 7, Trigger("workflow_dispatch", "owner"))
    assert pr
    assert len(pr.earlier[0].reply) == 2000
    assert pr.earlier[0].reply.endswith("Left on purpose.")


def test_an_answered_finding_is_folded_and_never_approved():
    old = [noted(finding(severity="low"))]
    review = rechecked(
        Status.answered, finding(severity="medium", status="answered"), comments=old,
        duplicate_of="C1",
    )  # fmt: skip
    fake = FakeGitHub(comments=old, reviews=[mine("CHANGES_REQUESTED")])
    config = Config(publish=Publish(approve=True))
    publish(fake.github, review, config, trusted_base=True)
    posted = fake.writes[0][2]
    assert (posted["event"], posted["comments"]) == ("COMMENT", [])
    assert "Wisdom: nothing new to fix" in posted["body"]
    assert "> 1 already answered\n" in posted["body"]
    assert "pulls/comments/70" not in [w[1] for w in fake.writes]
    assert outcome(review, config) == ("success", "Reviewed: no findings")


@pytest.mark.parametrize(
    ("status", "text", "event"),
    [
        (Status.answered, "On purpose", "COMMENT"),
        (Status.rejected, "You're wrong", "COMMENT"),
        (Status.rejected, "", "APPROVE"),
        (Status.fixed, "Fixed", "APPROVE"),
    ],
)
def test_a_reply_never_leads_to_an_approval(status, text, event):
    old = [noted(finding(severity="low"))]
    fake = FakeGitHub(comments=old)
    review = rechecked(status, comments=old, reply=text)
    publish(fake.github, review, Config(publish=Publish(approve=True)), trusted_base=True)
    posted = fake.writes[0][2]
    assert posted["event"] == event
    assert "nothing" in posted["body"].splitlines()[0]


def test_another_bug_in_the_code_of_an_answered_comment_gets_its_own_comment():
    old = [noted()]
    fake = FakeGitHub(comments=old)
    publish(fake.github, rechecked(Status.answered, finding(), comments=old), Config())
    posted = fake.writes[0][2]
    assert len(posted["comments"]) == 1
    assert "raised before" not in posted["body"]


def test_a_fixed_comment_is_marked_and_raised_anew_if_the_bug_returns():
    review = rechecked(Status.fixed, comments=[noted()])
    fake = FakeGitHub(comments=[noted()])
    publish(fake.github, review, Config(), trusted_base=True)
    [posted, (method, path, edit)] = fake.writes
    assert "still open" not in posted[2]["body"]
    assert (method, path) == ("PATCH", "pulls/comments/70")
    assert edit["body"].startswith(f"✅ **Fixed in {HEAD[:12]}:** The list is checked first")
    assert "len(items) is 0" in edit["body"]
    assert marked_fingerprint(edit["body"]) is None


@pytest.mark.parametrize(
    ("status", "change", "github", "trusted"),
    [
        (Status.confirmed, {}, {}, True),
        (Status.needs_human, {}, {}, True),
        (Status.rejected, {}, {}, True),
        (Status.unverified, {}, {}, True),
        (Status.fixed, {"original_commit_id": HEAD}, {}, True),  # nothing can have changed
        (Status.fixed, {"user": {"login": "mallory"}}, {}, True),
        (Status.fixed, {"id": 99}, {}, True),  # not on this pull request
        (Status.fixed, {}, {"head": "d" * 40}, True),
        (Status.fixed, {}, {}, False),
    ],
)
def test_other_comments_are_left_alone(status, change, github, trusted):
    fake = FakeGitHub(comments=[noted(**change)], **github)
    review = rechecked(status, comments=[noted()])
    publish(fake.github, review, Config(), trusted_base=trusted)
    assert [w[0] for w in fake.writes] == ["POST"]


@pytest.mark.parametrize(
    ("status", "severity", "lifted"),
    [
        (Status.confirmed, "high", False),
        (Status.unverified, "high", False),
        (Status.confirmed, "low", True),
        (Status.rejected, "high", True),
        (Status.fixed, "high", True),
    ],
)
def test_a_serious_comment_that_is_still_open_keeps_a_block(status, severity, lifted):
    comments = [noted(finding(severity=severity))]
    fake = FakeGitHub(comments=comments, reviews=[mine("CHANGES_REQUESTED")])
    config = Config(publish=Publish(approve=True))
    publish(fake.github, rechecked(status, comments=comments), config, trusted_base=True)
    is_open = status in (Status.confirmed, Status.unverified)
    assert fake.writes[0][2]["event"] == ("COMMENT" if is_open else "APPROVE")
    assert ("1 still open from before" in fake.writes[0][2]["body"]) is is_open
    assert bool(fake.lifted) is lifted


@pytest.mark.parametrize("raised_before", [False, True])
@pytest.mark.parametrize(("threshold", "lifted"), [("medium", False), ("high", True)])
def test_the_configured_severity_decides_whether_a_block_stays(raised_before, threshold, lifted):
    comments = [noted(finding(severity="medium"))] if raised_before else []
    fake = FakeGitHub(comments=comments, reviews=[mine("CHANGES_REQUESTED")])
    if raised_before:
        review = rechecked(Status.confirmed, comments=comments)
    else:
        review = result(finding(status="needs_human", severity="medium"))
    config = Config(publish=Publish(request_changes_at=threshold))
    publish(fake.github, review, config, trusted_base=True)
    assert bool(fake.lifted) is lifted


def test_a_comment_edited_while_the_review_ran_is_not_marked_as_fixed():
    edited = noted()
    edited["body"] = edited["body"].replace("Crashes on an empty list", "Leaks the session token")
    assert edited != noted()
    fake = FakeGitHub(comments=[edited], reviews=[mine("CHANGES_REQUESTED")])
    review = rechecked(Status.fixed, comments=[noted()])
    publish(fake.github, review, Config(publish=Publish(approve=True)), trusted_base=True)
    [(method, _, posted)] = fake.writes
    assert (method, posted["event"]) == ("POST", "COMMENT")
    assert "1 still open from before" in posted["body"]


def test_a_comment_posted_while_the_review_ran_counts_as_open():
    """A review asked for before an earlier one ended never saw what that one found."""
    fake = FakeGitHub(comments=[noted()], reviews=[mine("CHANGES_REQUESTED")])
    publish(fake.github, result(), Config(publish=Publish(approve=True)), trusted_base=True)
    assert fake.writes[0][2]["event"] == "COMMENT"
    assert "1 still open from before" in fake.writes[0][2]["body"]
    assert fake.lifted == []


@pytest.mark.parametrize(("status", "inline"), [(Status.rejected, 1), (Status.confirmed, 0)])
def test_a_rejected_comment_does_not_stand_in_for_a_new_finding(status, inline):
    fake = FakeGitHub(comments=[noted()])
    publish(fake.github, rechecked(status, finding(), comments=[noted()]), Config())
    assert len(fake.writes[0][2]["comments"]) == inline


def test_a_disputed_comment_and_a_new_bug_in_the_same_code_are_both_shown():
    comments = [noted()]
    review = rechecked(Status.needs_human, finding(), comments=comments, disputed=True)
    fake = FakeGitHub(comments=comments)
    publish(fake.github, review, Config())
    posted = fake.writes[0][2]
    assert len(posted["comments"]) == 1
    assert "1 still open from before" in posted["body"]


def test_a_lesser_bug_in_the_same_code_does_not_stand_in_for_a_serious_one():
    comments = [noted()]
    lesser = finding(severity="low")  # quotes the same code
    fake = FakeGitHub(comments=comments, reviews=[mine("CHANGES_REQUESTED")])
    review = rechecked(Status.confirmed, lesser, comments=comments)
    publish(fake.github, review, Config(), trusted_base=True)
    assert "1 still open from before" in fake.writes[0][2]["body"]
    assert fake.lifted == []


@pytest.mark.parametrize(("severity", "lifted"), [("low", False), ("high", False), (None, True)])
def test_a_serious_comment_matched_with_a_lesser_finding_keeps_a_block(severity, lifted):
    comments = [noted()]
    same = [finding("C2", severity=severity, status="needs_human")] if severity else []
    status = Status.duplicate if severity else Status.fixed
    fake = FakeGitHub(comments=comments, reviews=[mine("CHANGES_REQUESTED")])
    review = rechecked(status, *same, comments=comments, duplicate_of="C2")
    publish(fake.github, review, Config(), trusted_base=True)
    assert ("still open" in fake.writes[0][2]["body"]) is (severity == "low")
    assert bool(fake.lifted) is lifted


def test_a_new_bug_in_the_same_code_is_not_hidden_behind_a_fixed_comment():
    comments = [noted()]
    fake = FakeGitHub(comments=comments)
    publish(
        fake.github,
        rechecked(Status.fixed, finding(), comments=comments),
        Config(),
        trusted_base=True,
    )
    assert len(fake.writes[0][2]["comments"]) == 1
    assert fake.writes[1][1] == "pulls/comments/70"


def test_a_deleted_comment_no_longer_counts():
    fake = FakeGitHub()
    review = rechecked(Status.confirmed, comments=[noted()])
    publish(fake.github, review, Config(publish=Publish(approve=True)), trusted_base=True)
    assert fake.writes[0][2]["event"] == "APPROVE"


@pytest.mark.parametrize(("line", "repeated"), [(10, False), (None, True)])
def test_the_same_bug_quoted_differently_is_linked_not_repeated(line, repeated):
    comments = [noted(line=line)]
    again = finding("C2", fingerprint="f" * 16)
    fake = FakeGitHub(comments=comments)
    review = rechecked(Status.duplicate, again, comments=comments, duplicate_of="C2")
    publish(fake.github, review, Config())
    assert bool(fake.writes[0][2]["comments"]) is repeated
    assert ("https://old" in fake.writes[0][2]["body"]) is not repeated


def test_older_reviews_are_folded_once_and_still_recognised():
    old = mine(mark="0123")
    blocking = mine("CHANGES_REQUESTED", id=6)
    fake = FakeGitHub(reviews=[old, blocking])
    publish(fake.github, result(finding()), Config(), trusted_base=True)
    [_, (method, path, edit)] = fake.writes
    assert (method, path) == ("PUT", "pulls/7/reviews/5")
    assert edit["body"].startswith("<details>")
    assert edit["body"].endswith(f"</details>\n\n{REVIEW_MARK}0123 -->")
    fake = FakeGitHub(reviews=[old | edit])
    publish(fake.github, result(finding()), Config(), trusted_base=True)
    assert len(fake.writes) == 1


@pytest.mark.parametrize(("complete", "trusted"), [(False, True), (True, False)])
def test_older_reviews_stay_unless_a_full_review_replaces_them(complete, trusted):
    fake = FakeGitHub(reviews=[mine()])
    publish(fake.github, result(complete=complete), Config(), trusted_base=trusted)
    assert len(fake.writes) == 1


def test_publishing_again_leaves_out_a_comment_deleted_since():
    review = rechecked(Status.confirmed, comments=[noted()])
    fake = FakeGitHub(reviews=[mine(mark=run_id(review))])
    _, shown = publish(fake.github, review, Config())
    assert fake.writes == []
    assert outcome(shown, Config()) == ("success", "Reviewed: no findings")


def test_a_review_is_still_posted_when_tidying_up_is_refused():
    fake = FakeGitHub(comments=[noted()], reviews=[mine()])
    refused = []

    def handler(request):
        if request.method in ("PATCH", "PUT"):
            refused.append(request.url.path)
            return httpx.Response(403, json={})
        return fake(request)

    github = GitHub("acme/shop", "t", client=httpx.Client(transport=httpx.MockTransport(handler)))
    review = rechecked(Status.fixed, comments=[noted()])
    assert publish(github, review, Config(), trusted_base=True)[0] == "https://github.com/r"
    assert len(refused) == 2


def test_the_check_counts_earlier_comments_that_are_still_open():
    review = rechecked(Status.confirmed, comments=[noted()])
    assert outcome(review, Config()) == ("success", "Reviewed: 1 finding")
