"""Scores each model, and the final review, on changes with planted bugs.

Scoring is plain code: a finding matches a planted bug when it points at the same lines. No model judges
another, and the review itself is the one `wisdom review` runs.
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from pydantic import Field, ValidationError

from .config import Config, ConfigError
from .findings import cluster
from .gateway import Gateway
from .history import statistics
from .models import (
    Finding,
    Model,
    PullRequest,
    ReviewerState,
    ReviewResult,
    Severity,
    Status,
    Verdict,
)
from .pipeline import review
from .repo import Repo

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .engine import Engine

log = logging.getLogger("wisdom")
SUFFIX = ".txt"  # so that linters and scanners don't take a case for this repository's own code
PANEL = "**All reviewers, unchecked**"
FINAL = "**Final review**"


class Place(Model):
    """Lines at head where a reviewer could fairly point."""

    path: str
    start: int = Field(ge=1)
    end: int = Field(ge=1)


class Bug(Model):
    """One planted bug."""

    description: str
    severity: Severity  # the least a reviewer should rate it
    places: list[Place] = Field(min_length=1)


class Case(Model):
    """One change to review. Without bugs it is clean, and any finding is a false alarm."""

    name: str
    title: str
    body: str
    bugs: list[Bug] = Field(default_factory=list)
    base: dict[str, str]
    head: dict[str, str]


class Claim(NamedTuple):
    """Where a finding points and how bad it says the bug is. Line 0 means nowhere in particular."""

    path: str
    start: int
    end: int
    severity: Severity


class Score(Model):
    """How a set of findings compares with one case's planted bugs, given as positions in its list."""

    found: set[int] = Field(default_factory=set)
    underrated: set[int] = Field(default_factory=set)
    unmatched: int = 0


class CaseScore(Model):
    """Everyone's score on one case."""

    case: str
    bugs: list[str]
    reviewers: dict[str, Score]
    panel: Score
    final: Score
    asked: Score  # what the final review left for a person to decide
    verdict: Verdict
    incomplete_reasons: list[str]


class Row(Model):
    """One participant's score over every case."""

    name: str
    model: str = ""
    found: int = 0
    underrated: int = 0
    only_finder: int = 0
    unmatched: int = 0  # on changes with a planted bug: may be wrong, or a real bug nobody planted
    false_alarms: int = 0  # on clean changes
    unfinished: int = 0
    cost_usd: float = 0.0
    duration_s: float = 0.0


class Report(Model):
    """The outcome of a benchmark."""

    adjudicator: str
    spent_usd: float
    max_usd: float
    planted: int
    rows: list[Row]
    cases: list[CaseScore]
    not_run: list[str]


def _files(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix().removesuffix(SUFFIX): path.read_text("utf-8")
        for path in sorted(directory.rglob(f"*{SUFFIX}"))
    }


def load_cases(directory: Path, names: Iterable[str] = ()) -> list[Case]:
    """Read every case, or only those named. `head/` holds just the files the change touches."""
    cases = {}
    for manifest in sorted(directory.glob("*/case.toml")):
        folder = manifest.parent
        base = _files(folder / "base")
        files = {"name": folder.name, "base": base, "head": base | _files(folder / "head")}
        try:
            data = tomllib.loads(manifest.read_text("utf-8"))
            cases[folder.name] = Case.model_validate(data | files)
        except (tomllib.TOMLDecodeError, ValidationError) as exc:
            raise ConfigError(f"{manifest} is invalid: {exc}") from exc
    names = list(names)
    if not cases or not cases.keys() >= set(names):
        known = ", ".join(cases) or "none"
        raise ConfigError(f"no such benchmark case in {directory}; available: {known}")
    return [case for name, case in cases.items() if not names or name in names]


def build(case: Case, path: Path) -> tuple[Repo, PullRequest]:
    """Commit the case to a new repository, with base checked out as in a real review."""
    env = {"PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_NOSYSTEM": "1"}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull}
    for role in ("AUTHOR", "COMMITTER"):
        env |= {f"GIT_{role}_NAME": "dev", f"GIT_{role}_EMAIL": "dev@example.com"}
        env |= {f"GIT_{role}_DATE": "2026-01-01T00:00:00Z"}

    def git(*args: str) -> str:
        command = ["git", "-C", str(path), *args]
        return subprocess.run(  # noqa: S603 - fixed command, no shell
            command, env=env, capture_output=True, text=True, check=True
        ).stdout.strip()

    path.mkdir()
    git("init", "-q")
    commits = []
    for files, message in ((case.base, "Initial commit"), (case.head, case.title)):
        for name, text in files.items():
            target = path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", message)
        commits.append(git("rev-parse", "HEAD"))
    base, head = commits
    git("checkout", "-q", base)
    pr = PullRequest(
        repo=f"benchmark/{case.name}", number=0, title=case.title, body=case.body.strip(),
        base_sha=base, head_sha=head,
    )  # fmt: skip
    return Repo(path, base, head), pr


