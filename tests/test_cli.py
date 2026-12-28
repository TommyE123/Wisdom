"""The command line with a fake engine and fake models. tests/integration runs the real engine."""

import argparse
import json
import sys
from types import SimpleNamespace

import httpx
import pytest

from wisdom import cli
from wisdom.config import Config, parse_config
from wisdom.gateway import Gateway
from wisdom.models import PullRequest, ReviewResult

from .conftest import CONFIG, KEY
from .factories import HEAD, finding, result
from .fake_engine import VERSION, report
from .test_github import FakeGitHub
from .test_pipeline import BUG, FILES, PATH, judge


@pytest.fixture
def wisdom(monkeypatch):
    def call(*args):
        monkeypatch.setattr(sys, "argv", ["wisdom", *map(str, args)])
        with pytest.raises(SystemExit) as stop:
            cli.main()
        return stop.value.code

    for name in (
        "GITHUB_OUTPUT",
        "GITHUB_STEP_SUMMARY",
        "GITHUB_TOKEN",
        "WISDOM_CONFIG",
    ):
        monkeypatch.delenv(name, raising=False)
    return call


@pytest.fixture
def local(checkout, fake_engine, tmp_path, monkeypatch):
    """Arguments for a review; the base commit's configuration is the default one."""
    path, base, head = checkout
    pr = PullRequest(repo="acme/shop", number=7, base_sha=base, head_sha=head)
    pr_file = tmp_path / "pr.json"
    pr_file.write_text(pr.model_dump_json())
    config = tmp_path / "wisdom.toml"
    config.write_text(CONFIG.format(port=1))
    fake_engine.head = head
    clean = report(head=head)
    fake_engine.play(FILES, alpha=report(BUG, head=head), beta=clean, gamma=clean)

    def gateway(settings):
        return Gateway(settings, client=httpx.Client(transport=httpx.MockTransport(judge)))

    monkeypatch.setattr(cli, "Gateway", gateway)
    monkeypatch.setenv("FAKE_API_KEY", KEY)
    engine = fake_engine.directory
    return ["--repo", path, "--pr-file", pr_file, "--engine", engine, "--config", config]


def test_review_writes_the_result_and_prints_it(wisdom, local, tmp_path, capsys, checkout):
    out = tmp_path / "new" / "result.json"
    assert wisdom("review", *local, "--out", out) == 0
    written = ReviewResult.model_validate_json(out.read_text())
    assert (written.pr.base_sha, written.pr.head_sha) == checkout[1:]
    assert (written.pr.repo, written.pr.number) == ("acme/shop", 7)
    assert "## 🦉 Wisdom: 🛑 Request changes" in capsys.readouterr().out
    assert "FAKE_API_KEY" not in cli.os.environ


@pytest.mark.parametrize("diagrams", ["true", "false"])
def test_diagrams_follow_the_configuration(wisdom, local, tmp_path, capsys, diagrams):
    with (tmp_path / "wisdom.toml").open("a") as config:
        config.write(f"[publish]\ndiagrams = {diagrams}\n")
    assert wisdom("review", *local, "--out", tmp_path / "r.json") == 0
    assert ("mermaid" in capsys.readouterr().out) is (diagrams == "true")


def test_the_summary_goes_to_the_workflow_page(wisdom, local, tmp_path, capsys, monkeypatch):
    page = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(page))
    assert wisdom("review", *local, "--out", tmp_path / "r.json") == 0
    assert "## 🦉 Wisdom: 🛑 Request changes" in page.read_text()
    assert capsys.readouterr().out == ""


def test_a_key_quoted_by_a_model_is_redacted(wisdom, local, tmp_path, capsys, fake_engine):
    leak = report(BUG | {"content": f"Hard-coded {KEY}"}, head=fake_engine.head)
    clean = report(head=fake_engine.head)
    fake_engine.play(FILES, alpha=leak, beta=clean, gamma=clean)
    out = tmp_path / "r.json"
    assert wisdom("review", *local, "--out", out) == 0
    assert "[redacted]" in out.read_text()
    assert KEY not in out.read_text() + capsys.readouterr().out


def test_an_incomplete_review_has_its_own_exit_code(
    wisdom, local, tmp_path, fake_engine, monkeypatch
):
    fake_engine.play(
        FILES, alpha={"exit": 1}, beta={"exit": 1}, gamma=report(head=fake_engine.head)
    )
    args = ["review", *local, "--out", tmp_path / "r.json"]
    assert wisdom(*args) == 3
    monkeypatch.setenv("FAKE_API_KEY", KEY)  # the first review removed it from the environment
    assert wisdom(*args, "--allow-incomplete") == 0


def test_nothing_to_review_is_not_a_failure(wisdom, local, tmp_path, fake_engine):
    fake_engine.play(FILES[1:])
    assert wisdom("review", *local, "--out", tmp_path / "r.json") == 0


def test_check_shows_the_setup_without_calling_a_model(
    wisdom, local, capsys, fake_engine, monkeypatch
):
    big = {"path": "big.py", "will_review": False, "exclude_reason": "too_large"}
    fake_engine.play([*FILES, big])
    monkeypatch.setattr(cli, "Gateway", lambda _: pytest.fail("a gateway was started"))
    assert wisdom("check", *local) == 0
    shown = capsys.readouterr().out
    for part in (
        f"OpenCodeReview {VERSION}, commits ",
        f"..{fake_engine.head[:12]}\n",
        "reviewer Alpha: lab/alpha via fake",
        "adjudicator: lab/judge via fake",
        "spending cap $5.00",
        "FAKE_API_KEY is set",
        "1 file(s) to review, 2 excluded",
        "1 too large or unreadable",
        json.dumps(PATH),
    ):
        assert part in shown
    monkeypatch.delenv("FAKE_API_KEY")
    wisdom("check", *local)
    assert "FAKE_API_KEY is NOT set" in capsys.readouterr().out


