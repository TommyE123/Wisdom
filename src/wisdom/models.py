"""JSON contracts shared between stages.

`ReviewResult` is written by the review job and read by the publish job. The publish job treats it as
untrusted, so everything here is validated on load.
"""

from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, TypeAdapter, ValidationError

SCHEMA = "wisdom.result/v1"


class Model(BaseModel):
    """Base for contracts; unknown fields are errors."""

    model_config = ConfigDict(extra="forbid")


class Severity(StrEnum):
    """How bad a defect is."""

    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"

    @property
    def rank(self) -> int:
        """0 is the most severe."""
        return list(Severity).index(self)

    @property
    def serious(self) -> bool:
        """Whether it is critical or high."""
        return self in (Severity.critical, Severity.high)


class Status(StrEnum):
    """What adjudication decided."""

    confirmed = "confirmed"
    needs_human = "needs_human"
    rejected = "rejected"
    duplicate = "duplicate"
    unverified = "unverified"  # adjudication did not reach it
    fixed = "fixed"  # only for a comment from an earlier review
    answered = "answered"  # the owner's reply to such a comment says why the code stays as it is


class Verdict(StrEnum):
    """The outcome, in GitHub's vocabulary."""

    approve = "APPROVE"
    comment = "COMMENT"
    request_changes = "REQUEST_CHANGES"


class Usage(Model):
    """Model calls, tokens and cost."""

    calls: int = 0
    failed_calls: int = 0
    refused_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    # True when a response carried no usage or never arrived, so the reservation was charged instead.
    cost_estimated: bool = False


class RawFinding(Model):
    """One comment as a reviewer produced it, normalised to Wisdom's vocabulary."""

    reviewer: str
    path: str
    start_line: int = 0  # 0: the engine could not locate it
    end_line: int = 0
    severity: Severity = Severity.medium
    category: str = "other"
    message: str
    existing_code: str = ""
    suggestion: str = ""


class Candidate(RawFinding):
    """A raw finding, numbered for the adjudicator."""

    id: str
    reply: str = ""  # the owner's, to a comment from an earlier review


class Anchor(Model):
    """Verified location of the faulty code at head."""

    path: str
    start_line: int
    end_line: int
    code: str
    in_diff: bool  # GitHub accepts an inline comment on this range


class Step(BaseModel):
    """One step of how a bug happens. It comes from a model, so it is only ever drawn as a label."""

    source: str = Field(max_length=40, description="What acts: a function, service or person")
    target: str = Field(max_length=40, description="What it acts on; may equal source")
    text: str = Field(max_length=100, description="What happens, in at most 60 characters")
    fault: bool = Field(default=False, description="true on the one step that goes wrong")


_STEPS = TypeAdapter(Annotated[list[Step], Field(min_length=2, max_length=8)])


def _steps_or_none(value: Any) -> list[Step]:
    """A diagram is an extra: bad steps must not cost a valid finding, or a paid retry."""
    try:
        return _STEPS.validate_python(value)
    except ValidationError:
        return []


Steps = Annotated[list[Step], BeforeValidator(_steps_or_none)]


class Finding(Model):
    """A candidate after adjudication."""

    id: str
    status: Status
    reviewers: list[str]
    path: str
    line: int = 0  # where the reviewer pointed, if nothing was verified; 0: unknown
    severity: Severity
    category: str
    title: str
    problem: str = ""
    impact: str = ""
    reason: str = ""  # why the adjudicator decided this, or why Wisdom downgraded it
    disputed: bool = False  # the adjudicator rejected it, but a reviewer called it serious
    fix: str = ""
    replacement: str | None = None  # exact replacement for the anchored lines
    anchor: Anchor | None = None
    duplicate_of: str | None = None
    steps: Steps = Field(default_factory=list)  # how it happens, for a diagram
    fingerprint: str = Field(default="", pattern=r"^(?:[0-9a-f]{16})?$")


class ReviewerState(StrEnum):
    """How much of its work a reviewer finished."""

    complete = "complete"
    partial = "partial"
    failed = "failed"


class ReviewerRun(Model):
    """One reviewer's run."""

    name: str
    provider: str
    model: str
    state: ReviewerState
    error: str = ""
    attempts: int = 1  # 0: it never started, because its model isn't offered
    duration_s: float = 0.0
    files_selected: int = 0
    files_completed: int = 0
    commit_confirmed: bool = False  # the engine named the head commit as what it reviewed
    usage: Usage = Field(default_factory=Usage)
    findings: list[RawFinding] = Field(default_factory=list)


class Adjudication(Model):
    """How adjudication went."""

    provider: str
    model: str
    verified: bool = False  # every candidate received a decision
    error: str = ""
    duration_s: float = 0.0
    usage: Usage = Field(default_factory=Usage)


class EarlierComment(Model):
    """A comment on the code from an earlier review, and what the adjudicator says about it now."""

    id: int
    url: str
    path: str
    line: int = 0  # 0: GitHub considers the comment outdated
    commit: str  # the commit it was made on
    severity: Severity
    claim: str
    fingerprint: str
    reply: str = ""  # what the owner replied, if anything
    status: Status = Status.unverified
    reason: str = ""
    disputed: bool = False  # the adjudicator called it wrong, but it is serious
    duplicate_of: str | None = None  # a finding of this review


class PullRequest(Model):
    """The pull request and the exact commits under review."""

    repo: str
    number: int
    title: str = ""
    body: str = ""
    base_sha: str
    head_sha: str
    on_default_branch: bool = False
    earlier: list[EarlierComment] = Field(default_factory=list)


class ReviewResult(Model):
    """Everything one review produced."""

    schema_version: str = SCHEMA
    wisdom_version: str
    engine_version: str
    config_sha256: str
    started_at: str
    duration_s: float
    pr: PullRequest
    merge_base: str
    files_reviewed: list[str]
    files_excluded: list[str]
    verdict: Verdict
    complete: bool
    incomplete_reasons: list[str] = Field(default_factory=list)
    reviewers: list[ReviewerRun]
    adjudication: Adjudication
    findings: list[Finding]
    total: Usage
    budget_usd: float
