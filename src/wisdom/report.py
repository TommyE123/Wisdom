"""Renders one review from a result.

Titles, descriptions and paths come from models that read untrusted code, so they are neutralised first:
no mentions, no raw HTML, no images or disguised links, no hidden comments.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from .models import Finding, ReviewerState, ReviewResult, Severity, Status, Verdict

BODY_LIMIT = 60_000
ZW = "\u200b"
REVIEW_MARK = "<!-- wisdom:review:"
_FINDING_MARK = re.compile(r"<!-- wisdom:finding:([0-9a-f]{16}) -->")

HEADLINE = {
    Verdict.approve: "Approve",
    Verdict.comment: "Comment",
    Verdict.request_changes: "Request changes",
}


def clean(text: str, limit: int = 4000) -> str:
    """Make untrusted prose safe to post. Works by inserting zero-width spaces, so it reads the same."""
    text = "".join(c for c in text if c in "\n\t" or c.isprintable()).strip()
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    text = re.sub(r"<(?=[A-Za-z/!?])", "<" + ZW, text)
    text = re.sub(r"@(?=\w)", "@" + ZW, text)
    text = re.sub(r"#(?=\d)", "#" + ZW, text)
    return re.sub(r"\](?=[(\[:])", "]" + ZW, text)


def line(text: str, limit: int = 160) -> str:
    return clean(" ".join(text.split()), limit)


def code_span(text: str) -> str:
    return f"`{' '.join(text.replace('`', '').split()) or '?'}`"


def fence(code: str, info: str = "") -> str:
    longest = max((len(m) for m in re.findall(r"`+", code)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{info}\n{code}\n{ticks}"


def finding_mark(finding: Finding) -> str:
    return f"<!-- wisdom:finding:{finding.fingerprint} -->"


def marked_fingerprint(body: str) -> str | None:
    match = _FINDING_MARK.search(body)
    return match[1] if match else None


def run_id(result: ReviewResult) -> str:
    return hashlib.sha256(f"{result.pr.head_sha}{result.started_at}".encode()).hexdigest()[:16]


def _where(finding: Finding) -> str:
    if not finding.anchor:
        return code_span(finding.path)
    a = finding.anchor
    span = str(a.start_line) if a.start_line == a.end_line else f"{a.start_line}-{a.end_line}"
    return code_span(f"{a.path}:{span}")


def _found_by(finding: Finding, show: bool) -> str:
    return f"\n\n<sub>Found by {line(', '.join(finding.reviewers))}</sub>" if show else ""


def _detail(finding: Finding, show_reviewers: bool, *, suggest: bool) -> str:
    parts = [clean(finding.problem)]
    if finding.impact:
        parts.append(f"**Impact:** {clean(finding.impact)}")
    if finding.status is Status.needs_human:
        parts.append(f"**To settle:** {clean(finding.reason)}")
    if finding.fix:
        parts.append(f"**Fix:** {clean(finding.fix)}")
    if finding.replacement is not None and finding.anchor and finding.replacement != finding.anchor.code:
        parts.append(fence(finding.replacement.rstrip("\n"), "suggestion" if suggest else ""))
    return "\n\n".join(p for p in parts if p) + _found_by(finding, show_reviewers)


def is_inline(finding: Finding) -> bool:
    return finding.status is Status.confirmed and finding.anchor is not None and finding.anchor.in_diff


def inline_comment(finding: Finding, show_reviewers: bool) -> dict[str, Any]:
    if finding.anchor is None:
        raise ValueError("finding has no anchor")
    a = finding.anchor
    title = f"**{finding.severity.value.capitalize()}: {line(finding.title)}**"
    comment: dict[str, Any] = {
        "path": a.path,
        "line": a.end_line,
        "side": "RIGHT",
        "body": f"{title}\n\n{_detail(finding, show_reviewers, suggest=True)}\n\n{finding_mark(finding)}",
    }
    if a.start_line != a.end_line:
        comment |= {"start_line": a.start_line, "start_side": "RIGHT"}
    return comment


def _reviewer_table(result: ReviewResult) -> str:
    rows = [
        "| Reviewer | Model | Result | Raised | Confirmed | Cost | Time |",
        "|---|---|---|--:|--:|--:|--:|",
    ]
    for run in result.reviewers:
        confirmed = sum(f.status is Status.confirmed and run.name in f.reviewers for f in result.findings)
        state = run.state.value + (
            f": {line(run.error, 120)}" if run.state is not ReviewerState.complete else ""
        )
        rows.append(
            f"| {line(run.name)} | {code_span(run.model)} | {state.replace('|', '/')} | {len(run.findings)} "
            f"| {confirmed} | ${run.usage.cost_usd:.3f} | {run.duration_s:.0f}s |"
        )
    a = result.adjudication
    missed = sum(f.status is Status.confirmed and "adjudicator" in f.reviewers for f in result.findings)
    rows.append(
        f"| Adjudicator | {code_span(a.model)} | {'complete' if not a.error else line(a.error, 120)} | "
        f"| {missed} missed by all | ${a.usage.cost_usd:.3f} | {a.duration_s:.0f}s |"
    )
    return "\n".join(rows)


def _details(summary: str, body: str) -> str:
    return f"<details>\n<summary>{summary}</summary>\n\n{body}\n\n</details>"


def render(
    result: ReviewResult,
    verdict: Verdict,
    *,
    show_reviewers: bool = True,
    inline: set[str] | None = None,
    already_open: dict[str, str] | None = None,
    notes: list[str] | None = None,
) -> str:
    """The review body. Findings in `inline` get one line here because their detail is on the diff."""
    inline = inline or set()
    already_open = already_open or {}
    by_status = {s: [f for f in result.findings if f.status is s] for s in Status}
    confirmed = by_status[Status.confirmed]
    counts = [f"{len(confirmed)} confirmed"]
    if by_status[Status.needs_human]:
        counts.append(f"{len(by_status[Status.needs_human])} for human judgement")
    if by_status[Status.rejected]:
        counts.append(f"{len(by_status[Status.rejected])} rejected")
    if by_status[Status.unverified]:
        counts.append(f"{len(by_status[Status.unverified])} unverified")
    parts = [f"## Wisdom: {HEADLINE[verdict]}", " · ".join(counts)]
    if not result.complete:
        reasons = "; ".join(line(r, 300) for r in result.incomplete_reasons)
        parts.append(f"> **This review is incomplete:** {reasons}. Do not read it as a clean result.")
    parts += [f"> {line(n, 400)}" for n in notes or []]
    if result.summary:
        parts.append(clean(result.summary, 2000))

    for severity in Severity:
        group = [f for f in confirmed if f.severity is severity]
        if not group:
            continue
        parts.append(f"### {severity.value.capitalize()}")
        for f in group:
            head = f"**{line(f.title)}** ({_where(f)})"
            if f.fingerprint in already_open:
                parts.append(
                    f"- {head}: still open, [see the earlier comment]({already_open[f.fingerprint]})"
                )
            elif f.id in inline:
                parts.append(f"- {head}")
            else:
                parts.append(f"{head}\n\n{_detail(f, show_reviewers, suggest=False)}")
    if by_status[Status.needs_human]:
        items = [
            f"**{line(f.title)}** ({_where(f)}, {f.severity.value})\n\n{_detail(f, show_reviewers, suggest=False)}"
            for f in by_status[Status.needs_human]
        ]
        parts.append("### Needs human judgement\n\n" + "\n\n".join(items))
    if by_status[Status.unverified]:
        parts.append(
            f"{len(by_status[Status.unverified])} finding(s) were raised but never verified, so they are not "
            "shown here. They are in the run's `result.json` artifact."
        )

    footer = []
    if show_reviewers and result.reviewers:
        footer.append(_details("Reviewers and cost", _reviewer_table(result)))
    if result.files_excluded:
        listed = "\n".join(f"- {code_span(p)}" for p in result.files_excluded[:100])
        footer.append(_details(f"{len(result.files_excluded)} changed file(s) not reviewed", listed))
    approx = "about " if result.total.cost_estimated else ""
    footer.append(
        f"<sub>Commit {result.pr.head_sha[:12]} · {approx}${result.total.cost_usd:.2f} of "
        f"${result.budget_usd:.2f} · {result.total.input_tokens:,} tokens in, "
        f"{result.total.output_tokens:,} out · {result.duration_s / 60:.1f} min · "
        f"Wisdom {line(result.wisdom_version)}, OpenCodeReview {line(result.engine_version)}</sub>"
    )
    footer.append(f"{REVIEW_MARK}{run_id(result)} -->")
    tail = "\n\n".join(footer)
    body = "\n\n".join(parts)
    room = BODY_LIMIT - len(tail)
    if len(body) > room:
        body = body[:room].rsplit("\n\n", 1)[0] + "\n\n*Shortened; the full result is in the run's artifact.*"
    return f"{body}\n\n{tail}"
