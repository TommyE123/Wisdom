"""The commands the GitHub workflow runs, in order."""

import sys

import pytest

from tests.conftest import CONFIG, KEY
from tests.test_github import FakeGitHub
from wisdom import cli
from wisdom.config import DEFAULT_PATH
from wisdom.models import PullRequest, ReviewResult

from .fake_models import PATH, FakeModels, comment
from .test_pipeline import ENGINE, judge, pytestmark  # noqa: F401  (applies the same marks here)


def wisdom(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["wisdom", *map(str, args)])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    return stop.value.code


@pytest.fixture
def local(checkout, tmp_path):
    path, base, head = checkout
    pr = PullRequest(repo="acme/shop", number=7, base_sha=base, head_sha=head)
    pr_file = tmp_path / "pr.json"
    pr_file.write_text(pr.model_dump_json())
    config = tmp_path / "wisdom.toml"
    return ["--repo", path, "--pr-file", pr_file, "--engine", ENGINE, "--config", config]


def test_check_calls_no_model(monkeypatch, capsys, local):
    monkeypatch.delenv("FAKE_API_KEY", raising=False)
    local[-1].write_text(CONFIG.format(port=1))
    assert wisdom(monkeypatch, "check", *local) == 0
    shown = capsys.readouterr().out
    assert PATH in shown
    assert "FAKE_API_KEY is NOT set" in shown


def test_review_then_publish(monkeypatch, local, tmp_path):
    out = tmp_path / "out" / "result.json"
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("FAKE_API_KEY", KEY)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    raised = {"lab/alpha": [comment("Crashes when empty")], "lab/beta": [], "lab/gamma": []}
    with FakeModels(raised, judge) as models:
        local[-1].write_text(CONFIG.format(port=models.port))
        monkeypatch.setenv("WISDOM_CONFIG", "[limits]\nmax_usd = 2.5")
        assert wisdom(monkeypatch, "review", *local, "--out", out) == 0
    assert "average() crashes" in summary.read_text()
    assert KEY not in out.read_text()

    saved = ReviewResult.model_validate_json(out.read_text())
    head = saved.pr.head_sha
    assert saved.budget_usd == 2.5
    # The base commit holds the file the review used.
    fake = FakeGitHub(head=head, files={(DEFAULT_PATH, "b" * 40): local[-1].read_text()})
    tokens = []
    monkeypatch.setattr(cli, "_github", lambda args, token="": tokens.append(token) or fake.github)
    publish = ["publish", "--github-repo", "acme/shop", "--result", out, "--base", "b" * 40]
    assert wisdom(monkeypatch, *publish, "--pr", 8, "--head", head) == 2  # another pull request
    assert fake.writes == []
    monkeypatch.setenv("WISDOM_CONFIG", "[publish]\napprove = true")
    assert wisdom(monkeypatch, *publish, "--pr", 7, "--head", head) == 2  # edited since the review
    assert fake.writes == []
    monkeypatch.setenv("WISDOM_CONFIG", "[limits]\nmax_usd = 2.5")
    monkeypatch.setenv("WISDOM_APP_TOKEN", "app-token")
    tokens.clear()
    assert wisdom(monkeypatch, *publish, "--pr", 7, "--head", head) == 0
    assert tokens == ["", "app-token"]  # the app posts, but does not need to read the code
    assert fake.writes[0][2]["event"] == "REQUEST_CHANGES"


def test_an_incomplete_review_fails_the_command_unless_allowed(monkeypatch, local, tmp_path):
    out = tmp_path / "result.json"
    raised = {"lab/alpha": [], "lab/beta": [], "lab/gamma": 400}
    for extra, code in [([], 3), (["--allow-incomplete"], 0)]:
        monkeypatch.setenv("FAKE_API_KEY", KEY)  # removed from the environment once read
        out.unlink(missing_ok=True)
        with FakeModels(raised, judge) as models:
            local[-1].write_text(
                CONFIG.format(port=models.port).replace("[limits]", "[limits]\nmin_reviewers = 3")
            )
            assert wisdom(monkeypatch, "review", *local, "--out", out, *extra) == code
        saved = ReviewResult.model_validate_json(out.read_text())
        assert saved.files_reviewed
        assert not saved.complete


def test_missing_key_is_explained_on_the_run_page(monkeypatch, capsys, local):
    monkeypatch.delenv("FAKE_API_KEY", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    local[-1].write_text(CONFIG.format(port=1))
    assert wisdom(monkeypatch, "review", *local) == 2
    shown = capsys.readouterr().out
    assert shown.startswith("::error title=Wisdom::FAKE_API_KEY is not set")


def test_error_annotation_cannot_start_another_command(monkeypatch, capsys, local):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    local[-1] = "missing\n::warning::100%"
    assert wisdom(monkeypatch, "check", *local) == 2
    assert capsys.readouterr().out == (
        "::error title=Wisdom::missing%0A::warning::100%25 not found\n"
    )


def test_resolve_says_why_it_does_not_review(monkeypatch, tmp_path):
    files = {("ci/w.toml", "b" * 40): '[review]\nwhen = "manual"'}
    monkeypatch.setattr(cli, "_github", lambda args: FakeGitHub(files=files).github)
    outputs, summary = tmp_path / "outputs", tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.chdir(tmp_path)
    command = ["resolve", "--github-repo", "acme/shop", "--pr", 7, "--event", "pull_request"]
    command += ["--actor", "owner", "--action", "opened", "--config-path", "ci/w.toml"]
    assert wisdom(monkeypatch, *command) == 0
    assert outputs.read_text() == "proceed=false\n"
    assert "review.when is 'manual'" in summary.read_text()
    assert wisdom(monkeypatch, *command, "--preflight") == 0
    assert "proceed=true" in outputs.read_text()


@pytest.mark.parametrize(
    ("app", "missing"),
    [
        (("", "", ""), ""),
        (("Iv1", "my-wisdom", "set"), ""),
        (("Iv1", "", ""), "app-slug, WISDOM_APP_PRIVATE_KEY"),
        (("", "my-wisdom", "set"), "app-client-id"),
        (("", "", "set"), "app-client-id, app-slug"),
    ],
)
def test_a_partly_configured_app_stops_before_any_review(
    monkeypatch, capsys, tmp_path, app, missing
):
    client_id, slug, key = app
    monkeypatch.setattr(cli, "_github", lambda args: FakeGitHub().github)
    monkeypatch.setenv("WISDOM_APP_PRIVATE_KEY", key)
    monkeypatch.chdir(tmp_path)
    command = ["resolve", "--github-repo", "acme/shop", "--pr", 7, "--actor", "owner"]
    command += ["--app-client-id", client_id, "--app-slug", slug]
    assert wisdom(monkeypatch, *command) == (2 if missing else 0)
    assert (tmp_path / "pr.json").exists() is not bool(missing)
    if missing:
        assert f"missing: {missing}\n" in capsys.readouterr().err