def test_configuration_comes_from_the_checked_out_base(wisdom, local, capsys, checkout):
    # The head commit sets approve and nothing else; the base commit has no file, so defaults apply.
    assert wisdom("check", *local[:-2]) == 0
    assert "reviewer DeepSeek" in capsys.readouterr().out
    assert wisdom("check", *local[:-1], checkout[0] / "missing.toml") == 2
    assert "missing.toml not found" in capsys.readouterr().err


def test_mistakes_are_explained(wisdom, capsys, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    publish = ["publish", "--github-repo", "acme/shop", "--pr", 7, "--head", HEAD, "--base", "b"]
    assert wisdom(*publish, "--result", bad) == 2
    assert "invalid data (" in capsys.readouterr().err
    bad.write_text(result().model_dump_json())
    assert wisdom(*publish, "--result", bad) == 2
    assert "GITHUB_TOKEN is not set" in capsys.readouterr().err


def test_resolve_hands_the_commits_to_the_next_job(wisdom, monkeypatch, tmp_path):
    output, out = tmp_path / "output", tmp_path / "pr.json"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    fake = FakeGitHub(fork=True)
    monkeypatch.setattr(cli, "_github", lambda _: fake.github)
    args = ["resolve", "--github-repo", "acme/shop", "--pr", 7, "--actor", "owner", "--out", out]
    assert wisdom(*args) == 0
    assert PullRequest.model_validate_json(out.read_text()).head_sha == HEAD
    assert output.read_text() == f"proceed=true\nbase={'b' * 40}\nhead={HEAD}\ntrusted-base=true\n"

    out.unlink()
    output.write_text("")
    assert wisdom(*args, "--event", "pull_request") == 0
    assert output.read_text() == "proceed=false\n"
    assert not out.exists()


@pytest.mark.parametrize("change", [("--pr", 8), ("--head", "c" * 40), ("--github-repo", "a/b")])
def test_publish_checks_whose_result_it_is(wisdom, monkeypatch, tmp_path, change):
    fake = FakeGitHub()
    monkeypatch.setattr(cli, "_github", lambda *_: fake.github)
    path = tmp_path / "r.json"
    path.write_text(result(finding(), config_sha256=Config().sha256()).model_dump_json())
    args = ["publish", "--result", path, "--base", "b" * 40, "--github-repo", "Acme/Shop"]
    args += ["--pr", 7, "--head", HEAD]
    assert wisdom(*args, *change) == 2
    assert fake.writes == []
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert wisdom(*args) == 0
    assert len(fake.writes) == 1
    assert output.read_text().startswith("url=")
    monkeypatch.delenv("GITHUB_OUTPUT")  # outside a workflow there is nowhere to write it
    assert wisdom(*args) == 0
    assert output.read_text().count("url=") == 1


def test_publish_reports_no_url_when_nothing_was_reviewed(wisdom, monkeypatch, tmp_path):
    fake = FakeGitHub()
    monkeypatch.setattr(cli, "_github", lambda *_: fake.github)
    output, path = tmp_path / "output", tmp_path / "r.json"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    empty = result(config_sha256=Config().sha256(), files_reviewed=[])
    path.write_text(empty.model_dump_json())
    args = ["publish", "--result", path, "--base", "b" * 40, "--github-repo", "acme/shop"]
    assert wisdom(*args, "--pr", 7, "--head", HEAD) == 0
    assert fake.writes == []
    assert not output.exists()


def test_publish_reads_the_base_configuration_and_posts_as_the_app(wisdom, monkeypatch, tmp_path):
    policy = parse_config("[publish]\napprove = true")
    path = tmp_path / "r.json"
    path.write_text(result(finding(), config_sha256=policy.sha256()).model_dump_json())
    asked, used = [], []

    def client(_args, token=""):
        read = lambda *where: asked.append((token, *where)) or policy  # noqa: E731
        return SimpleNamespace(config_at=read, token=token)

    monkeypatch.setattr(cli, "_github", client)
    monkeypatch.setattr(
        cli, "publish", lambda *args, **kw: used.append((args[0].token, args[2], kw))
    )
    monkeypatch.setenv("WISDOM_APP_TOKEN", "app-token")
    monkeypatch.setenv("WISDOM_CONFIG", "the overlay")
    args = ["publish", "--result", path, "--base", "b" * 40, "--github-repo", "acme/shop"]
    args += ["--pr", 7, "--head", HEAD, "--config-path", "w.toml"]
    assert wisdom(*args) == 0
    # The app may post, but has no access to the code, so the job's own token reads the file.
    assert asked == [("", "b" * 40, "w.toml", "the overlay")]
    assert wisdom(*args, "--trusted-base", "true") == 0
    assert used == [("app-token", policy, {"trusted_base": t}) for t in (False, True)]


def test_the_client_uses_the_token_and_api_of_the_workflow(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghs")
    args = argparse.Namespace(github_repo="acme/shop", app_slug="")
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    client = cli._github(args).client
    assert (client.base_url.host, client.headers["authorization"]) == (
        "api.github.com",
        "Bearer ghs",
    )
    monkeypatch.setenv("GITHUB_API_URL", "https://api.example.com")
    assert cli._github(args).client.base_url.host == "api.example.com"


def test_the_named_app_counts_as_wisdom(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghs")
    args = argparse.Namespace(github_repo="acme/shop", app_slug="my-wisdom")
    assert "my-wisdom[bot]" in cli._github(args).accounts
