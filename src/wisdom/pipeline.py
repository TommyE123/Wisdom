"""The review pipeline: panel, normalisation, adjudication, verdict."""

import logging
import time
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from . import __version__
from .adjudicate import Adjudicator
from .findings import to_candidates
from .models import (
    Adjudication,
    EarlierComment,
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
ASSETS = frozenset({
    ".7z", ".avif", ".bmp", ".docx", ".eot", ".flac", ".gif", ".gz", ".heic", ".icns", ".ico",
    ".jpeg", ".jpg", ".mo", ".mov", ".mp3", ".mp4", ".ogg", ".otf", ".pdf", ".png", ".pptx",
    ".psd", ".tar", ".tgz", ".tiff", ".ttc", ".ttf", ".wav", ".webm", ".webp", ".woff", ".woff2",
    ".xlsx", ".xz", ".zip",
})  # fmt: skip


def still_open(earlier: list[EarlierComment], findings: list[Finding]) -> list[EarlierComment]:
    """Earlier comments that may still be right, and that no finding of this review stands for."""
    settled = (Status.fixed, Status.rejected, Status.answered)

    def raised(c: EarlierComment) -> bool:
        # A lesser finding can't stand in for a serious comment: the same code can hold two bugs, and
        # the adjudicator can match the wrong ones. One it called wrong isn't the bug it found there.
        return any(
            f.status in (Status.confirmed, Status.needs_human)
            and (f.id == c.duplicate_of or (f.fingerprint == c.fingerprint and not c.disputed))
            and f.severity.rank <= c.severity.rank
            for f in findings
        )

    return [c for c in earlier if c.status not in settled and not raised(c)]


def _rules_out_approving(earlier: list[EarlierComment], findings: list[Finding]) -> bool:
    """A reply can settle a comment, or persuade the adjudicator to, but approving takes more."""
    persuaded = (Status.answered, Status.rejected)
    answered = any(c.reply and c.status in persuaded for c in earlier)
    return answered or bool(still_open(earlier, findings))


def decide(
    findings: Iterable[Finding], complete: bool, policy: Publish, *, earlier_open: bool = False
) -> Verdict:
    """The verdict, from verified findings alone. No model takes part.

    An earlier comment that is still open, or that the owner answered, only rules out approving.
    """
    findings = list(findings)
    confirmed = [f for f in findings if f.status is Status.confirmed]
    if any(f.severity.rank <= policy.request_changes_at.rank for f in confirmed):
        return Verdict.request_changes
    unsettled = (Status.needs_human, Status.unverified, Status.answered)
    open_questions = [f for f in findings if f.status in unsettled]
    if confirmed or open_questions or earlier_open or not complete:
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
    if adjudication.error:
        reasons.append(f"adjudication stopped: {adjudication.error}")
    return reasons


def recheck(result: ReviewResult, config: Config) -> ReviewResult:
    """Work out the verdict again, so an edited artifact can't turn findings or gaps into approval."""
    missing = gaps(result.reviewers, result.adjudication, config)
    complete = result.complete and not missing
    return result.model_copy(
        update={
            "verdict": decide(
                result.findings,
                complete,
                config.publish,
                earlier_open=_rules_out_approving(result.pr.earlier, result.findings),
            ),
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
        candidates = to_candidates([f for run in runs for f in run.findings], repo)
        log.info("%d finding(s) to adjudicate", len(candidates))
        adjudicator = Adjudicator(repo, config, gateway.adjudicator, pr)
        findings, adjudication = adjudicator.run(candidates)
        pr = pr.model_copy(update={"earlier": adjudicator.earlier})
        reasons += gaps(runs, adjudication, config)
    else:
        runs, findings = [], []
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
        verdict=decide(
            findings,
            complete,
            config.publish,
            earlier_open=_rules_out_approving(pr.earlier, findings),
        ),
        complete=complete,
        incomplete_reasons=reasons,
        reviewers=runs,
        adjudication=adjudication,
        findings=findings,
        total=usage,
        budget_usd=config.limits.max_usd,
    )