def score(bugs: list[Bug], claims: Iterable[Claim]) -> Score:
    """Match findings to planted bugs by location alone."""
    out = Score()
    well_rated = set()
    for claim in claims:
        hits = {
            i
            for i, bug in enumerate(bugs)
            for p in bug.places
            if claim.path == p.path and claim.start <= p.end and p.start <= claim.end
        }
        out.found |= hits
        out.unmatched += not hits
        well_rated |= {i for i in hits if claim.severity.rank <= bugs[i].severity.rank}
    out.underrated = out.found - well_rated
    return out


def score_case(case: Case, repo: Repo, result: ReviewResult) -> CaseScore:
    """Score one review: each reviewer as it reported, all of them together, and the final review."""

    def raised(*names: str) -> Score:
        reports = [f for run in result.reviewers if run.name in names for f in run.findings]
        merged = cluster(reports, repo)  # also finds the lines of findings that only quote code
        return score(
            case.bugs, (Claim(c.path, c.start_line, c.end_line, c.severity) for c in merged)
        )

    def decided(status: Status) -> Score:
        return score(case.bugs, (_claim(f) for f in result.findings if f.status is status))

    names = [run.name for run in result.reviewers]
    return CaseScore(
        case=case.name,
        bugs=[bug.description for bug in case.bugs],
        reviewers={name: raised(name) for name in names},
        panel=raised(*names),
        final=decided(Status.confirmed),
        asked=decided(Status.needs_human),
        verdict=result.verdict,
        incomplete_reasons=result.incomplete_reasons,
    )


def _claim(finding: Finding) -> Claim:
    anchor = finding.anchor
    lines = (anchor.start_line, anchor.end_line) if anchor else (0, 0)
    return Claim(finding.path, *lines, finding.severity)


def _row(name: str, scores: list[Score], cases: list[CaseScore], others: list[set[int]]) -> Row:
    row = Row(name=name)
    for own, case, rest in zip(scores, cases, others, strict=True):
        row.found += len(own.found)
        row.underrated += len(own.underrated)
        row.only_finder += len(own.found - rest)
        if case.bugs:
            row.unmatched += own.unmatched
        else:
            row.false_alarms += own.unmatched
    return row


def summarise(results: list[ReviewResult], cases: list[CaseScore]) -> list[Row]:
    """A row per reviewer, best first, then the panel as a whole and the final review."""
    rows = []
    for stats in statistics(results):
        name = stats.reviewer
        others = [
            set[int]().union(*(s.found for n, s in c.reviewers.items() if n != name)) for c in cases
        ]
        row = _row(name, [c.reviewers[name] for c in cases], cases, others)
        row.model, row.cost_usd, row.duration_s = stats.model, stats.cost_usd, stats.duration_s
        row.unfinished = sum(
            run.name == name and run.state is not ReviewerState.complete
            for r in results
            for run in r.reviewers
        )
        rows.append(row)
    rows.sort(key=lambda r: (-r.found, r.unmatched + r.false_alarms, r.cost_usd))
    panel = _row(PANEL, [c.panel for c in cases], cases, [c.panel.found for c in cases])
    panel.cost_usd = sum(r.cost_usd for r in rows)
    panel.duration_s = sum(r.duration_s - r.adjudication.duration_s for r in results)
    final = _row(FINAL, [c.final for c in cases], cases, [c.panel.found for c in cases])
    final.cost_usd = sum(r.total.cost_usd for r in results)
    final.duration_s = sum(r.duration_s for r in results)
    panel.unfinished = final.unfinished = sum(not r.complete for r in results)
    return [*rows, panel, final]


