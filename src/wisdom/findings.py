"""Prepare the reviewers' findings for the adjudicator, which is what merges duplicates."""

import hashlib

from .models import Candidate, RawFinding
from .repo import Repo, quote_lines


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


def to_candidates(findings: list[RawFinding], repo: Repo) -> list[Candidate]:
    """Number every finding, in file and line order, so likely duplicates are judged together."""
    placed = sorted((_place(f, repo) for f in findings), key=lambda f: (f.path, f.start_line))
    return [Candidate(id=f"C{i}", **dict(f)) for i, f in enumerate(placed, 1)]


def fingerprint(path: str, code: str) -> str:
    """Stable across pushes that move the code without changing it."""
    return hashlib.sha256("\n".join([path, *quote_lines(code)]).encode()).hexdigest()[:16]
