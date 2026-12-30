"""The whole flow with the real, pinned OpenCodeReview binary. Only the models are simulated.

This is also the check for an OpenCodeReview upgrade: it breaks if flags, output or tool names change.
"""

import json
import logging
import os
import sys
from pathlib import Path

import pytest

from tests.conftest import CONFIG, KEY, commit, git
from tests.fake_wiki import ANSWER, FakeWiki
from tests.test_github import FakeGitHub
from wisdom.config import Config, parse_config
from wisdom.deepwiki import GUIDE, TOOL
from wisdom.engine import Engine
from wisdom.gateway import Gateway
from wisdom.github import publish
from wisdom.models import ReviewerState, Status, Verdict
from wisdom.pipeline import review, reviewable_files
from wisdom.repo import Repo

from .fake_models import DIVISION, GUARD, PATH, FakeModels, comment, tool

ENGINE = Path(__file__).parents[2] / "engine"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (ENGINE / "node_modules").exists() and not os.environ.get("CI"),
        reason="run: npm ci --ignore-scripts --prefix engine",
    ),
]


def judge(body):
    """Confirms the division once, rejects the invention, and ties the guard to its caller."""
    user = body["messages"][1]["content"]
    decisions, division = [], ""
    for block in user.split("--- ")[1:]:
        identifier = block.split(maxsplit=1)[0]
        if "customers get paid" in block:
            decision = {
                "status": "confirmed",
                "severity": "critical",
                "title": "A percent over 100 makes the price negative",
                "problem": "The range check was removed and the form value is used directly.",
                "impact": "Customers can check out for less than nothing.",
                "reason": "cart.py passes the raw form value.",
                "path": "shop/cart.py",
                "code": '    return discount(price, float(form["percent"]))',
                "change_path": PATH,
                "change_code": GUARD,
            }
        elif "empty" in block and division:
            decision = {"status": "duplicate", "duplicate_of": division, "reason": "Same crash."}
        elif "empty" in block:
            division = identifier
            decision = {
                "status": "confirmed",
                "severity": "high",
                "title": "average() crashes on an empty list",
                "problem": "len(items) is 0 for an empty list.",
                "impact": "The page fails.",
                "reason": "There is no guard.",
                "path": PATH,
                "code": DIVISION,
                "replacement": "    return total(items) / len(items) if items else 0",
            }
        else:
            decision = {"status": "rejected", "reason": "Not in the source."}
        decisions.append(decision | {"id": identifier})
    return tool("submit", {"decisions": decisions})


@pytest.fixture(scope="module")
def engine():
    return Engine.load(ENGINE)


def run(repo, pr, engine, reviewers):
    with FakeModels(reviewers, judge) as models:
        config = parse_config(CONFIG.format(port=models.port))
        with Gateway(config, {"FAKE_API_KEY": KEY}) as gateway:
            return review(repo, config, engine, gateway, pr), models


