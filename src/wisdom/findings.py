"""Mechanical deduplication.

Deliberately cautious: wrongly merging two bugs loses one, while a missed duplicate is still caught by the
adjudicator. Only reports with the same wording about the same code are merged here.
"""

from __future__ import annotations

import hashlib
import re

from .models import Candidate, RawFinding, Severity
from .repo import Repo, quote_lines


def _words(text: str) -> list[str]:
    """The words and operators in order, so other punctuation, case and spacing are ignored."""
    return re.findall(r"\w+|[-<>=≤≥≠!+*/%&|^~]+", text.lower())


def _place(finding: RawFinding, repo: Repo) -> RawFinding:
    """Fill in a missing location when the quoted code can be found."""
    if finding.start_line or not finding.existing_code:
        return finding
    found = repo.locate(finding.path, finding.existing_code)
    return (
        finding.model_copy(update={"start_line": found.start, "end_line": found.end})
        if found
        else finding
    )


def _same(a: RawFinding, b: RawFinding) -> bool:
    if a.path != b.path:
        return False
    if a.start_line and b.start_line:
        together = a.start_line <= b.end_line and b.start_line <= a.end_line
    else:
        together = a.start_line == b.start_line and quote_lines(a.existing_code) == quote_lines(
            b.existing_code
        )
    return together and _words(a.message) == _words(b.message)


def cluster(findings: list[RawFinding], repo: Repo) -> list[Candidate]:
    """Merge identically worded reports into candidates, keeping every report."""
    groups: list[list[RawFinding]] = []
    for finding in (_place(f, repo) for f in findings):
        # Every member must match, so A~B~C chains cannot swallow a different finding.
        home = next((g for g in groups if all(_same(finding, other) for other in g)), None)
        if home is None:
            groups.append([finding])
        else:
            home.append(finding)
    groups.sort(key=lambda g: (g[0].path, g[0].start_line))
    return [_candidate(f"C{i}", group) for i, group in enumerate(groups, 1)]


def _candidate(identifier: str, reports: list[RawFinding]) -> Candidate:
    located = [r for r in reports if r.start_line]
    worst = min(reports, key=lambda r: r.severity.rank)
    return Candidate(
        id=identifier,
        path=reports[0].path,
        start_line=min((r.start_line for r in located), default=0),
        end_line=max((r.end_line for r in located), default=0),
        severity=Severity(worst.severity),
        category=worst.category,
        reports=reports,
    )


def fingerprint(path: str, code: str) -> str:
    """Stable across pushes that move the code without changing it."""
    return hashlib.sha256("\n".join([path, *quote_lines(code)]).encode()).hexdigest()[:16]
