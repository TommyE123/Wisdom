"""The benchmark with the real engine. Only the models are simulated."""

import json

import pytest

from tests.conftest import CONFIG, KEY
from wisdom.bench import build, load_cases
from wisdom.config import Config
from wisdom.engine import Engine
from wisdom.history import load, statistics
from wisdom.pipeline import reviewable_files

from .fake_models import FakeModels, tool
from .test_cli import wisdom
from .test_pipeline import ENGINE, pytestmark  # noqa: F401  (applies the same marks here)

BUG = "        quota.remaining(mail.account)"
SORT = '    order = SORTS.get(sort, SORTS["name"])'


def report(path, code):
    body = {"content": "This is wrong", "existing_code": code, "severity": "high", "path": path}
    return body | {"category": "bug"}


def finds_the_bug(body):
    """Points at the changed method; the engine is only given changed files."""
    seen = json.dumps(body["messages"])
    code = "        return max(0, self.limits[account] - self.used.get(account, 0))"
    return [report("storage/quota.py", code)] if "or 0 when the account is full" in seen else []


def cries_wolf(body):
    return [report("crm/customers.py", SORT)] if "SORTS" in json.dumps(body["messages"]) else []


def judge(body):
    """Confirms the quota bug at its unchanged caller and rejects everything else."""
    system, user = body["messages"][0]["content"], body["messages"][1]["content"]
    if "Write a short summary" in system:
        return tool("submit", {"summary": "A change."})
    if "Look for important defects they missed" in system:
        return tool("submit", {"findings": []})
    decision = {"id": "C1", "status": "rejected", "reason": "Not wrong."}
    if "storage/quota.py" in user:
        decision |= {
            "status": "confirmed", "severity": "high", "title": "Mail ignores the quota",
            "problem": "No exception is raised.", "impact": "Unlimited storage.",
            "path": "storage/mail_in.py", "code": BUG, "change_path": "storage/quota.py",
            "change_code": "            raise QuotaExceeded(account)",
        }  # fmt: skip
    return tool("submit", {"decisions": [decision]})


@pytest.fixture
def bench(monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_API_KEY", KEY)
    config, out = tmp_path / "wisdom.toml", tmp_path / "out"
    panel = {"lab/alpha": finds_the_bug, "lab/beta": cries_wolf, "lab/gamma": []}
    with FakeModels(panel, judge) as models:
        # Exclusions meant for the user's own files must not hide a case.
        exclude = '[review]\nexclude = ["**/*.py"]\n'
        config.write_text(CONFIG.format(port=models.port) + exclude)
        common = ["bench", "--engine", ENGINE, "--config", config, "--out", out]
        common += ["--case", "storage-quota", "--case", "customer-list"]
        yield lambda *args: wisdom(monkeypatch, *common, *args), models, out


def test_the_engine_reviews_every_changed_file(tmp_path):
    engine = Engine.load(ENGINE)
    for case in load_cases(ENGINE.parent / "benchmarks"):
        repo, _ = build(case, tmp_path / case.name)
        assert reviewable_files(engine, repo, Config()) == (sorted(repo.files), [], [])


def test_nothing_is_spent_without_yes(bench, capsys):
    go, models, out = bench
    assert go() == 0
    assert "up to $10.00, at most $5.00 for each review" in capsys.readouterr().out
    assert models.requests == []
    assert not out.exists()
    assert go("--max-usd", 4, "--yes") == 2
    assert models.requests == []


def test_scores_models_and_the_final_review(bench):
    go, models, out = bench
    assert go("--yes") == 0
    scores = json.loads((out / "scores.json").read_text())
    rows = {r["name"].strip("*"): r for r in scores["rows"]}
    fields = ("found", "only_finder", "unmatched", "false_alarms", "unfinished")
    got = {name: tuple(r[f] for f in fields) for name, r in rows.items()}
    assert got == {
        "Alpha": (1, 1, 0, 0, 0),
        "Beta": (0, 0, 0, 1, 0),
        "Gamma": (0, 0, 0, 0, 0),
        "All reviewers, unchecked": (1, 0, 0, 1, 0),
        "Final review": (1, 0, 0, 0, 0),
    }
    assert scores["spent_usd"] == pytest.approx(0.001 * len(models.requests))
    assert "| Final review" in (out / "report.md").read_text().replace("*", "")
    # The models saw nothing that says what is planted, or that this is a benchmark.
    seen = json.dumps(models.requests)
    assert "relied on the exception" not in seen
    assert "benchmark" not in seen
    assert "storage-quota" not in seen
    # The full reviews are kept, and `wisdom stats` can read them.
    assert KEY not in "".join(p.read_text() for p in out.rglob("*.*"))
    results, _ = load(out / "reviews")
    assert {s.reviewer: s.confirmed for s in statistics(results)}["Alpha"] == 1
    assert go("--yes") == 2, "an earlier report is never overwritten"


def test_the_total_cap_stops_the_run(bench):
    go, _, out = bench
    # The first review spends a little, so a second one's whole cap no longer fits.
    assert go("--max-usd", 5, "--yes") == 3
    scores = json.loads((out / "scores.json").read_text())
    assert [c["case"] for c in scores["cases"]] == ["customer-list"]
    assert scores["not_run"] == ["storage-quota"]
