import io
import json
import zipfile

import httpx

from wisdom.github import GitHub
from wisdom.history import collect, load, missed_by_all, statistics, table
from wisdom.report import finding_mark

from .factories import finding, result, run


def sample():
    both = finding("C1", reviewers=["Alpha", "Beta"])
    return result(
        both,
        finding("C2", reviewers=["Beta"]),
        finding("C3", reviewers=["Alpha"], status="rejected"),
        finding("C4", reviewers=["Beta"], status="duplicate", duplicate_of="C1"),
        finding("S1", reviewers=["adjudicator"]),
        reviewers=[run("Alpha"), run("Beta"), run("Gamma", state="failed")],
    )


def test_statistics():
    r = sample()
    votes = {"acme/shop#7": {r.findings[0].fingerprint: [2, 0], r.findings[1].fingerprint: [0, 1]}}
    rows = {s.reviewer: s for s in statistics([r], votes)}
    alpha, beta, gamma = rows["Alpha"], rows["Beta"], rows["Gamma"]
    assert (alpha.raised, alpha.confirmed, alpha.unique, alpha.rejected) == (2, 1, 0, 1)
    assert alpha.false_positive_rate == 0.5
    assert (beta.raised, beta.confirmed, beta.unique) == (2, 2, 1)
    assert (beta.human_agreed, beta.human_disagreed) == (1, 1)
    assert (gamma.failures, gamma.false_positive_rate) == (1, None)
    assert missed_by_all([r]) == 1
    assert "| Beta | lab/beta |" in table(list(rows.values()), 1)


def test_changing_a_model_starts_a_new_row():
    other = result(reviewers=[run("Alpha", model="lab/alpha-2")])
    assert len(statistics([result(reviewers=[run("Alpha")]), other])) == 2


def test_collect_and_load(tmp_path):
    r = sample()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("result.json", r.model_dump_json())

    def handler(request):
        path = request.url.path.removeprefix("/repos/acme/shop/")
        if path == "actions/artifacts":
            names = [("wisdom-result", False), ("wisdom-result", True), ("coverage", False)]
            ours = {"repository_id": 1, "head_repository_id": 1}
            items = [
                {"id": i, "name": n, "expired": e, "workflow_run": ours}
                for i, (n, e) in enumerate(names)
            ]
            fork = ours | {"head_repository_id": 2}
            items += [
                items[0] | {"id": 8, "workflow_run": fork},
                items[0] | {"id": 9, "workflow_run": None},
            ]
            return httpx.Response(200, json={"artifacts": items})
        if path in [f"actions/artifacts/{i}/zip" for i in (0, 8, 9)]:
            return httpx.Response(200, content=archive.getvalue())
        comment = {
            "body": finding_mark(r.findings[0]),
            "user": {"login": "my-wisdom[bot]"},
            "pull_request_url": "https://api.github.com/repos/acme/shop/pulls/7",
            "reactions": {"+1": 1, "-1": 0},
        }
        return httpx.Response(
            200, json=[comment, comment | {"user": {"login": "mallory"}, "reactions": {"-1": 9}}]
        )

    github = GitHub("acme/shop", "t", client=httpx.Client(transport=httpx.MockTransport(handler)))
    github.trust_app("my-wisdom")
    assert collect(github, tmp_path) == 1
    assert collect(github, tmp_path) == 0  # already saved
    (tmp_path / "junk.json").write_text("{}")
    results, feedback = load(tmp_path)
    assert results == [r]
    assert feedback == {"acme/shop#7": {r.findings[0].fingerprint: [1, 0]}}
    assert json.loads((tmp_path / "feedback.json").read_text()) == feedback
