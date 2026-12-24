"""Mechanical deduplication.

Deliberately cautious: wrongly merging two bugs loses one, while a missed duplicate is still caught by the
adjudicator. Only near-identical reports about the same code are merged here.
"""

from __future__ import annotations

import hashlib
import re

from .models import Candidate, RawFinding, Severity
from .repo import Repo, quote_lines

SIMILARITY = 0.6
_STOP = frozenset(
    re.findall(
        r"\w+", "the a an is are be to of in on and or it this that for with as if not can will"
    )
)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]+", text.lower()) if w not in _STOP}


def similarity(a: str, b: str) -> float:
    """Word overlap between two messages, from 0 to 1."""
    left, right = _words(a), _words(b)
    return (
        len(left & right) / len(left | right) if left and right else float(a.strip() == b.strip())
    )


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
    return together and similarity(a.message, b.message) >= SIMILARITY


def cluster(findings: list[RawFinding], repo: Repo) -> list[Candidate]:
    """Merge near-identical reports into candidates, keeping every report."""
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