def markdown(report: Report) -> str:
    """Render the report."""
    lines = [
        f"# Benchmark\n\n{len(report.cases)} review(s) run, {report.planted} planted bug(s), "
        f"${report.spent_usd:.2f} spent of at most ${report.max_usd:.2f}. "
        f"Adjudicator: {report.adjudicator}.\n",
        "| Reviewer | Model | Bugs found | Rated too low | Only finder | Unmatched | False alarms "
        "| Unfinished | Cost | Time |",
        "|---|---|--:|--:|--:|--:|--:|--:|--:|--:|",
    ]
    lines += [
        f"| {r.name} | {r.model or '-'} | {r.found}/{report.planted} | {r.underrated} | {r.only_finder} "
        f"| {r.unmatched} | {r.false_alarms} | {r.unfinished} | ${r.cost_usd:.3f} | {r.duration_s:.0f}s |"
        for r in report.rows
    ]
    best, final = report.rows[0], report.rows[-1]
    questions = sum(c.asked.unmatched for c in report.cases)
    lost = sum(len(c.panel.found - c.final.found) for c in report.cases)
    lines += [
        f"\nBest single model: {best.name}, with {_result(best)}. The final review: {_result(final)}. "
        f"It also asked a person {questions} question(s) that match no planted bug. "
        f"It did not confirm {lost} planted bug(s) that a reviewer raised, and added {final.only_finder} "
        "that none did.\n",
        "| Case | Planted bug | Raised by | Final review | Verdict |\n|---|---|---|---|---|",
    ]
    for case in report.cases:
        for i, bug in enumerate(case.bugs):
            by = ", ".join(n for n, s in case.reviewers.items() if i in s.found) or "nobody"
            outcome = "asked a person" if i in case.asked.found else "missed"
            outcome = "confirmed" if i in case.final.found else outcome
            lines.append(f"| {case.case} | {bug} | {by} | {outcome} | {case.verdict} |")
        if not case.bugs:
            by = ", ".join(n for n, s in case.reviewers.items() if s.unmatched) or "nobody"
            alarms = f"{case.final.unmatched} false alarm(s), {case.asked.unmatched} question(s)"
            lines.append(f"| {case.case} | none, clean change | {by} | {alarms} | {case.verdict} |")
    notes = [
        f"- {c.case} was incomplete, so its scores are too low: {'; '.join(c.incomplete_reasons)}"
        for c in report.cases
        if c.incomplete_reasons
    ]
    if report.not_run:
        notes.append(f"- Not run, because of the spending cap: {', '.join(report.not_run)}")
    return "\n".join(lines + (["", *notes] if notes else [])) + "\n"


def _result(row: Row) -> str:
    alarms = row.false_alarms + row.unmatched
    return f"{row.found} found, {alarms} unmatched or false, ${row.cost_usd:.3f}"


def run_cases(
    cases: list[Case], config: Config, engine: Engine, max_usd: float, out: Path
) -> Report:
    """Review every case, saving the report after each so that a failure never loses paid work."""
    # The project's exclusions describe its own files. Here they could hide a planted bug.
    everything = config.review.model_copy(update={"exclude": []})
    config = config.model_copy(update={"review": everything})
    env = dict(os.environ)
    for ref in (*config.panel, config.adjudicator):
        # As in `wisdom review`: nothing started from here on can inherit a key.
        os.environ.pop(config.provider(ref.provider).api_key_env, None)
    results: list[ReviewResult] = []
    scores: list[CaseScore] = []
    report = None
    spent = 0.0
    for number, case in enumerate(cases, 1):
        # A review is never given less than its usual cap: a starved one would score unfairly.
        if spent + config.limits.max_usd > max_usd:
            break
        log.info("case %d of %d: %s", number, len(cases), case.name)
        with (
            tempfile.TemporaryDirectory(prefix="wisdom-") as tmp,
            Gateway(config, env) as gateway,
        ):
            repo, pr = build(case, Path(tmp) / "repo")
            (out / "reviews").mkdir(parents=True, exist_ok=True)  # must work before money is spent
            result = review(repo, config, engine, gateway, pr)
            spent += result.total.cost_usd
            text = gateway.redact(result.model_dump_json(indent=2))
            (out / "reviews" / f"{case.name}.json").write_text(text, encoding="utf-8")
            results.append(result)
            scores.append(score_case(case, repo, result))
        report = Report(
            adjudicator=config.adjudicator.model,
            spent_usd=spent,
            max_usd=max_usd,
            planted=sum(len(c.bugs) for c in scores),
            rows=summarise(results, scores),
            cases=scores,
            not_run=[c.name for c in cases[number:]],
        )
        (out / "scores.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
        (out / "report.md").write_text(markdown(report), encoding="utf-8")
    if report is None:
        raise ConfigError(
            f"the total cap must allow at least one review (${config.limits.max_usd:.2f})"
        )
    return report
