"""Renders one review from a result.

Titles, descriptions and paths come from models that read untrusted code, so they are neutralised first:
no mentions, no raw HTML, no images or disguised links, no hidden comments.
"""

import hashlib
import html
import re
import unicodedata
from typing import Any

from .models import (
    EarlierComment,
    Finding,
    ReviewerState,
    ReviewResult,
    Severity,
    Status,
    Verdict,
)
from .pipeline import still_open

BODY_LIMIT = 60_000
MAX_PARTICIPANTS = 6
# Unicode categories: accents, mathematical and currency signs, dashes and quotation marks.
_MEANINGFUL = {"Mn", "Mc", "Sm", "Sc", "Pd", "Pi", "Pf"}
PATH_LIMIT = 120
ZW = "\u200b"
REVIEW_MARK = "<!-- wisdom:review:"
_FINDING_MARK = re.compile(r"<!-- wisdom:finding:([0-9a-f]{16}) -->")

_OLDER = (
    "<details>\n<summary>🦉 Older Wisdom review. "
    "Only its comments on the code were checked again.</summary>"
)

HEADLINE = {
    Verdict.approve: "✅ Approve",
    Verdict.comment: "💬 Comment",
    Verdict.request_changes: "🛑 Request changes",
}
SEVERITY = {
    Severity.critical: "🔴 Critical",
    Severity.high: "🟠 High",
    Severity.medium: "🟡 Medium",
    Severity.low: "🔵 Low",
}

UNCONFIRMED = {
    Status.needs_human: "🤔 Needs human judgement",
    Status.unverified: "❔ Not checked",
    Status.rejected: "🗑️ Rejected",
}


def clean(text: str, limit: int = 4000) -> str:
    """Make untrusted prose safe to post. Works by inserting zero-width spaces, so it reads the same."""
    text = "".join(c for c in text if c in "\n\t" or c.isprintable()).strip()
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    # A code fence could offer a suggestion we never checked, or swallow the rest of the review.
    text = re.sub(r"(`{2}|~{2})(?=[`~])", r"\1" + ZW, text)
    text = re.sub(r"&(?=#?\w+;)", "&" + ZW, text)  # an entity such as &commat; decodes to @
    text = re.sub(r"<(?=[A-Za-z/!?])", "<" + ZW, text)
    text = re.sub(r"@(?=[\w<])", "@" + ZW, text)  # Azure DevOps mentions look like @<id>
    text = re.sub(r"#(?=\d)", "#" + ZW, text)
    return re.sub(r"\](?=[(\[:])", "]" + ZW, text)


def line(text: str, limit: int = 160) -> str:
    """Clean untrusted text and keep it on one line."""
    return clean(" ".join(text.split()), limit)


def code_span(text: str) -> str:
    """Inline code that cannot break out of its backticks."""
    return f"`{' '.join(text.replace('`', '').split()) or '?'}`"