def test_full_flow(repo, pr, engine):
    result, models = run(
        repo,
        pr,
        engine,
        {
            "lab/alpha": [comment("Division by zero when items is empty")],
            "lab/beta": [
                comment("Division by zero, when `items` is empty"),
                comment("Unchecked percent lets customers get paid", GUARD),
            ],
            "lab/gamma": [comment("The total is multiplied twice", severity="critical")],
        },
    )
    assert [r.state for r in result.reviewers] == [ReviewerState.complete] * 3
    assert result.engine_version == engine.version
    assert result.complete, result.incomplete_reasons
    assert "." in result.started_at  # to the microsecond: it tells one run from another

    found = {f.title: f for f in result.findings if f.status is Status.confirmed}
    division = found["average() crashes on an empty list"]
    assert division.reviewers == ["Alpha", "Beta"]
    assert division.anchor
    assert (division.anchor.start_line, division.anchor.in_diff) == (10, True)
    assert found["A percent over 100 makes the price negative"].reviewers == ["Beta"]
    [invented] = [f for f in result.findings if f.reviewers == ["Gamma"]]
    # Claimed as critical, so the adjudicator's rejection is left for a person to check.
    assert (invented.status, invented.disputed) == (Status.needs_human, True)
    assert result.verdict is Verdict.request_changes

    # The head commit's own rule file tried to exclude this file from review.
    assert PATH in result.files_reviewed
    # Reviewers worked independently, and only the gateway used the real key.
    for name in ("alpha", "beta", "gamma"):
        asked = models.asked(f"lab/{name}")
        assert asked
        assert "Alpha" not in json.dumps(asked)
        assert {r["auth"] for r in asked} == {f"Bearer {KEY}"}
    assert KEY not in result.model_dump_json()
    # Costs add up to one entry per model call.
    assert result.total.calls == len(models.requests)
    assert result.total.cost_usd == pytest.approx(0.001 * len(models.requests))
    assert result.total.input_tokens == 100 * len(models.requests)

    fake = FakeGitHub(head=repo.head)
    publish(fake.github, result, Config())
    [(_, _, posted)] = fake.writes
    assert (posted["event"], posted["commit_id"]) == ("REQUEST_CHANGES", repo.head)
    assert [c["line"] for c in posted["comments"]] == [10]
    assert "```suggestion" in posted["comments"][0]["body"]
    assert "negative" in posted["body"]
    assert (
        "Adjudicator disagrees, please check:</b> The total is multiplied twice" in posted["body"]
    )


def test_one_reviewer_down_does_not_sink_the_review(repo, pr, engine):
    down = {
        "lab/alpha": [comment("Division by zero when items is empty")],
        "lab/beta": [],
        "lab/gamma": 403,
    }
    result, _ = run(repo, pr, engine, down)
    states = {r.name: r.state for r in result.reviewers}
    assert states["Gamma"] is ReviewerState.failed
    assert states["Alpha"] is ReviewerState.complete
    assert result.complete
    assert any(f.reviewers == ["Alpha"] and f.status is Status.confirmed for f in result.findings)


def test_too_few_reviewers_is_never_a_clean_result(repo, pr, engine):
    result, _ = run(repo, pr, engine, {"lab/alpha": [], "lab/beta": 500, "lab/gamma": 500})
    assert not result.complete
    assert "only 1 of 3 reviewers finished" in result.incomplete_reasons[0]
    assert result.verdict is not Verdict.approve


def test_head_rules_do_not_apply(repo, config, engine):
    reviewed, *_ = reviewable_files(engine, repo, config)
    assert PATH in reviewed


def test_files_the_engine_cannot_read_block_approval(tmp_path, pr, engine):
    path = tmp_path / "padded"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    base = commit(
        path, {"a.py": "x = 1\n", "big.py": "y = 1\n", "nul.js": "f()\n", "old.jar": "\0old"}
    )
    big = "y = 'pad pad pad pad pad'\n" * 30_000
    changed = {"a.py": "x = 2\n", "big.py": big, "nul.js": "// \0\nevil()\n", "a.png": "\0"}
    head = commit(path, changed, remove=("old.jar",))
    repo = Repo(path, base, head)
    pr = pr.model_copy(update={"base_sha": base, "head_sha": head})
    result, _ = run(repo, pr, engine, {"lab/alpha": [], "lab/beta": [], "lab/gamma": []})
    assert sorted(result.files_excluded) == ["a.png", "big.py", "nul.js", "old.jar"]
    assert result.incomplete_reasons == ["2 changed file(s) too large or unreadable"]
    assert result.verdict is Verdict.comment


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS only allows UTF-8 file names")
def test_a_file_name_that_is_not_utf8_blocks_approval(tmp_path, pr, engine):
    path = tmp_path / "odd"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    base = commit(path, {"a.py": "x = 1\n"})
    (path / os.fsdecode(b"caf\xe9.py")).write_text("evil()\n")
    head = commit(path, {"a.py": "x = 2\n"})
    pr = pr.model_copy(update={"base_sha": base, "head_sha": head})
    models = {"lab/alpha": [], "lab/beta": [], "lab/gamma": []}
    result, _ = run(Repo(path, base, head), pr, engine, models)
    assert len(result.files_reviewed) == 2
    assert not result.complete
    assert result.verdict is Verdict.comment


