"""The review pipeline: panel, normalisation, adjudication, verdict."""

import logging
import time
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from . import __version__
from .adjudicate import Adjudicator
from .findings import cluster
from .models import (
    Adjudication,
    Finding,
    PullRequest,
    ReviewerRun,
    ReviewerState,
    ReviewResult,
    Status,
    Usage,
    Verdict,
)
from .panel import run_panel

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .config import Config, Publish
    from .engine import Engine
    from .gateway import Gateway
    from .repo import Repo

log = logging.getLogger("wisdom")
# Files that are binary by nature. Any other file the engine calls binary may be source with a NUL byte.
ASSETS = frozenset(
    [
        ".7z",
        ".avif",
        ".bmp",
        ".docx",
        ".eot",
        ".flac",
        ".gif",
        ".gz",
        ".heic",
        ".icns",
        ".ico",
        ".jpeg",
        ".jpg",
        ".mo",
        ".mov",
        ".mp3",
        ".mp4",
        ".ogg",
        ".otf",
        ".pdf",
        ".png",
        ".pptx",
        ".psd",
        ".tar",
        ".tgz",
        ".tiff",
        ".ttc",
        ".ttf",
        ".wav",
        ".webm",
        ".webp",
        ".woff",
        ".woff2",
        ".xlsx",
        ".xz",
        ".zip",
    ]
)


def decide(findings: Iterable[Finding], complete: bool, policy: Publish) -> Verdict:
    """The verdict, from verified findings alone. No model takes part."""
    findings = list(findings)
    confirmed = [f for f in findings if f.status is Status.confirmed]
    if any(f.severity.rank <= policy.request_changes_at.rank for f in confirmed):
        return Verdict.request_changes
    open_questions = [f for f in findings if f.status in (Status.needs_human, Status.unverified)]
    if confirmed or open_questions or not complete:
        return Verdict.comment
    return Verdict.approve


def gaps(runs: list[ReviewerRun], adjudication: Adjudication, config: Config) -> list[str]:
    """What stopped this from being a complete review."""
    reasons = []
    complete = [r for r in runs if r.state is ReviewerState.complete]
    finished = len({r.name for r in complete})
    confirmed = len({r.name for r in complete if r.commit_confirmed})
    needed = config.limits.min_reviewers
    if finished < needed:
        reasons.append(f"only {finished} of {len(runs)} reviewers finished ({needed} required)")
    elif confirmed < needed:
        reasons.append(
            f"only {confirmed} of {len(runs)} reviewers finished on a confirmed commit ({needed} required)"
        )
    if not adjudication.verified:
        reasons.append("not every finding could be adjudicated")
    if reasons and adjudication.error:
        reasons.append(f"adjudication stopped: {adjudication.error}")
    return reasons


def recheck(result: ReviewResult, config: Config) -> ReviewResult:
    """Work out the verdict again, so an edited artifact can't turn findings or gaps into approval."""
    missing = gaps(result.reviewers, result.adjudication, config)
    complete = result.complete and not missing
    return result.model_copy(
        update={
            "verdict": decide(result.findings, complete, config.publish),
            "complete": complete,
            "incomplete_reasons": result.incomplete_reasons or missing,
        }
    )


def _could_hide_code(entry: dict[str, Any], repo: Repo) -> bool:
    path = str(entry["path"])
    if entry.get("will_review"):
        # Such as a file name that isn't UTF-8: the engine reads it, but no quote could be checked.
        return path not in repo.files or "\ufffd" in path
    reason = entry.get("exclude_reason")
    if reason == "binary":
        changed = repo.files.get(path)
        deleted = changed is not None and changed.status == "D"
        return not deleted and PurePosixPath(path).suffix.lower() not in ASSETS
    return bool(reason == "too_large")


def reviewable_files(
    engine: Engine, repo: Repo, config: Config
) -> tuple[list[str], list[str], list[str]]:
    """What the engine will review, what it leaves out, and which of those could hide code."""
    entries = engine.preview(repo, config).get("files") or []
    reviewed = [str(e["path"]) for e in entries if e.get("will_review")]
    excluded = [str(e["path"]) for e in entries if not e.get("will_review")]
    hidden = [str(e["path"]) for e in entries if _could_hide_code(e, repo)]
    return reviewed, excluded, hidden


def total_usage(parts: Iterable[Usage]) -> Usage:
    """Sum usage across participants."""
    total = Usage()
    for part in parts:
        for name in (
            "calls",
            "failed_calls",
            "refused_calls",
            "input_tokens",
            "output_tokens",
            "cost_usd",
        ):
            setattr(total, name, getattr(total, name) + getattr(part, name))
        total.cost_estimated |= part.cost_estimated
    return total


def review(
    repo: Repo, config: Config, engine: Engine, gateway: Gateway, pr: PullRequest
) -> ReviewResult:
    """Run every stage and return the result. Nothing is published here."""
    started, clock = datetime.now(UTC), time.monotonic()
    reviewed, excluded, hidden = reviewable_files(engine, repo, config)
    log.info("%d file(s) to review, %d excluded by the engine", len(reviewed), len(excluded))
    # Otherwise padding a file, or adding a NUL byte, would be enough to hide it.
    reasons = [f"{len(hidden)} changed file(s) too large or unreadable"] if hidden else []
    if reviewed:
        runs = run_panel(repo, config, engine, gateway, pr)
        candidates = cluster([f for run in runs for f in run.findings], repo)
        log.info(
            "%d finding(s), %d after merging", sum(len(r.findings) for r in runs), len(candidates)
        )
        adjudicator = Adjudicator(repo, config, gateway.adjudicator, pr, reviewed)
        findings, adjudication, summary = adjudicator.run(candidates)
        reasons += gaps(runs, adjudication, config)
    else:
        runs, findings, summary = (
            [],
            [],
            "The engine found no reviewable files in this pull request.",
        )
        reasons.append("nothing was reviewed")
        adjudication = Adjudication(
            provider=config.adjudicator.provider, model=config.adjudicator.model
        )
    for run in runs:
        # Calls that outlived their reviewer have settled by now.
        if run.name in gateway.reviewers:
            run.usage = gateway.reviewers[run.name].recorded()
    usage = total_usage([*(r.usage for r in runs), adjudication.usage])
    complete = not reasons
    return ReviewResult(
        wisdom_version=__version__,
        engine_version=engine.version,
        config_sha256=config.sha256(),
        started_at=started.isoformat(timespec="microseconds"),
        duration_s=round(time.monotonic() - clock, 1),
        pr=pr,
        merge_base=repo.merge_base,
        files_reviewed=reviewed,
        files_excluded=excluded,
        verdict=decide(findings, complete, config.publish),
        complete=complete,
        incomplete_reasons=reasons,
        summary=summary,
        reviewers=runs,
        adjudication=adjudication,
        findings=findings,
        total=usage,
        budget_usd=config.limits.max_usd,
    )
