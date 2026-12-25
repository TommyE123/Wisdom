import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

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


def test_feedback_ignores_the_case_of_the_repository():
    r = sample()
    r.pr.repo = "Acme/Shop"
    votes = {"acme/shop#7": {r.findings[1].fingerprint: [1, 0]}}
    assert sum(s.human_agreed for s in statistics([r], votes)) == 1


def test_feedback_saved_with_capitals_still_counts(tmp_path):
    (tmp_path / "feedback.json").write_text('{"Acme/Shop#7": {"f": [1, 0]}}')
    assert load(tmp_path)[1] == {"acme/shop#7": {"f": [1, 0]}}


def zipped(name, text):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(name, text)
    return archive.getvalue()


def hub(*downloads):
    """GitHub with one artifact for each download."""

    def handler(request):
        path = request.url.path.removeprefix("/repos/acme/shop/")
        if path == "actions/artifacts":
            ours = {"repository_id": 1, "head_repository_id": 1}
            items = [
                {"id": i, "name": "wisdom-result", "expired": False, "workflow_run": ours}
                for i in range(len(downloads))
            ]
            return httpx.Response(200, json={"artifacts": items})
        if path.endswith("/zip"):
            return httpx.Response(200, content=downloads[int(path.split("/")[-2])])
        return httpx.Response(200, json=[])

    return GitHub("acme/shop", "t", client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_an_unusable_artifact_does_not_stop_the_rest(tmp_path, monkeypatch):
    good = sample().model_dump_json()
    monkeypatch.setattr("wisdom.history.MAX_RESULT", len(good.encode()))
    github = hub(
        zipped("result.json", good + " " * 10),  # too large
        b"not a zip",
        zipped("other.json", good),
        zipped("result.json", "{}"),
        zipped("result.json", good),
    )
    assert collect(github, tmp_path) == 1
    saved = [p.name for p in tmp_path.glob("acme__shop__*")]
    assert saved == ["acme__shop__4.json"]


def test_an_interrupted_write_is_tried_again(tmp_path, monkeypatch):
    github = hub(zipped("result.json", sample().model_dump_json()))
    write = Path.write_text

    def disk_full(self, text, **kwargs):
        write(self, text[:100], **kwargs)
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(Path, "write_text", disk_full)
        with pytest.raises(OSError, match="disk full"):
            collect(github, tmp_path)
    assert load(tmp_path) == ([], {})
    assert collect(github, tmp_path) == 1
    assert len(load(tmp_path)[0]) == 1
