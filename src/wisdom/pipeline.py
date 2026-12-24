"""The review pipeline: panel, normalisation, adjudication, verdict."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from datetime import UTC, datetime

from . import __version__
from .adjudicate import Adjudicator
from .config import Config, Publish
from .engine import Engine
from .findings import cluster
from .gateway import Gateway
from .models import (
    Adjudication,
    Finding,
    PullRequest,
    ReviewerState,
    ReviewResult,
    Status,
    Usage,
    Verdict,
)
from .panel import run_panel
from .repo import Repo

log = logging.getLogger("wisdom")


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


def reviewable_files(engine: Engine, repo: Repo, config: Config) -> tuple[list[str], list[str]]:
    """What the engine will review and what it leaves out, by its own rules."""
    entries = engine.preview(repo, config).get("files") or []
    reviewed = [str(e["path"]) for e in entries if e.get("will_review")]
    excluded = [str(e["path"]) for e in entries if not e.get("will_review")]
    return reviewed, excluded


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
    reviewed, excluded = reviewable_files(engine, repo, config)
    log.info("%d file(s) to review, %d excluded by the engine", len(reviewed), len(excluded))
    reasons: list[str] = []
    if reviewed:
        runs = run_panel(repo, config, engine, gateway, pr)
        candidates = cluster([f for run in runs for f in run.findings], repo)
        log.info(
            "%d finding(s), %d after merging", sum(len(r.findings) for r in runs), len(candidates)
        )
        adjudicator = Adjudicator(repo, config, gateway.adjudicator, pr, reviewed)
        findings, adjudication, summary = adjudicator.run(candidates)
        finished = sum(r.state is ReviewerState.complete for r in runs)
        if finished < config.limits.min_reviewers:
            reasons.append(
                f"only {finished} of {len(runs)} reviewers finished ({config.limits.min_reviewers} required)"
            )
        if not adjudication.verified:
            reasons.append("not every finding could be adjudicated")
        if config.adjudicator.sweep and not adjudication.swept:
            reasons.append("the search for missed defects did not finish")
        if reasons and adjudication.error:
            reasons.append(f"adjudication stopped: {adjudication.error}")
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
    usage = total_usage([*(r.usage for r in runs), adjudication.usage])
    complete = not reasons
    return ReviewResult(
        wisdom_version=__version__,
        engine_version=engine.version,
        config_sha256=config.sha256(),
        started_at=started.isoformat(timespec="seconds"),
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
