"""Performance history: a measurement foundation. It never changes the panel by itself."""

from __future__ import annotations

import io
import json
import logging
import zipfile
from collections import defaultdict
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from .models import ReviewerState, ReviewResult, Status
from .report import marked_fingerprint

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from .github import GitHub

log = logging.getLogger("wisdom")
ARTIFACT = "wisdom-result"
MAX_RESULT = 50 * 1024 * 1024
# "owner/repo#12", in lower case because GitHub ignores it -> fingerprint -> [thumbs up, thumbs down]
Feedback = dict[str, dict[str, list[int]]]


class ReviewerStats(BaseModel):
    """How one reviewer and model performed."""

    reviewer: str
    model: str
    reviews: int = 0
    failures: int = 0
    raised: int = 0
    confirmed: int = 0
    unique: int = 0  # confirmed and reported by nobody else
    needs_human: int = 0
    rejected: int = 0
    unverified: int = 0
    human_agreed: int = 0
    human_disagreed: int = 0
    cost_usd: float = 0.0
    duration_s: float = 0.0

    @property
    def false_positive_rate(self) -> float | None:
        """As judged by the adjudicator, which can itself be wrong."""
        decided = self.confirmed + self.rejected
        return self.rejected / decided if decided else None

    @property
    def cost_per_confirmed(self) -> float | None:
        return self.cost_usd / self.confirmed if self.confirmed else None


def statistics(
    results: Iterable[ReviewResult], feedback: Feedback | None = None
) -> list[ReviewerStats]:
    """Per reviewer and model, so changing a reviewer's model starts a new row."""
    feedback = feedback or {}
    table: dict[tuple[str, str], ReviewerStats] = {}
    for result in results:
        votes = feedback.get(f"{result.pr.repo}#{result.pr.number}".lower(), {})
        for run in result.reviewers:
            key = (run.name, run.model)
            row = table.setdefault(key, ReviewerStats(reviewer=run.name, model=run.model))
            row.reviews += 1
            row.failures += run.state is ReviewerState.failed
            row.cost_usd += run.usage.cost_usd
            row.duration_s += run.duration_s
            for finding in result.findings:
                # A duplicate's original already carries this reviewer's credit.
                if run.name not in finding.reviewers or finding.status is Status.duplicate:
                    continue
                outcome = finding.status
                row.raised += 1
                setattr(row, outcome.value, getattr(row, outcome.value) + 1)
                if outcome is Status.confirmed:
                    row.unique += finding.reviewers == [run.name]
                    up, down = votes.get(finding.fingerprint, [0, 0])
                    row.human_agreed += up > down
                    row.human_disagreed += down > up
    return sorted(table.values(), key=lambda r: (-r.confirmed, r.reviewer, r.model))


def missed_by_all(results: Iterable[ReviewResult]) -> int:
    """Confirmed defects only the adjudicator's sweep found."""
    return sum(
        f.status is Status.confirmed and f.reviewers == ["adjudicator"]
        for r in results
        for f in r.findings
    )


def load(directory: Path) -> tuple[list[ReviewResult], Feedback]:
    """Read collected results and feedback."""
    results: dict[tuple[str, str], ReviewResult] = {}
    for path in sorted(directory.rglob("*.json")):
        if path.name == "feedback.json":
            continue
        try:
            result = ReviewResult.model_validate_json(path.read_bytes())
        except ValidationError:
            log.warning("skipping %s: not a Wisdom result", path)
            continue
        results[result.pr.head_sha, result.started_at] = result
    stored = directory / "feedback.json"
    return list(results.values()), _feedback(stored)


def _feedback(path: Path) -> Feedback:
    stored: Feedback = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return {name.lower(): votes for name, votes in stored.items()}


def _write(path: Path, text: str) -> None:
    """All or nothing: what is there already is skipped next time, so half a file would stay."""
    part = path.with_suffix(".part")
    part.write_text(text, encoding="utf-8")
    part.replace(path)


def collect(github: GitHub, directory: Path) -> int:
    """Download new results before GitHub expires them, and refresh the reactions people left."""
    directory.mkdir(parents=True, exist_ok=True)
    slug = github.repo.replace("/", "__")
    saved = 0
    for artifact in github.pages("actions/artifacts", key="artifacts"):
        # A pull request from a fork can upload an artifact with this name.
        run = artifact.get("workflow_run") or {}
        if not run or run.get("head_repository_id") != run.get("repository_id"):
            continue
        target = directory / f"{slug}__{int(artifact['id'])}.json"
        if not artifact["name"].startswith(ARTIFACT) or artifact["expired"] or target.exists():
            continue
        reply = github.request(
            "GET", f"actions/artifacts/{int(artifact['id'])}/zip", follow_redirects=True
        )
        try:
            with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
                if archive.getinfo("result.json").file_size > MAX_RESULT:
                    continue
                result = ReviewResult.model_validate_json(archive.read("result.json"))
        except (KeyError, zipfile.BadZipFile, ValidationError):
            log.warning("skipping artifact %s: not a Wisdom result", artifact["id"])
            continue
        _write(target, result.model_dump_json(indent=2))
        saved += 1

    votes: dict[str, dict[str, list[int]]] = defaultdict(dict)
    for comment in github.pages("pulls/comments"):
        mark = marked_fingerprint(comment.get("body") or "")
        if not mark or (comment.get("user") or {}).get("login") not in github.accounts:
            continue
        number = comment["pull_request_url"].rsplit("/", 1)[-1]
        reactions = comment.get("reactions") or {}
        votes[f"{github.repo}#{number}".lower()][mark] = [
            reactions.get("+1", 0),
            reactions.get("-1", 0),
        ]
    path = directory / "feedback.json"
    _write(path, json.dumps(_feedback(path) | votes, indent=2))
    return saved


def table(stats: list[ReviewerStats], missed: int) -> str:
    """Render statistics as Markdown."""
    rows = [
        "| Reviewer | Model | Reviews | Failed | Raised | Confirmed | Only finder | Rejected | False positives "
        "| 👍/👎 | Cost | Per confirmed | Avg time |",
        "|---|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|",
    ]
    for s in stats:
        fpr = "-" if s.false_positive_rate is None else f"{s.false_positive_rate:.0%}"
        per = "-" if s.cost_per_confirmed is None else f"${s.cost_per_confirmed:.3f}"
        rows.append(
            f"| {s.reviewer} | {s.model} | {s.reviews} | {s.failures} | {s.raised} | {s.confirmed} | {s.unique} "
            f"| {s.rejected} | {fpr} | {s.human_agreed}/{s.human_disagreed} | ${s.cost_usd:.3f} | {per} "
            f"| {s.duration_s / s.reviews:.0f}s |"
        )
    return "\n".join([*rows, "", f"Confirmed defects every reviewer missed: {missed}"])
