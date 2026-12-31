import json
import time

import pytest

from wisdom.adjudicate import DOUBT, RECHECK, Adjudicator, Decision, _near, verify_quote
from wisdom.config import Publish
from wisdom.findings import fingerprint, to_candidates
from wisdom.gateway import Response
from wisdom.models import EarlierComment, Finding, RawFinding, Severity, Status, Usage
from wisdom.repo import Repo, RepoError

from .conftest import commit, git

PATH = "shop/pricing.py"
DIVISION = "    return total(items) / len(items)"


def tool_call(name, **arguments):
    return {
        "id": "t",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


class FakeLane:
    """Plays a script: each entry answers one model call."""

    def __init__(self, *script):
        self.script = list(script)
        self.payloads = []

    def recorded(self):
        return Usage()

    def call(self, payload, deadline=None):
        self.payloads.append(json.loads(json.dumps(payload)))
        step = self.script.pop(0)
        if isinstance(step, Response):
            return step
        message = (
            {"role": "assistant", "content": None, "tool_calls": [step]}
            if isinstance(step, dict)
            else step[0]
        )
        return Response(200, json.dumps({"choices": [{"message": message}]}).encode())


def submit(*decisions):
    return tool_call("submit", decisions=list(decisions))


def confirmed(identifier="C1", **kw):
    base = {
        "id": identifier, "status": "confirmed", "severity": "high", "title": "Crashes on an empty list",
        "problem": "len(items) is 0", "impact": "500 error", "reason": "read it", "path": PATH, "code": DIVISION,
    }  # fmt: skip
    return base | kw


def raw(reviewer, message, start=10, **kw):
    return RawFinding(
        reviewer=reviewer, path=PATH, start_line=start, end_line=start, message=message, **kw
    )


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.time.sleep", lambda s: None)


@pytest.fixture
def judge(repo, config, pr):
    def run(raws, *script):
        lane = FakeLane(*script)
        adjudicator = Adjudicator(repo, config, lane, pr)
        findings, record = adjudicator.run(to_candidates(raws, repo))
        return {f.id: f for f in findings}, record, lane

    return run


ONE = [raw("Alpha", "Division by zero")]


def test_single_reviewer_finding_survives(judge):
    findings, record, _ = judge(ONE, submit(confirmed()))
    f = findings["C1"]
    assert (f.status, f.reviewers) == (Status.confirmed, ["Alpha"])
    assert (f.anchor.start_line, f.anchor.in_diff, f.anchor.code) == (10, True, DIVISION)
    assert (record.verified, record.error) == (True, "")


def test_unanimous_false_positive_is_rejected(judge):
    raws = [raw(r, "Division by zero") for r in ("Alpha", "Beta", "Gamma")]
    rejected = {"status": "rejected", "reason": "guarded by the caller"}
    findings, *_ = judge(raws, submit(*(rejected | {"id": i} for i in ("C1", "C2", "C3"))))
    assert [f.status for f in findings.values()] == [Status.rejected] * 3
    assert findings["C1"].problem == "Division by zero"  # what was claimed, for the review to show


def test_adjudicator_is_blind_to_attribution(judge):
    raws = [raw(r, "Division by zero") for r in ("Alpha", "Beta", "Gamma")]
    findings, *_, lane = judge(
        raws, submit(confirmed(), duplicate("C2", "C1"), duplicate("C3", "C1"))
    )
    assert findings["C1"].reviewers == ["Alpha", "Beta", "Gamma"]
    sent = json.dumps(lane.payloads)
    assert not any(name in sent for name in ("Alpha", "Beta", "Gamma", "lab/alpha"))


def test_repeated_claims_are_not_votes(judge):
    *_, lane = judge(ONE, submit(confirmed()))
    rules = lane.payloads[0]["messages"][0]["content"]
    assert "only one to notice a defect does not make it less real" in rules
    assert "claimed more than once, does not make it true" in rules


def test_severity_must_be_stated(judge):
    vague = {k: v for k, v in confirmed().items() if k != "severity"}
    script = (submit(vague), submit(confirmed()))
    findings, *_, lane = judge([raw("Alpha", "Division by zero")], *script)
    assert "severity is required" in json.dumps(lane.payloads[1])
    assert findings["C1"].severity is Severity.high


def test_invented_quote_is_challenged_then_downgraded(judge):
    bad = submit(confirmed(code="    return items / 0  # not in the file"))
    findings, _, lane = judge(ONE, bad, bad, bad)
    assert findings["C1"].status is Status.needs_human
    assert findings["C1"].reason.startswith("Downgraded by Wisdom")
    assert "not found" in lane.payloads[1]["messages"][-1]["content"]


def test_correction_is_accepted(judge):
    findings, *_ = judge(ONE, submit(confirmed(code="nope nope")), submit(confirmed()))
    assert findings["C1"].status is Status.confirmed


def test_unchanged_code_needs_a_link_to_the_change(judge):
    old = confirmed(path="shop/cart.py", code='    return discount(price, float(form["percent"]))')
    findings, *_ = judge(ONE, submit(old), submit(old), submit(old))
    assert findings["C1"].status is Status.needs_human

    linked = old | {"change_path": PATH, "change_code": "    if percent < 0 or percent > 100:"}
    findings, *_ = judge(ONE, submit(linked))
    assert findings["C1"].status is Status.confirmed
    assert findings["C1"].anchor.path == "shop/cart.py"
    assert findings["C1"].anchor.in_diff is False


def test_duplicates_credit_every_reviewer(judge):
    raws = [raw("Alpha", "Division by zero"), raw("Beta", "Blows up without any products")]
    dup = {"id": "C2", "status": "duplicate", "duplicate_of": "C1", "reason": "same"}
    findings, *_ = judge(raws, submit(confirmed(), dup))
    assert findings["C1"].reviewers == ["Alpha", "Beta"]
    assert findings["C2"].duplicate_of == "C1"


def test_circular_duplicates_are_not_lost(judge):
    raws = [raw("Alpha", "Division by zero"), raw("Beta", "Blows up without any products")]
    loop = submit(
        {"id": "C1", "status": "duplicate", "duplicate_of": "C2", "reason": "x"},
        {"id": "C2", "status": "duplicate", "duplicate_of": "C1", "reason": "x"},
    )
    findings, record, *_ = judge(raws, loop, loop, loop)
    assert {f.status for f in findings.values()} == {Status.unverified}
    assert findings["C1"].problem == "Division by zero"  # what the reviewer said
    assert findings["C2"].problem == "Blows up without any products"
    assert record.verified is False


def test_forgotten_candidate_is_unverified_not_dropped(judge):
    raws = [raw("Alpha", "Division by zero"), raw("Beta", "Blows up without any products")]
    partial = submit(confirmed())
    findings, record, *_ = judge(raws, partial, partial, partial)
    assert findings["C2"].status is Status.unverified
    assert record.verified is False


def test_a_finding_about_a_line_that_is_not_there_never_reaches_the_adjudicator(judge):
    raws = [
        raw("Alpha", "Imaginary problem", start=500),
        raw("Beta", "Division by zero"),
    ]
    findings, record, lane = judge(raws, submit(confirmed("C1")))
    assert {i: f.status for i, f in findings.items()} == {
        "C1": Status.confirmed,
        "C2": Status.rejected,
    }
    assert findings["C2"].reason.startswith("Rejected by Wisdom")
    assert "Imaginary" not in json.dumps(lane.payloads)
    assert record.verified


def test_a_badly_quoted_finding_still_reaches_the_adjudicator(judge):
    findings, *_ = judge([raw("Alpha", "By zero", existing_code="nope()")], submit(confirmed()))
    assert findings["C1"].status is Status.confirmed


def test_the_adjudicator_only_judges_what_was_reported(judge):
    findings, record, lane = judge([])
    assert (findings, record.verified, record.error) == ({}, True, "")
    assert lane.payloads == []  # nothing to check costs nothing


def test_outage_leaves_candidates_unverified(judge):
    down = Response(503, b"{}")
    findings, record, *_ = judge(ONE, down)
    assert findings["C1"].status is Status.unverified
    assert not record.verified
    assert "503" in record.error


def test_a_reply_that_breaks_the_parser_loses_no_finding(judge):
    findings, record, *_ = judge(ONE, [{"content": None, "tool_calls": ["not a call"]}])
    assert findings["C1"].status is Status.unverified
    assert (record.verified, record.error) == (False, "internal error: AttributeError")


def test_budget_exhaustion_keeps_earlier_decisions(judge, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.BATCH_SIZE", 1)
    raws = [raw("Alpha", "one", 9), raw("Beta", "two", 10)]
    findings, record, _ = judge(raws, submit(confirmed()), Response(402, b"{}"))
    assert [f.status for f in findings.values()] == [Status.confirmed, Status.unverified]
    assert not record.verified
    assert "spending limit" in record.error


def test_transient_failures_are_retried(repo, config, pr, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.REQUEST_RETRIES", 2)
    lane = FakeLane(
        Response(429, b"", "1"),
        Response(200, b'{"error": {}}'),
        submit(confirmed()),
    )
    _, record = Adjudicator(repo, config, lane, pr).run(to_candidates(ONE, repo))
    assert not record.error


def test_time_is_checked_between_the_tools_of_one_answer(repo, config, pr, monkeypatch):
    many = [{"content": None, "tool_calls": [tool_call("list_files")] * 3}]
    lane = FakeLane(many)
    adjudicator = Adjudicator(repo, config, lane, pr)
    used = []

    def slow(*_):
        used.append(1)
        adjudicator.session.deadline = 0
        return ""

    monkeypatch.setattr(adjudicator.session, "_dispatch", slow)
    _, record = adjudicator.run(to_candidates(ONE, repo))
    assert (len(used), record.error) == (1, "adjudication timed out")


def test_tools_read_the_head_commit(judge):
    calls = [
        tool_call("read_file", path=PATH, start_line=9, end_line=10),
        tool_call("read_file", path=PATH, ref="base"),
        tool_call("search", pattern="discount("),
        tool_call("read_diff", path=PATH),
        tool_call("list_files"),
        tool_call("read_file", path="../../etc/passwd"),
        tool_call("run_shell", command="id"),
        tool_call("search"),
    ]
    *_, lane = judge(ONE, *calls, submit(confirmed()))
    outputs = [m["content"] for m in lane.payloads[8]["messages"] if m["role"] == "tool"]
    assert "10:     return total(items)" in outputs[0]
    assert "average" not in outputs[1]
    assert "shop/cart.py:5:" in outputs[2]
    assert "-    if percent < 0" in outputs[3]
    assert "shop/cart.py" in outputs[4]
    assert all(o.startswith("Error") for o in outputs[5:])


def told(lane, call=1):
    """What Wisdom answered the adjudicator before its given call."""
    return lane.payloads[call]["messages"][-1]["content"]


@pytest.mark.parametrize(
    ("change", "complaint"),
    [
        ({"status": "unverified"}, "status must be confirmed, needs_human, rejected or duplicate"),
        ({"reason": " "}, "give the reason"),
        ({"title": ""}, "title and problem are required"),
        ({"problem": ""}, "title and problem are required"),
        ({"impact": ""}, "impact is required"),
        ({"status": "duplicate", "duplicate_of": "C1"}, "duplicate_of must name another listed id"),
        ({"status": "duplicate", "duplicate_of": "C9"}, "duplicate_of must name another listed id"),
        ({"path": "shop/cart.py"}, "`code` was not found in `path` at head"),
        ({"code": "def total(items):"}, "`code` is not changed by this pull request"),
    ],
)
def test_an_unusable_decision_is_sent_back_with_the_reason(judge, change, complaint):
    script = (submit(confirmed(**change)), submit(confirmed()))
    findings, record, lane = judge(ONE, *script)
    assert f"C1: {complaint}" in told(lane)
    assert findings["C1"].status is Status.confirmed
    assert record.verified


@pytest.mark.parametrize(
    "change", [{"status": "unverified"}, {"title": ""}, {"impact": ""}, {"severity": None}]
)
def test_a_decision_that_stays_unusable_is_not_published_as_confirmed(judge, change):
    bad = submit(confirmed(**change))
    findings, record, *_ = judge(ONE, bad, bad, bad)
    assert findings["C1"].status is Status.unverified
    assert findings["C1"].problem == "Division by zero"
    assert not record.verified


def test_naming_unrelated_changed_code_does_not_confirm_old_code(judge):
    blamed = submit(
        confirmed(code="def total(items):", change_path=PATH, change_code="never written")
    )
    findings, *_ = judge(ONE, blamed, blamed, blamed)
    assert findings["C1"].status is Status.needs_human


def test_a_question_for_people_needs_no_link_to_the_change(judge):
    question = confirmed(status="needs_human", code="def total(items):", impact="")
    findings, *_ = judge(ONE, submit(question))
    assert (findings["C1"].status, findings["C1"].reason) == (Status.needs_human, "read it")


def test_a_malformed_submission_is_sent_back_with_the_reason(judge):
    malformed = tool_call("submit", decisions=[{"id": "C1"}])
    findings, *_, lane = judge(ONE, malformed, submit(confirmed()))
    assert told(lane).startswith("Invalid submission: decisions.0.status: Field required")
    assert findings["C1"].status is Status.confirmed


def test_a_finding_in_unchanged_code_comes_without_a_diff(judge):
    old = RawFinding(
        reviewer="Alpha",
        path="shop/cart.py",
        start_line=4,
        end_line=4,
        message="Crashes on bad input",
    )
    question = {
        "id": "C1",
        "status": "needs_human",
        "severity": "low",
        "title": "T",
        "problem": "P",
    }
    findings, _, lane = judge([old], *[submit(question | {"reason": "unsure"})] * 3)
    assert (
        "(none; the candidates concern unchanged files)"
        in lane.payloads[0]["messages"][1]["content"]
    )
    assert findings["C1"].status is Status.needs_human


def test_a_diff_too_large_for_the_prompt_is_named_instead(judge, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.DIFF_CHARS", 120)
    *_, lane = judge(ONE, submit(confirmed()))
    for payload in lane.payloads:
        prompt = payload["messages"][1]["content"]
        assert f"=== {PATH} [modified]\n(too large to include; use read_diff" in prompt
        assert "+def average" not in prompt


def test_the_diff_limit_counts_all_the_files_together(repo, config, pr, monkeypatch):
    adjudicator = Adjudicator(repo, config, FakeLane(), pr)
    first, second, third = (repo.files[path] for path in list(repo.files)[:3])
    paths = [f.path for f in (first, second, third)]
    size = sum(len(f.text) for f in (first, second, third))
    monkeypatch.setattr("wisdom.adjudicate.DIFF_CHARS", size)
    assert adjudicator._diff(paths) == "\n\n".join(f.text for f in (first, second, third))
    monkeypatch.setattr("wisdom.adjudicate.DIFF_CHARS", size - 1)
    shown = adjudicator._diff(paths)
    assert shown.startswith(f"{first.text}\n\n{second.text}\n\n{third.header}\n(too large")
    assert third.text not in shown


@pytest.mark.parametrize("included", [True, False])
def test_the_adjudicator_sees_the_description_only_if_allowed(repo, config, pr, included):
    review = config.review.model_copy(update={"include_pr_description": included})
    config = config.model_copy(update={"review": review})
    pr = pr.model_copy(update={"body": "Only for people"})
    lane = FakeLane(submit(confirmed()))
    Adjudicator(repo, config, lane, pr).run(to_candidates(ONE, repo))
    assert ("Only for people" in json.dumps(lane.payloads)) is included


def test_the_adjudicator_sees_the_code_a_reviewer_suggested(judge):
    raws = [raw("Alpha", "Division by zero", suggestion="    return 0")]
    *_, lane = judge(raws, submit(confirmed()))
    assert "suggested code:\n    return 0" in lane.payloads[0]["messages"][1]["content"]


def test_what_is_published_comes_from_the_decision_and_the_source(judge):
    full = confirmed(fix=" guard it ", replacement="    return 0", code=DIVISION.strip())
    findings, *_ = judge(ONE, submit(full))
    f = findings["C1"]
    assert (f.title, f.problem, f.impact) == (
        "Crashes on an empty list",
        "len(items) is 0",
        "500 error",
    )
    assert (f.fix, f.replacement, f.path) == ("guard it", "    return 0", PATH)
    assert f.fingerprint == fingerprint(PATH, DIVISION)
    assert f.duplicate_of is None


def test_a_replacement_is_offered_only_for_whole_lines(judge):
    part = confirmed(code="total(items) / len", replacement="0")
    findings, *_ = judge(ONE, submit(part))
    assert findings["C1"].status is Status.confirmed
    assert findings["C1"].replacement is None


def test_a_repeated_quote_is_anchored_where_the_reviewer_pointed(tmp_path, config, pr):
    git(tmp_path, "init", "-q", "-b", "main")
    base = commit(tmp_path, {PATH: "start = 1\n"})
    block = "def f(x):\n    return x.value\n\n"
    head = commit(tmp_path, {PATH: "start = 1\n" + block * 3})
    repo = Repo(tmp_path, base, head)
    decision = confirmed(code="    return x.value", replacement="    return 0")
    lane = FakeLane(submit(decision))
    candidates = to_candidates([raw("Alpha", "x may be None", start=6)], repo)
    [f], *_ = Adjudicator(repo, config, lane, pr).run(candidates)
    assert f.anchor
    assert (f.anchor.start_line, f.replacement) == (6, "    return 0")


THREE = [raw("Alpha", "one", 9), raw("Beta", "two", 9), raw("Gamma", "three", 10)]


def duplicate(identifier, of):
    return {"id": identifier, "status": "duplicate", "duplicate_of": of, "reason": "same"}


def test_a_chain_of_duplicates_credits_the_original(judge):
    chain = submit(duplicate("C1", "C2"), duplicate("C2", "C3"), confirmed("C3"))
    findings, record, lane = judge(THREE, chain, chain, chain)
    assert "C1: duplicate_of must point at the original" in told(lane)
    assert findings["C3"].reviewers == ["Alpha", "Beta", "Gamma"]
    assert [findings[i].duplicate_of for i in ("C1", "C2", "C3")] == ["C3", "C3", None]
    assert record.verified


def test_a_dangling_duplicate_is_not_lost(judge):
    lost = submit(duplicate("C1", "C9"))
    findings, record, *_ = judge(ONE, lost, lost, lost)
    assert (findings["C1"].status, findings["C1"].duplicate_of) == (Status.unverified, None)
    assert not record.verified


def rejected(identifier="C1", **kw):
    return {"id": identifier, "status": "rejected", "reason": "the caller guards it"} | kw


@pytest.mark.parametrize(
    ("claimed", "status"),
    [
        ("critical", Status.needs_human),
        ("high", Status.needs_human),
        ("medium", Status.rejected),
        ("low", Status.rejected),
    ],
)
def test_a_serious_claim_is_left_for_a_person_when_rejected(judge, claimed, status):
    answer = rejected(severity="low", title="No bug", problem="It is guarded")
    findings, record, _ = judge([raw("Alpha", "Can crash", severity=claimed)], submit(answer))
    f = findings["C1"]
    disputed = status is Status.needs_human
    assert (f.status, f.disputed, f.reason) == (status, disputed, "the caller guards it")
    if disputed:  # in the reviewer's words and with its severity, not the adjudicator's
        assert (f.severity, f.title, f.problem) == (claimed, "Can crash", "Can crash")
        assert (f.path, f.line) == (PATH, 10)
    assert record.verified


def test_the_most_serious_claim_among_duplicates_counts(judge):
    raws = [
        raw("Alpha", "minor", 9),
        raw("Beta", "serious", 10, severity="high"),
        raw("Gamma", "worst", 10, severity="critical"),
    ]
    answer = submit(rejected("C1"), duplicate("C2", "C1"), duplicate("C3", "C1"))
    findings, *_ = judge(raws, answer)
    f = findings["C1"]
    assert (f.id, f.status, f.severity, f.title) == ("C1", Status.needs_human, "critical", "worst")
    # The adjudicator may have merged different bugs, so nobody's words are lost.
    also = [f"Also raised in `{PATH}:{n}`: {text}" for n, text in ((10, "serious"), (9, "minor"))]
    assert f.problem.split("\n\n") == ["worst", *also]
    assert f.reviewers == ["Alpha", "Beta", "Gamma"]
    assert [findings[i].status for i in ("C2", "C3")] == [Status.duplicate] * 2


def test_a_claim_can_repeat_one_rejected_in_an_earlier_batch(judge, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.BATCH_SIZE", 1)
    raws = [
        raw("Alpha", "First", 9, severity="high"),
        raw("Beta", "Again", 10, severity="high"),
        raw("Gamma", "Ghost", 999),
    ]
    findings, record, lane = judge(raws, submit(rejected("C1")), submit(duplicate("C2", "C1")))
    second = lane.payloads[1]["messages"][1]["content"]
    assert f"C1: {PATH}: First (rejected)" in second
    assert "Ghost" not in second  # plain code rejected it, so nothing can be the same bug
    assert (findings["C1"].disputed, findings["C1"].reviewers) == (True, ["Alpha", "Beta"])
    assert findings["C2"].status is Status.duplicate
    assert record.verified


def test_an_earlier_rejection_cannot_be_changed_by_a_duplicate(judge, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.BATCH_SIZE", 1)
    raws = [raw("Alpha", "First", 9), raw("Beta", "Again", 10)]
    changed_mind = submit(confirmed("C1"), duplicate("C2", "C1"))
    findings, _, lane = judge(raws, submit(rejected("C1")), changed_mind, submit(confirmed("C2")))
    assert "C2: C1 is already decided" in told(lane, 2)
    assert [findings[i].status for i in ("C1", "C2")] == [Status.rejected, Status.confirmed]


@pytest.mark.parametrize(
    ("message", "title"),
    [
        ("Short\nmore", "Short"),
        ("x" * 100, "x" * 100),
        ("word " * 30, "word " * 19 + "word…"),
        ("y" * 150, "y" * 100 + "…"),
    ],
)
def test_a_long_claim_is_cut_between_words_for_its_title(judge, message, title):
    findings, *_ = judge([raw("Alpha", message, severity="high")], submit(rejected()))
    assert findings["C1"].title == title


def test_a_serious_claim_about_a_line_that_is_not_there_stays_rejected(judge):
    findings, *_ = judge([raw("Alpha", "Ghost", 999, severity="critical")])
    assert (findings["C1"].status, findings["C1"].disputed) == (Status.rejected, False)


def test_a_duplicate_of_a_line_that_is_not_there_is_not_lost(judge):
    raws = [raw("Alpha", "Real", severity="high"), raw("Beta", "Ghost", 999)]
    findings, record, _ = judge(raws, submit(duplicate("C1", "C2")))
    assert [findings[i].status for i in ("C1", "C2")] == [Status.unverified, Status.rejected]
    assert findings["C1"].duplicate_of is None
    assert not record.verified


def test_a_serious_claim_that_was_confirmed_keeps_the_adjudicators_severity(judge):
    findings, *_ = judge(
        [raw("Alpha", "x", severity="critical")], submit(confirmed(severity="low"))
    )
    f = findings["C1"]
    assert (f.status, f.severity, f.disputed) == (Status.confirmed, "low", False)


def comment(identifier=1, **kw):
    base = {"id": identifier, "url": "u", "path": PATH, "severity": "high", "claim": "Old claim"}
    return EarlierComment.model_validate(base | {"commit": "", "fingerprint": ""} | kw)


@pytest.fixture
def again(repo, config, pr):
    """Judge one new finding, then these earlier comments."""

    def run(comments, *script):
        lane = FakeLane(submit(confirmed()), *script)
        pull = pr.model_copy(update={"earlier": comments})
        adjudicator = Adjudicator(repo, config, lane, pull)
        findings, record = adjudicator.run(to_candidates(ONE, repo))
        assert [f.status for f in findings] == [Status.confirmed]
        return adjudicator.earlier, record, lane

    return run


def verdict(status, identifier="E1", **kw):
    return {"id": identifier, "status": status, "reason": "read it"} | kw


@pytest.mark.parametrize(
    ("path", "status"), [(PATH, Status.fixed), ("shop/cart.py", Status.needs_human)]
)
def test_fixed_needs_the_file_to_have_changed(again, repo, path, status):
    [earlier], record, lane = again(
        [comment(commit=repo.base, path=path)], submit(verdict("fixed"))
    )
    assert (earlier.status, earlier.reason) == (status, "read it")
    assert (record.verified, record.error) == (True, "")
    asked = lane.payloads[1]["messages"][1]["content"]
    assert "Old claim" in asked
    assert f"C1: {PATH}: Crashes on an empty list" in asked


@pytest.mark.parametrize(
    ("severity", "status"),
    [
        ("critical", Status.needs_human),
        ("high", Status.needs_human),
        ("medium", Status.rejected),
    ],
)
def test_a_serious_earlier_comment_is_not_closed_as_wrong(again, severity, status):
    [earlier], *_ = again([comment(severity=severity)], submit(verdict("rejected")))
    assert (earlier.status, earlier.reason) == (status, "read it")
    assert earlier.disputed is (status is Status.needs_human)


@pytest.mark.parametrize(
    ("severity", "second", "status"),
    [
        ("high", "fixed", Status.fixed),
        ("medium", "fixed", Status.fixed),
        ("high", "rejected", Status.needs_human),
        ("medium", "rejected", Status.rejected),
        ("medium", "confirmed", Status.confirmed),
    ],
)
def test_calling_a_comment_wrong_is_questioned_once(again, repo, severity, second, status):
    old = comment(severity=severity, commit=repo.base)
    [earlier], _, lane = again([old], submit(verdict("rejected")), submit(verdict(second)))
    assert earlier.status is status
    # Neutral, because calling the answer unaccepted would push the judge to change it.
    question = f"One more check first:\n- E1: {DOUBT}\nThen submit everything again."
    assert lane.payloads[2]["messages"][-1]["content"] == question
    assert not lane.script


def test_each_comment_called_wrong_is_questioned(again, repo):
    comments = [
        comment(1, severity="low", commit=repo.base),
        comment(2, severity="low", commit=repo.base, path="shop/cart.py"),  # hasn't changed
        comment(3, severity="low", commit="d" * 40),  # lost in a force push
        comment(4, severity="low", commit=repo.base),
    ]
    first = submit(*[verdict("rejected", f"E{i}") for i in (1, 2, 3)], verdict("fixed", "E4"))
    second = submit(
        verdict("fixed"), *[verdict("rejected", f"E{i}") for i in (2, 3, 4)]
    )  # E4 is only called wrong now
    third = submit(verdict("fixed"), *[verdict("rejected", f"E{i}") for i in (2, 3, 4)])
    earlier, _, lane = again(comments, first, second, third)
    asked = [lane.payloads[i]["messages"][-1]["content"] for i in (2, 3)]
    assert [[f"E{i}: {DOUBT}" in text for i in (1, 2, 3, 4)] for text in asked] == [
        [True, False, False, False],
        [False, False, False, True],
    ]
    assert [e.status for e in earlier] == [Status.fixed, *[Status.rejected] * 3]


def test_an_earlier_comment_can_match_a_new_finding(again):
    script = submit(verdict("duplicate", duplicate_of="C1"))
    [earlier], *_ = again([comment()], script)
    assert (earlier.status, earlier.duplicate_of) == (Status.duplicate, "C1")


@pytest.mark.parametrize(
    "bad",
    [
        verdict("unverified"),
        verdict("fixed", reason=" "),
        verdict("duplicate", duplicate_of="E2"),
        verdict("fixed", identifier="E9"),
    ],
)
def test_an_unusable_answer_leaves_an_earlier_comment_open(again, repo, bad):
    earlier, record, _ = again([comment(commit=repo.base)], *[submit(bad)] * 3)
    assert [e.status for e in earlier] == [Status.unverified]
    assert record.verified


def test_the_judge_sees_what_was_fixed_since_a_comment(tmp_path, config, pr, monkeypatch):
    git(tmp_path, "init", "-q")
    base = commit(tmp_path, {"a.py": "x = 1\n"})
    buggy = commit(tmp_path, {"run.py": "process.wait(timeout=30)\n", "b.py": "y = 1\n"})
    head = commit(tmp_path, {"run.py": "process.kill()\n", "a.py": "x = 2\n"})
    git(tmp_path, "checkout", "-q", base)  # as in a real review: run.py and b.py aren't on disk
    comments = [
        comment(1, commit=buggy, path="run.py"),
        comment(2, commit=buggy, path="run.py"),
        comment(3, commit=buggy, path="b.py"),
        comment(4, commit="d" * 40, path="b.py"),  # lost in a force push
        comment(5, commit=buggy, path="a.py"),
    ]
    pull = pr.model_copy(update={"earlier": comments})

    def asked():
        lane = FakeLane(submit(*[verdict("needs_human", f"E{i}") for i in range(1, 6)]))
        Adjudicator(Repo(tmp_path, base, head), config, lane, pull).run([])
        system, user = lane.payloads[0]["messages"]
        assert system["content"] == RECHECK
        return user["content"]

    prompt = asked()
    # The bug is neither at base nor at head, so nothing else can show it to the judge.
    assert prompt.count("-process.wait(timeout=30)") == 1
    assert "Changes to run.py since E1, E2:\ndiff --git" in prompt
    assert "Changes to b.py since E3:\n(none)" in prompt
    assert "Changes to b.py since E4:\n(unknown" in prompt
    monkeypatch.setattr("wisdom.adjudicate.DIFF_CHARS", 20)
    prompt = asked()  # the comments share the limit
    assert "Changes to run.py since E1, E2:\ndiff --git a/run.py \n[truncated]" in prompt
    assert "Changes to a.py since E5:\n\n[truncated]" in prompt


def test_a_comment_is_still_judged_when_its_changes_cannot_be_read(again, repo, monkeypatch):
    def slow(*_):
        raise RepoError("git diff timed out")

    monkeypatch.setattr(repo, "changes_since", slow)
    [earlier], record, lane = again([comment(commit=repo.base)], submit(verdict("fixed")))
    assert (earlier.status, record.error) == (Status.fixed, "")
    assert "since E1:\n(unknown" in lane.payloads[1]["messages"][1]["content"]


def test_failing_to_recheck_does_not_spoil_the_review(again):
    earlier, record, _ = again([comment(), comment(2)], Response(402, b"{}"))
    assert [e.status for e in earlier] == [Status.unverified] * 2
    assert (record.verified, record.error) == (True, "")


def test_an_answer_about_a_comment_that_was_not_asked_about_is_ignored(again, repo, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.BATCH_SIZE", 1)
    comments = [comment(i, commit=repo.base) for i in (1, 2, 3)]
    early = submit(verdict("fixed"), verdict("fixed", "E3"))
    earlier, *_ = again(comments, early, submit(verdict("fixed", "E2")), Response(402, b"{}"))
    assert [e.status for e in earlier] == [Status.fixed, Status.fixed, Status.unverified]


def test_one_stuck_recheck_does_not_stop_the_others(again, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.BATCH_SIZE", 1)
    monkeypatch.setattr("wisdom.adjudicate.MAX_STEPS", 3)
    silent = [{"role": "assistant", "content": "hm"}]
    answers = [*[silent] * 6, submit(verdict("rejected", "E2"))]
    earlier, record, _ = again([comment(), comment(2, severity="medium")], *answers)
    assert [e.status for e in earlier] == [Status.unverified, Status.rejected]
    assert record.verified


@pytest.fixture
def answer_to(repo, config, pr):
    """Judge one new finding of this severity, then an earlier comment that the owner replied to."""

    def run(earlier, *script, severity="medium", threshold="high"):
        policy = config.publish.model_copy(update={"request_changes_at": Severity(threshold)})
        lane = FakeLane(submit(confirmed(severity=severity)), *script)
        adjudicator = Adjudicator(
            repo, config.model_copy(update={"publish": policy}), lane,
            pr.model_copy(update={"earlier": [earlier]}),
        )  # fmt: skip
        [found], _ = adjudicator.run(to_candidates(ONE, repo))
        return found, adjudicator.earlier[0], lane

    return run


def test_an_answered_comment_takes_the_same_new_finding_with_it(answer_to):
    old = comment(severity="low", reply="Left as it is, the list is never empty")
    found, earlier, lane = answer_to(old, submit(verdict("answered", duplicate_of="C1")))
    assert (found.status, earlier.status) == (Status.answered, Status.answered)
    asked = lane.payloads[1]["messages"][1]["content"]
    assert "the owner's reply:\nLeft as it is, the list is never empty" in asked


def test_an_answered_comment_leaves_other_findings_alone(answer_to):
    old = comment(severity="low", reply="On purpose")
    found, earlier, _ = answer_to(old, submit(verdict("answered")))
    assert (found.status, earlier.status) == (Status.confirmed, Status.answered)
    assert earlier.duplicate_of is None


def test_a_comment_that_is_still_there_stands_for_no_finding(answer_to):
    _, earlier, _ = answer_to(comment(), submit(verdict("confirmed", duplicate_of="C1")))
    assert (earlier.status, earlier.duplicate_of) == (Status.confirmed, None)


@pytest.mark.parametrize(
    ("old", "new", "threshold"),
    [
        ("high", "medium", "high"),
        ("low", "high", "high"),
        ("low", "medium", "medium"),
        ("high", "low", "critical"),
    ],
)
@pytest.mark.parametrize("same", ["C1", None])
def test_a_reply_cannot_settle_anything_serious(answer_to, old, new, threshold, same):
    found, earlier, _ = answer_to(
        comment(severity=old, reply="On purpose"),
        submit(verdict("answered", duplicate_of=same)), severity=new, threshold=threshold,
    )  # fmt: skip
    assert found.status is Status.confirmed
    if same:
        assert (earlier.status, earlier.duplicate_of) == (Status.duplicate, "C1")
    else:
        assert earlier.status is (Status.needs_human if old == "high" else Status.answered)


@pytest.mark.parametrize(
    ("reply", "status"), [("You're wrong", Status.needs_human), ("", Status.rejected)]
)
def test_a_reply_cannot_talk_the_adjudicator_out_of_a_block(answer_to, reply, status):
    old = comment(severity="medium", reply=reply)
    _, earlier, _ = answer_to(old, submit(verdict("rejected")), threshold="medium")
    assert (earlier.status, earlier.disputed) == (status, bool(reply))


NO_REPLY = "only a comment shown with the owner's reply can be answered"
NOT_LISTED = "duplicate_of must name an id listed as already decided"


@pytest.mark.parametrize(
    ("reply", "same", "why"),
    [
        ("", None, NO_REPLY),
        ("", "C1", NO_REPLY),
        ("On purpose", "E2", NOT_LISTED),
        ("On purpose", "C9", NOT_LISTED),
    ],
)
def test_answered_needs_a_reply_and_a_known_finding(answer_to, reply, same, why):
    bad = submit(verdict("answered", duplicate_of=same))
    found, earlier, lane = answer_to(comment(severity="low", reply=reply), bad, bad, bad)
    refusal = f"Not accepted yet:\n- E1: {why}\nFix and submit everything again."
    assert lane.payloads[2]["messages"][-1]["content"] == refusal
    assert (found.status, earlier.status) == (Status.confirmed, Status.unverified)


@pytest.mark.parametrize("status", ["fixed", "answered"])
def test_only_an_earlier_comment_can_be_fixed_or_answered(judge, status):
    answer = submit(verdict(status, "C1"))
    findings, record, _ = judge(ONE, answer, answer, answer)
    assert findings["C1"].status is Status.unverified
    assert not record.verified


def test_later_batches_can_point_at_earlier_decisions(repo, config, pr, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.BATCH_SIZE", 1)
    raws = [raw("Alpha", "one", 9), raw("Beta", "two", 10)]
    lane = FakeLane(submit(confirmed()), submit(duplicate("C2", "C1")))
    findings, record = Adjudicator(repo, config, lane, pr).run(to_candidates(raws, repo))
    assert {f.id: f.reviewers for f in findings}["C1"] == ["Alpha", "Beta"]
    assert record.verified
    second = lane.payloads[1]["messages"][1]["content"]
    assert f"C1: {PATH}: Crashes on an empty list" in second
    assert "--- C2" in second
    assert "--- C1" not in second


def test_an_adjudicator_that_never_submits_is_stopped(repo, config, pr, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.BATCH_SIZE", 1)
    monkeypatch.setattr("wisdom.adjudicate.MAX_STEPS", 3)
    lane = FakeLane(*[tool_call("list_files")] * 50)
    findings, record = Adjudicator(repo, config, lane, pr).run(to_candidates(THREE, repo))
    assert len(lane.payloads) == 12  # one conversation may be bad luck, a second is not
    assert "Call submit now" in told(lane, 3)
    assert record.error == "the adjudicator did not submit a usable answer"
    assert {f.status for f in findings} == {Status.unverified}


def test_a_refusal_by_the_provider_is_not_retried(judge):
    _, record, lane = judge(ONE, Response(401, b"{}"))
    assert record.error == "the provider refused the request (HTTP 401)"
    assert len(lane.payloads) == 1


def test_running_out_of_time_stops_adjudication(repo, config, pr):
    late = config.adjudicator.model_copy(update={"timeout_minutes": 1e-9})
    config = config.model_copy(update={"adjudicator": late})
    lane = FakeLane()
    findings, record = Adjudicator(repo, config, lane, pr).run(to_candidates(ONE, repo))
    assert record.error == "adjudication timed out"
    assert findings[0].status is Status.unverified


def test_the_time_limit_is_in_minutes(repo, config, pr):
    limit = config.adjudicator.model_copy(update={"timeout_minutes": 7})
    config = config.model_copy(update={"adjudicator": limit})
    before = time.monotonic()
    deadline = Adjudicator(repo, config, FakeLane(), pr).session.deadline
    assert before + 7 * 60 <= deadline <= time.monotonic() + 7 * 60


def test_the_most_severe_findings_come_first(repo, config, pr):
    answers = submit(confirmed(severity="low"), confirmed("C2", severity="critical"))
    lane = FakeLane(answers)
    raws = [raw("Alpha", "one", 9), raw("Beta", "two", 10)]
    findings, *_ = Adjudicator(repo, config, lane, pr).run(to_candidates(raws, repo))
    assert [f.id for f in findings] == ["C2", "C1"]


def test_tool_output_is_bounded(judge, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.TOOL_CHARS", 40)
    *_, lane = judge(ONE, tool_call("read_file", path=PATH), submit(confirmed()))
    output = told(lane)
    assert output.endswith("[truncated: narrow the request]")
    assert len(output) == 40 + len("\n[truncated: narrow the request]")


@pytest.mark.parametrize(
    ("name", "arguments", "answer"),
    [
        ("read_file", {"path": "shop/cart.py", "start_line": 4, "end_line": 5},
         '[lines 4-5 of 6]\n4: def checkout(price, form):\n5:     return discount(price, float(form["percent"]))'),
        ("read_file", {"path": "shop/cart.py", "end_line": 1},
         "[lines 1-1 of 6]\n1: from shop.pricing import discount"),
        ("search", {"pattern": "average", "path_prefix": "/shop/"}, "shop/pricing.py:9:def average(items):"),
        ("search", {"pattern": "average", "path_prefix": "docs"}, "No matches"),
        ("search", {"pattern": "def a.*ge"}, "No matches"),
        ("search", {"pattern": "def a.*ge", "regex": True}, "shop/pricing.py:9:def average(items):"),
        ("list_files", {"path_prefix": "shop"}, "shop/cart.py\nshop/pricing.py"),
        ("list_files", {"path_prefix": "nowhere"}, "No files"),
        ("read_diff", {"path": "shop/cart.py"}, "Error: this pull request does not change that file"),
    ],
)  # fmt: skip
def test_the_adjudicator_sees_exactly_what_it_asked_for(judge, name, arguments, answer):
    call = tool_call(name, **arguments)
    *_, lane = judge(ONE, call, submit(confirmed()))
    assert told(lane) == answer


@pytest.mark.parametrize(
    ("limit", "call", "first"),
    [
        ("MAX_MATCHES", tool_call("search", pattern="return"), "shop/cart.py:5:"),
        ("MAX_FILES", tool_call("list_files"), ".github/wisdom.toml"),
    ],
)
def test_a_list_that_was_cut_short_says_so(judge, monkeypatch, limit, call, first):
    *_, lane = judge(ONE, call, submit(confirmed()))
    total = len(told(lane).splitlines())
    assert "only: narrow" not in told(lane)
    monkeypatch.setattr(f"wisdom.adjudicate.{limit}", 1)
    *_, lane = judge(ONE, call, submit(confirmed()))
    [shown, notice] = told(lane).splitlines()
    assert shown.startswith(first)
    assert notice == f"[first 1 of {total} only: narrow the request]"


def test_a_long_file_is_read_in_parts(judge, monkeypatch):
    monkeypatch.setattr(Repo, "read", lambda *_: "\n".join("x" * 900))
    call = tool_call("read_file", path=PATH, start_line=2, end_line=900)
    *_, lane = judge(ONE, call, submit(confirmed()))
    assert told(lane).startswith("[lines 2-401 of 900]\n2: x\n")
    assert told(lane).endswith("\n401: x")


def test_a_line_number_does_not_carry_over_to_another_file(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    filler = "".join(f"n{i} = {i}\n" for i in range(50))
    base = commit(tmp_path, {"b.py": filler + "return x.value\n"})
    head = commit(tmp_path, {"b.py": "return x.value\n" + filler + "return x.value\n"})
    decision = Decision.model_validate(
        confirmed(path="b.py", code="return x.value", severity="high")
    )
    [candidate] = to_candidates([raw("Alpha", "Null value", 50)], Repo(tmp_path, base, head))
    anchor, problem = verify_quote(Repo(tmp_path, base, head), decision, _near(decision, candidate))
    assert problem == ""
    assert anchor
    assert anchor.start_line == 1


STEP = {"source": "cart()", "target": "average()", "text": "no items"}


def test_steps_are_kept_for_the_diagram(judge):
    findings, *_, lane = judge(ONE, submit(confirmed(steps=[STEP, STEP])))
    assert [s.text for s in findings["C1"].steps] == ["no items", "no items"]
    assert "also give `steps`" in lane.payloads[0]["messages"][0]["content"]


@pytest.mark.parametrize(
    "steps",
    [None, "a -> b", [STEP], [STEP] * 9, [STEP, {"source": "x"}], [STEP, STEP | {"text": "x" * 101}]],
)  # fmt: skip
def test_unusable_steps_cost_neither_the_finding_nor_a_retry(judge, steps):
    findings, record, lane = judge(ONE, submit(confirmed(steps=steps)))
    assert (findings["C1"].status, findings["C1"].steps) == (Status.confirmed, [])
    assert record.verified
    assert len(lane.payloads) == 1
    # The publish job validates again, because the artifact may have been edited.
    edited = findings["C1"].model_dump() | {"steps": steps}
    assert Finding.model_validate(edited) == findings["C1"]


def test_steps_are_not_asked_for_when_diagrams_are_off(repo, config, pr):
    config = config.model_copy(update={"publish": Publish(diagrams=False)})
    lane = FakeLane(submit(confirmed()))
    Adjudicator(repo, config, lane, pr).run(to_candidates(ONE, repo))
    assert "`steps`" not in lane.payloads[0]["messages"][0]["content"]


def test_one_stuck_batch_does_not_stop_the_others(repo, config, pr, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.BATCH_SIZE", 1)
    monkeypatch.setattr("wisdom.adjudicate.MAX_STEPS", 3)
    raws = [raw("Alpha", "Division by zero"), raw("Beta", "Blows up without any products")]
    silent = [{"role": "assistant", "content": "hm"}]
    lane = FakeLane(*[silent] * 6, submit(confirmed("C2")))
    findings, record = Adjudicator(repo, config, lane, pr).run(to_candidates(raws, repo))
    assert {f.id: f.status for f in findings} == {
        "C1": Status.unverified,
        "C2": Status.confirmed,
    }
    assert not record.verified
    assert record.error == "the adjudicator did not submit a usable answer"


@pytest.mark.parametrize(
    ("ref", "cached"),
    [
        ({"provider": "openrouter", "model": "anthropic/claude-opus-5.6"}, True),
        ({"provider": "openrouter", "model": "openai/gpt-6.2-sol"}, False),
        ({"provider": "fake", "model": "anthropic/claude-opus-5.6"}, False),
    ],
)
def test_caching_is_requested_where_it_is_opt_in(repo, config, pr, ref, cached):
    chosen = config.adjudicator.model_copy(update=ref)
    config = config.model_copy(update={"adjudicator": chosen})
    lane = FakeLane(submit(confirmed()))
    Adjudicator(repo, config, lane, pr).run(to_candidates(ONE, repo))
    assert all(("cache_control" in payload) is cached for payload in lane.payloads)


def test_an_empty_answer_is_sent_back_in_a_valid_form(judge):
    *_, lane = judge(ONE, [{"content": None}], submit(confirmed()))
    assert lane.payloads[1]["messages"][-2] == {"role": "assistant", "content": "(no answer)"}


def test_cut_off_arguments_are_sent_back_as_valid_json(judge):
    cut = {"id": "t", "type": "function", "function": {"name": "submit", "arguments": '{"deci'}}
    findings, *_, lane = judge(ONE, cut, submit(confirmed()))
    [*_, echoed, answer] = lane.payloads[1]["messages"]
    assert echoed["tool_calls"][0]["function"]["arguments"] == "{}"
    assert "cut off" in answer["content"]
    assert findings["C1"].status is Status.confirmed


def test_a_retry_never_sleeps_past_the_deadline(repo, config, pr, monkeypatch):
    now, sleeps = [0.0], []

    class Clock:
        monotonic = staticmethod(lambda: now[0])

        @staticmethod
        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

    def slow(_payload, deadline):
        now[0] = deadline - 0.5
        return Response(429, b"", "30")

    lane = FakeLane()
    monkeypatch.setattr(lane, "call", slow)
    monkeypatch.setattr("wisdom.adjudicate.time", Clock)
    monkeypatch.setattr("wisdom.adjudicate.REQUEST_RETRIES", 2)
    adjudicator = Adjudicator(repo, config, lane, pr)
    _, record = adjudicator.run(to_candidates(ONE, repo))
    assert record.error == "adjudication timed out"
    assert sleeps == [0.5]