def fence(code: str, info: str = "") -> str:
    """A code block that its content cannot close."""
    longest = max((len(m) for m in re.findall(r"`+", code)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{info}\n{code}\n{ticks}"


def finding_mark(finding: Finding) -> str:
    """Hidden marker that recognises this finding on later runs."""
    return f"<!-- wisdom:finding:{finding.fingerprint} -->"


def marked_fingerprint(body: str) -> str | None:
    """The fingerprint in a comment Wisdom posted earlier, if any."""
    # Ours comes last; anything earlier is text we quoted.
    marks: list[str] = _FINDING_MARK.findall(body)
    return marks[-1] if marks else None


def claim(body: str) -> tuple[Severity, str]:
    """What a comment of ours said, without who raised it, for the adjudicator to check again."""
    text = re.sub(
        r"(?ms)^(`{3,})\w*\n.*?^\1$", "", body
    )  # a diagram, or code that would replace it
    text = text.split("<sub>Found by ")[0].split("<!-- wisdom:")[0].replace(ZW, "")
    title = text.partition("\n")[0]
    # Ours always names one. If someone edited it out, treat the comment as serious.
    severity = next((s for s, label in SEVERITY.items() if label in title), Severity.high)
    return severity, re.sub(r"\n{3,}", "\n\n", text).strip()


def fixed_comment(body: str, sha: str, reason: str) -> str:
    """An earlier comment, marked as fixed. Without its marker, the same bug would be raised anew."""
    original = _FINDING_MARK.sub("", body).replace("```suggestion", "```").strip()
    return f"✅ **Fixed in {sha[:12]}:** {line(reason, 400)}\n\n{_details('Original comment', original)}"


def folded(body: str) -> str:
    """An older review, folded. Its marker stays last, because that is how we recognise it."""
    text, mark, identifier = body.rpartition(REVIEW_MARK)
    if text.startswith(_OLDER):
        return body
    return f"{_OLDER}\n\n{text.strip()}\n\n</details>\n\n{mark}{identifier}"


def run_id(result: ReviewResult) -> str:
    """Identifies a result, so publishing it twice is harmless."""
    return hashlib.sha256(f"{result.pr.head_sha}{result.started_at}".encode()).hexdigest()[:16]


def _where(finding: Finding) -> str:
    if not finding.anchor:
        return code_span(finding.path)
    a = finding.anchor
    span = str(a.start_line) if a.start_line == a.end_line else f"{a.start_line}-{a.end_line}"
    return code_span(f"{a.path}:{span}")


def _found_by(finding: Finding, show: bool) -> str:
    return f"\n\n<sub>Found by {line(', '.join(finding.reviewers))}</sub>" if show else ""


def _label(text: str) -> str:
    """Text that Mermaid, HTML and Markdown can't act on: other ASCII becomes its full-width twin."""

    def safe(c: str) -> str:
        if c.isalnum() or c in " .,_-+*/=()'?!…":
            return c
        if "!" <= c <= "~":
            return chr(ord(c) + 0xFEE0)
        # Losing an accent, a quote or a sign such as ≥ could change what the step says.
        return c if unicodedata.category(c) in _MEANINGFUL else " "

    return " ".join("".join(map(safe, text.replace("`", ""))).split())


def _diagram(finding: Finding) -> str:
    """Draw how a serious bug happens. The model only supplies labels; every statement is ours."""
    serious = finding.severity in (Severity.critical, Severity.high)
    if finding.status is not Status.confirmed or not serious or not finding.steps:
        return ""
    ids: dict[str, str] = {}
    arrows = []
    for step in finding.steps:
        source, target, text = map(_label, (step.source, step.target, step.text))
        if not (source and target and text):
            return ""
        start = ids.setdefault(source, f"p{len(ids) + 1}")
        end = ids.setdefault(target, f"p{len(ids) + 1}")
        arrows.append(f"{start}-x{end}: 💥 {text}" if step.fault else f"{start}->>{end}: {text}")
    if len(ids) > MAX_PARTICIPANTS:
        return ""
    people = [f"participant {key} as {name}" for name, key in ids.items()]
    return fence("\n    ".join(["sequenceDiagram", "autonumber", *people, *arrows]), "mermaid")


def without_diagrams(result: ReviewResult) -> ReviewResult:
    """The same result with nothing to draw."""
    findings = [f.model_copy(update={"steps": []}) for f in result.findings]
    return result.model_copy(update={"findings": findings})


def _detail(finding: Finding, show_reviewers: bool, *, suggest: bool) -> str:
    parts = [clean(finding.problem)]
    if finding.impact:
        parts.append(f"**Impact:** {clean(finding.impact)}")
    parts.append(_diagram(finding))
    if finding.status is Status.needs_human:
        parts.append(f"**To settle:** {clean(finding.reason)}")
    if finding.fix:
        parts.append(f"**Fix:** {clean(finding.fix)}")
    if (
        finding.replacement is not None
        and finding.anchor
        and finding.replacement != finding.anchor.code
    ):
        parts.append(fence(finding.replacement.rstrip("\n"), "suggestion" if suggest else ""))
    return "\n\n".join(p for p in parts if p) + _found_by(finding, show_reviewers)


def is_inline(finding: Finding) -> bool:
    """Whether the finding can be a comment on the diff."""
    return (
        finding.status is Status.confirmed and finding.anchor is not None and finding.anchor.in_diff
    )


def inline_comment(finding: Finding, show_reviewers: bool) -> dict[str, Any]:
    """GitHub's payload for one comment on the diff."""
    if finding.anchor is None:
        raise ValueError("finding has no anchor")
    a = finding.anchor
    title = f"**{SEVERITY[finding.severity]}: {line(finding.title)}**"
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
        confirmed = sum(
            f.status is Status.confirmed and run.name in f.reviewers for f in result.findings
        )
        state = run.state.value + (
            f": {line(run.error, 120)}" if run.state is not ReviewerState.complete else ""
        )
        rows.append(
            f"| {line(run.name)} | {code_span(run.model)} | {state.replace('|', '/')} | {len(run.findings)} "
            f"| {confirmed} | ${run.usage.cost_usd:.3f} | {run.duration_s:.0f}s |"
        )
    a = result.adjudication
    rows.append(
        f"| Adjudicator | {code_span(a.model)} | {'complete' if not a.error else line(a.error, 120)} | "
        f"| | ${a.usage.cost_usd:.3f} | {a.duration_s:.0f}s |"
    )
    return "\n".join(rows)


def _details(summary: str, body: str) -> str:
    return f"<details>\n<summary>{summary}</summary>\n\n{body}\n\n</details>"


def _counts(result: ReviewResult) -> str:
    labels = {
        Status.confirmed: "confirmed",
        Status.needs_human: "for human judgement",
        Status.rejected: "rejected",
        Status.unverified: "not checked",
    }
    totals = {s: sum(f.status is s for f in result.findings) for s in labels}
    return " · ".join(
        f"{totals[s]} {label}" for s, label in labels.items() if totals[s] or s is Status.confirmed
    )


def _heading(finding: Finding) -> str:
    """One line that says what a finding is, in HTML because `<summary>` ignores Markdown."""
    label = UNCONFIRMED.get(finding.status)
    title = re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(line(finding.title)))
    where = html.escape(_where(finding).strip("`"))
    severity = f", {finding.severity.value}" if label else ""
    heading = (
        f"<b>{label or SEVERITY[finding.severity]}:</b> {title} (<code>{where}</code>{severity})"
    )
    # Outside `<summary>` Markdown still applies, even inside `<code>`: __init__.py would turn bold.
    return re.sub(r"[\\`*_~\[\]]", lambda c: f"&#{ord(c[0])};", heading)


def _entries(
    result: ReviewResult, inline: set[str], already_open: dict[str, str], show_reviewers: bool
) -> list[tuple[str, str]]:
    """Each finding a person should see, worst first: in full, and as one line for a long review."""
    confirmed = [f for f in result.findings if f.status is Status.confirmed]
    human = [f for f in result.findings if f.status is Status.needs_human]
    unchecked = [f for f in result.findings if f.status is Status.unverified]
    entries = []
    for f in [*sorted(confirmed, key=lambda f: f.severity.rank), *human, *unchecked]:
        head = _heading(f)
        if f.id in inline:
            full = f"{head}: see the comment on the code."
        elif f.status is Status.confirmed and f.fingerprint in already_open:
            link = f"[see the earlier comment]({already_open[f.fingerprint]})"
            # The code is the same but the defect may not be, so say what this one is.
            full = f"{head}: {line(f.problem, 300)} Raised before, {link}."
            full += _found_by(f, show_reviewers)
        else:
            full = _details(head, _detail(f, show_reviewers, suggest=False))
        entries.append((full, head))
    return entries


def _rejected(result: ReviewResult, show_reviewers: bool) -> list[tuple[str, str]]:
    """What was turned down and why, folded into one entry, so that a wrong rejection can be spotted."""
    rejected = [f for f in result.findings if f.status is Status.rejected]
    if not rejected:
        return []
    items = [
        f"{_heading(f)}\n\n{clean(f.problem)}\n\n"
        f"**Why it was rejected:** {clean(f.reason)}{_found_by(f, show_reviewers)}"
        for f in rejected
    ]
    head = f"{len(rejected)} rejected finding(s)"
    short = f"{head}. This review is too long to list them; they are in the run's artifact."
    return [(_details(f"{head}, and why", "\n\n".join(items)), short)]


def _still_open(comments: list[EarlierComment]) -> list[tuple[str, str]]:
    """Links to earlier comments that weren't fixed, or that nobody could settle."""
    if not comments:
        return []
    items = []
    for c in comments:
        title = line(c.claim.partition("\n")[0].replace("**", ""))
        state = (
            "still there"
            if c.status in (Status.confirmed, Status.duplicate)
            else "may still be there"
        )
        items.append(f"- {title} ({_where_was(c)}): {state}, [see the comment]({c.url}).")
    head = f"{len(comments)} earlier comment(s) still open"
    return [(_details(head, "\n".join(items)), f"{head}.")]


def _where_was(comment: EarlierComment) -> str:
    return code_span(f"{comment.path}:{comment.line}" if comment.line else comment.path)


def _short(path: str) -> str:
    """Long paths lose their middle, so that the file's own name stays."""
    return path if len(path) <= PATH_LIMIT else f"{path[:40]}…{path[-79:]}"


def _footer(result: ReviewResult, show_reviewers: bool) -> str:
    parts = []
    if show_reviewers and result.reviewers:
        parts.append(_details("📊 Reviewers and cost", _reviewer_table(result)))
    if result.files_excluded:
        listed = "\n".join(f"- {code_span(_short(p))}" for p in result.files_excluded[:100])
        parts.append(_details(f"{len(result.files_excluded)} changed file(s) not reviewed", listed))
    approx = "about " if result.total.cost_estimated else ""
    parts.append(
        f"<sub>Commit {result.pr.head_sha[:12]} · {approx}${result.total.cost_usd:.2f} of "
        f"${result.budget_usd:.2f} · {result.total.input_tokens:,} tokens in, "
        f"{result.total.output_tokens:,} out · {result.duration_s / 60:.1f} min · "
        f"Wisdom {line(result.wisdom_version)}, "
        f"OpenCodeReview {line(result.engine_version)}</sub>"
    )
    parts.append(f"{REVIEW_MARK}{run_id(result)} -->")
    return "\n\n".join(parts)


def render(
    result: ReviewResult,
    *,
    show_reviewers: bool = True,
    inline: set[str] | None = None,
    already_open: dict[str, str] | None = None,
    notes: list[str] | None = None,
) -> str:
    """The review body."""
    parts = [f"## 🦉 Wisdom: {HEADLINE[result.verdict]}", _counts(result)]
    if not result.complete:
        reasons = "; ".join(line(r, 300) for r in result.incomplete_reasons)
        parts.append(
            f"> ⚠️ **This review is incomplete:** {reasons}. Do not read it as a clean result."
        )
    parts += [f"> {line(n, 400)}" for n in notes or []]
    unnamed = sum(
        r.state is not ReviewerState.failed and not r.commit_confirmed for r in result.reviewers
    )
    if unnamed:
        parts.append(
            f"> The commit that {unnamed} of {len(result.reviewers)} reviewers looked at couldn't be "
            "confirmed, because the review engine didn't name it. Their findings are included."
        )
    if skipped := [r for r in result.reviewers if r.attempts == 0]:
        reasons = "; ".join(line(r.error) for r in skipped)
        parts.append(
            f"> {len(skipped)} of {len(result.reviewers)} reviewers were skipped: {reasons}. Choose "
            "another model in the configuration."
        )
    if result.files_excluded:
        parts.append(
            f"> {len(result.files_excluded)} changed file(s) were not reviewed, listed below."
        )
    unverified = sum(f.status is Status.unverified for f in result.findings)
    if unverified:
        parts.append(
            f"> {unverified} finding(s) were raised but never checked. They come last, in the "
            "reviewer's own words, and may be wrong."
        )
    entries = _entries(result, inline or set(), already_open or {}, show_reviewers)
    entries += _still_open(still_open(result.pr.earlier, result.findings))
    rejected = _rejected(result, show_reviewers)
    entries += rejected
    tail = _footer(result, show_reviewers)
    shown = [full for full, _ in entries]
    body = "\n\n".join([*parts, *shown, tail])
    if len(body) > BODY_LIMIT and rejected:  # these go before anything about a real finding does
        shown[-1] = rejected[0][1]
        body = "\n\n".join([*parts, *shown, tail])
    if len(body) > BODY_LIMIT and any(f.steps for f in result.findings):
        return render(
            without_diagrams(result), show_reviewers=show_reviewers, inline=inline,
            already_open=already_open, notes=notes,
        )  # fmt: skip
    if len(body) > BODY_LIMIT:
        parts.append("*Shortened; the full result is in the run's artifact.*")
        # Whole entries only: a cut inside one would swallow the footer. The least serious go first.
        for i in reversed(range(len(entries))):
            shown[i] = entries[i][1]
            body = "\n\n".join([*parts, *shown, tail])
            if len(body) <= BODY_LIMIT:
                break
        while len(body) > BODY_LIMIT and shown:
            shown.pop()
            body = "\n\n".join([*parts, *shown, tail])
    return body
