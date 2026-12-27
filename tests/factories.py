"""Ready-made results for tests that start after adjudication."""

from wisdom.models import (
    Adjudication,
    Anchor,
    Finding,
    PullRequest,
    ReviewerRun,
    ReviewResult,
    Usage,
)

HEAD = "a" * 40
PATH = "shop/pricing.py"


def finding(identifier="C1", **kw):
    code = kw.pop("code", "    return total(items) / len(items)")
    base = {
        "id": identifier,
        "status": "confirmed",
        "reviewers": ["Alpha"],
        "path": PATH,
        "severity": "high",
        "category": "bug",
        "title": "Crashes on an empty list",
        "problem": "len(items) is 0",
        "impact": "Checkout fails",
        "reason": "read it",
        "anchor": Anchor(path=PATH, start_line=10, end_line=10, code=code, in_diff=True),
        "fingerprint": f"{abs(hash(identifier)) % 16**16:016x}",
    }
    return Finding.model_validate(base | kw)


def run(name="Alpha", **kw):
    base = {
        "name": name,
        "provider": "fake",
        "model": f"lab/{name.lower()}",
        "state": "complete",
        "commit_confirmed": True,
    }
    usage = Usage(calls=1, input_tokens=100, output_tokens=10, cost_usd=0.1)
    return ReviewerRun.model_validate(base | {"usage": usage, "duration_s": 10} | kw)


def result(*findings, **kw):
    complete = kw.pop("complete", True)
    pr = PullRequest(repo="acme/shop", number=7, base_sha="b" * 40, head_sha=kw.pop("head", HEAD))
    base = {
        "wisdom_version": "0",
        "engine_version": "1.15.1",
        "config_sha256": "c",
        "started_at": "2026-01-01T00:00:00+00:00",
        "duration_s": 60,
        "pr": pr,
        "merge_base": "b" * 40,
        "files_reviewed": [PATH],
        "files_excluded": [],
        "verdict": "COMMENT",
        "complete": complete,
        "incomplete_reasons": [] if complete else ["only 1 of 3 reviewers finished"],
        "summary": "Adds average.",
        "reviewers": [run("Alpha"), run("Beta")],
        "adjudication": Adjudication(provider="fake", model="lab/judge", verified=True),
        "findings": list(findings),
        "total": Usage(cost_usd=0.2),
        "budget_usd": 5,
    }
    return ReviewResult.model_validate(base | kw)