def test_reasoning_dropped_by_the_engine_reaches_the_provider(checkout):
    """OpenCodeReview doesn't return `reasoning_details`, so the gateway does."""
    path, base, head = checkout
    details = [{"type": "reasoning.encrypted", "data": "signature"}]

    def think(body):
        names = {t["function"]["name"] for t in body.get("tools") or []}
        if "code_comment" not in names:
            return []
        if any(m["role"] == "tool" for m in body["messages"]):
            return {"tool_calls": [tool("task_done", {"state": "DONE"})]}
        call = tool("code_comment", {"comments": [comment("Division by zero")]})
        return {"tool_calls": [call], "reasoning_details": details}

    with FakeModels({"lab/alpha": think, "lab/beta": [], "lab/gamma": []}, judge) as models:
        config = parse_config(CONFIG.format(port=models.port))
        with Gateway(config, {"FAKE_API_KEY": KEY}) as gateway:
            Engine.load(ENGINE).review(
                Repo(path, base, head), config, config.panel[0], gateway.reviewers["Alpha"], ""
            )
        turns = [
            m
            for request in models.asked("lab/alpha")
            for m in request["body"]["messages"]
            if m.get("tool_calls")
        ]
    assert turns
    assert all(m.get("reasoning_details") == details for m in turns)


QUESTION = {"repoName": "boxed/mutmut", "question": "What is its exit status?"}


def looks_up(body):
    """A reviewer that asks DeepWiki, then comments."""
    names = {t["function"]["name"] for t in body.get("tools") or []}
    if "code_comment" not in names:
        return []
    replies = [
        tool(TOOL, QUESTION),
        tool("code_comment", {"comments": [comment("empty")]}),
        tool("task_done", {"state": "DONE"}),
    ]
    return {"tool_calls": [replies[sum(m["role"] == "tool" for m in body["messages"])]]}


def asks_first(body):
    asked = any(m["role"] == "tool" for m in body["messages"])
    return judge(body) if asked else tool(TOOL, QUESTION)


@pytest.mark.parametrize("answer", [{}, {"tools_call": "stall"}])
def test_models_can_ask_deepwiki(repo, pr, engine, monkeypatch, caplog, answer):  # noqa: PLR0913, PLR0917
    """The real engine asks through the gateway. A lookup that stalls costs neither it nor the review."""
    caplog.set_level(logging.INFO, "wisdom")
    monkeypatch.setattr("wisdom.deepwiki.TIMEOUT_S", 2)
    reviewers = {"lab/alpha": looks_up, "lab/beta": [], "lab/gamma": []}
    with FakeWiki(events=True, **answer) as wiki, FakeModels(reviewers, asks_first) as models:
        monkeypatch.setattr("wisdom.deepwiki.URL", wiki.url)
        config = parse_config(CONFIG.format(port=models.port), "[review]\ndeepwiki = true")
        with Gateway(config, {"FAKE_API_KEY": KEY}) as gateway:
            result = review(repo, config, engine, gateway, pr)

    assert result.complete, result.incomplete_reasons
    assert any(f.status is Status.confirmed for f in result.findings)
    assert wiki.questions == [QUESTION] * 2
    assert "DeepWiki lookups: Alpha 1, Beta 0, Gamma 0, adjudicator 1" in caplog.text
    # Both saw the answer, and the reviewers were told when to ask.
    for model in ("lab/alpha", "lab/judge"):
        sent = [m for r in models.asked(model) for m in r["body"]["messages"]]
        told = "can't be reached" if answer else ANSWER
        assert any(m["role"] == "tool" and told in m["content"] for m in sent)
    offered = [
        r["body"] for r in models.asked("lab/beta") if TOOL in json.dumps(r["body"].get("tools"))
    ]
    assert offered
    assert all(GUIDE in "".join(str(m["content"]) for m in b["messages"]) for b in offered)
    assert KEY not in json.dumps(wiki.requests)
