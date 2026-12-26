import json

import pytest

from wisdom.adjudicate import Adjudicator, Decision, _near, verify_quote
from wisdom.config import Publish
from wisdom.findings import cluster, fingerprint
from wisdom.gateway import Response
from wisdom.models import Finding, RawFinding, Severity, Status, Usage
from wisdom.repo import Repo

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


EMPTY_SWEEP = tool_call("submit", findings=[])
SUMMARY = tool_call("submit", summary="Adds average.")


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
        adjudicator = Adjudicator(repo, config, lane, pr, [PATH])
        findings, record, summary = adjudicator.run(cluster(raws, repo))
        return {f.id: f for f in findings}, record, summary, lane

    return run


ONE = [raw("Alpha", "Division by zero")]


def test_single_reviewer_finding_survives(judge):
    findings, record, summary, _ = judge(ONE, submit(confirmed()), EMPTY_SWEEP, SUMMARY)
    f = findings["C1"]
    assert (f.status, f.reviewers) == (Status.confirmed, ["Alpha"])
    assert (f.anchor.start_line, f.anchor.in_diff, f.anchor.code) == (10, True, DIVISION)
    assert (record.verified, record.swept, record.error) == (True, True, "")
    assert summary == "Adds average."


def test_unanimous_false_positive_is_rejected(judge):
    raws = [raw(r, "Division by zero") for r in ("Alpha", "Beta", "Gamma")]
    rejected = {"id": "C1", "status": "rejected", "reason": "guarded by the caller"}
    findings, *_ = judge(raws, submit(rejected), EMPTY_SWEEP, SUMMARY)
    assert findings["C1"].status is Status.rejected
    assert findings["C1"].reviewers == ["Alpha", "Beta", "Gamma"]


def test_adjudicator_is_blind_to_attribution(judge):
    raws = [raw(r, "Division by zero") for r in ("Alpha", "Beta", "Gamma")]
    *_, lane = judge(raws, submit(confirmed()), EMPTY_SWEEP, SUMMARY)
    sent = json.dumps(lane.payloads)
    assert not any(name in sent for name in ("Alpha", "Beta", "Gamma", "lab/alpha"))


def test_adjudicator_cannot_infer_how_many_reported_it(judge):
    text = "Division by zero"
    raws = [raw("Alpha", text, severity="high"), raw("Beta", text, severity="medium")]
    *_, lane = judge(raws, submit(confirmed()), EMPTY_SWEEP, SUMMARY)
    assert "claimed severity: high\n" in lane.payloads[0]["messages"][-1]["content"]


def test_severity_must_be_stated(judge):
    vague = {k: v for k, v in confirmed().items() if k != "severity"}
    script = (submit(vague), submit(confirmed()), EMPTY_SWEEP, SUMMARY)
    findings, *_, lane = judge([raw("Alpha", "Division by zero")], *script)
    assert "severity is required" in json.dumps(lane.payloads[1])
    assert findings["C1"].severity is Severity.high


def test_invented_quote_is_challenged_then_downgraded(judge):
    bad = submit(confirmed(code="    return items / 0  # not in the file"))
    findings, _, _, lane = judge(ONE, bad, bad, bad, EMPTY_SWEEP, SUMMARY)
    assert findings["C1"].status is Status.needs_human
    assert findings["C1"].reason.startswith("Downgraded by Wisdom")
    assert "not found" in lane.payloads[1]["messages"][-1]["content"]


def test_correction_is_accepted(judge):
    findings, *_ = judge(
        ONE, submit(confirmed(code="nope nope")), submit(confirmed()), EMPTY_SWEEP, SUMMARY
    )
    assert findings["C1"].status is Status.confirmed


def test_unchanged_code_needs_a_link_to_the_change(judge):
    old = confirmed(path="shop/cart.py", code='    return discount(price, float(form["percent"]))')
    findings, *_ = judge(ONE, submit(old), submit(old), submit(old), EMPTY_SWEEP, SUMMARY)
    assert findings["C1"].status is Status.needs_human

    linked = old | {"change_path": PATH, "change_code": "    if percent < 0 or percent > 100:"}
    findings, *_ = judge(ONE, submit(linked), EMPTY_SWEEP, SUMMARY)
    assert findings["C1"].status is Status.confirmed
    assert findings["C1"].anchor.path == "shop/cart.py"
    assert findings["C1"].anchor.in_diff is False


def test_duplicates_credit_every_reviewer(judge):
    raws = [raw("Alpha", "Division by zero"), raw("Beta", "Blows up without any products")]
    dup = {"id": "C2", "status": "duplicate", "duplicate_of": "C1", "reason": "same"}
    findings, *_ = judge(raws, submit(confirmed(), dup), EMPTY_SWEEP, SUMMARY)
    assert findings["C1"].reviewers == ["Alpha", "Beta"]
    assert findings["C2"].duplicate_of == "C1"


def test_circular_duplicates_are_not_lost(judge):
    raws = [raw("Alpha", "Division by zero"), raw("Beta", "Blows up without any products")]
    loop = submit(
        {"id": "C1", "status": "duplicate", "duplicate_of": "C2", "reason": "x"},
        {"id": "C2", "status": "duplicate", "duplicate_of": "C1", "reason": "x"},
    )
    findings, record, *_ = judge(raws, loop, loop, loop, EMPTY_SWEEP, SUMMARY)
    assert Status.unverified in {f.status for f in findings.values()}
    assert record.verified is False


def test_forgotten_candidate_is_unverified_not_dropped(judge):
    raws = [raw("Alpha", "Division by zero"), raw("Beta", "Blows up without any products")]
    partial = submit(confirmed())
    findings, record, *_ = judge(raws, partial, partial, partial, EMPTY_SWEEP, SUMMARY)
    assert findings["C2"].status is Status.unverified
    assert record.verified is False


def test_sweep_findings_face_the_same_verification(judge):
    missed = tool_call(
        "submit",
        findings=[
            {"path": PATH, "code": DIVISION, "severity": "high", "message": "Division by zero"},
            {
                "path": PATH,
                "code": "def total(items):",
                "severity": "low",
                "message": "Imaginary problem",
            },
        ],
    )
    findings, record, _, lane = judge(
        [],
        missed,
        submit({"id": "S1", "status": "rejected", "reason": "no"}, confirmed("S2")),
        SUMMARY,
    )
    assert {i: f.status for i, f in findings.items()} == {
        "S1": Status.rejected,
        "S2": Status.confirmed,
    }
    assert findings["S2"].reviewers == ["adjudicator"]
    assert record.swept
    assert (
        len(lane.payloads[1]["messages"]) == 2
    )  # a fresh conversation, not the one that found them


def test_outage_leaves_candidates_unverified(judge):
    down = Response(503, b"{}")
    findings, record, *_ = judge(ONE, down)
    assert findings["C1"].status is Status.unverified
    assert not record.verified
    assert "503" in record.error


def test_budget_exhaustion_keeps_earlier_decisions(judge):
    findings, record, summary, _ = judge(ONE, submit(confirmed()), Response(402, b"{}"))
    assert findings["C1"].status is Status.confirmed
    assert record.verified
    assert not record.swept
    assert "spending limit" in record.error
    assert summary == ""


def test_transient_failures_are_retried(repo, config, pr):
    limits = config.limits.model_copy(update={"request_retries": 2})
    config = config.model_copy(update={"limits": limits})
    lane = FakeLane(
        Response(429, b"", "1"),
        Response(200, b'{"error": {}}'),
        submit(confirmed()),
        EMPTY_SWEEP,
        SUMMARY,
    )
    _, record, _ = Adjudicator(repo, config, lane, pr, [PATH]).run(cluster(ONE, repo))
    assert not record.error


def test_time_is_checked_between_the_tools_of_one_answer(repo, config, pr, monkeypatch):
    many = [{"content": None, "tool_calls": [tool_call("list_files")] * 3}]
    lane = FakeLane(many)
    adjudicator = Adjudicator(repo, config, lane, pr, [PATH])
    used = []

    def slow(*_):
        used.append(1)
        adjudicator.session.deadline = 0
        return ""

    monkeypatch.setattr(adjudicator.session, "_dispatch", slow)
    _, record, _ = adjudicator.run(cluster(ONE, repo))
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
    *_, lane = judge(ONE, *calls, submit(confirmed()), EMPTY_SWEEP, SUMMARY)
    outputs = [m["content"] for m in lane.payloads[8]["messages"] if m["role"] == "tool"]
    assert "10:     return total(items)" in outputs[0]
    assert "average" not in outputs[1]
    assert "shop/cart.py:5:" in outputs[2]
    assert "-    if percent < 0" in outputs[3]
    assert "shop/cart.py" in outputs[4]
    assert all(o.startswith("Error") for o in outputs[5:])


def test_large_diffs_are_swept_in_parts_without_loss(judge, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.DIFF_CHARS", 120)
    lane_script = [EMPTY_SWEEP] * 4
    _, record, _, lane = judge([], *lane_script, SUMMARY, SUMMARY, SUMMARY)
    assert (record.swept, record.error) == (True, "")
    sweeps = [p["messages"][1]["content"] for p in lane.payloads if "Already known" in str(p)]
    sent = "".join(s.split("\n\nDiff:\n", 1)[1] for s in sweeps)
    assert len(sweeps) > 1
    assert "-    if percent < 0" in sent  # early in the first hunk
    assert "def average" in sent
    assert "len(items)" in sent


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
    script = (submit(confirmed(**change)), submit(confirmed()), EMPTY_SWEEP, SUMMARY)
    findings, record, _, lane = judge(ONE, *script)
    assert f"C1: {complaint}" in told(lane)
    assert findings["C1"].status is Status.confirmed
    assert record.verified


@pytest.mark.parametrize(
    "change", [{"status": "unverified"}, {"title": ""}, {"impact": ""}, {"severity": None}]
)
def test_a_decision_that_stays_unusable_is_not_published_as_confirmed(judge, change):
    bad = submit(confirmed(**change))
    findings, record, *_ = judge(ONE, bad, bad, bad, EMPTY_SWEEP, SUMMARY)
    assert findings["C1"].status is Status.unverified
    assert findings["C1"].problem == "Division by zero"
    assert not record.verified


def test_naming_unrelated_changed_code_does_not_confirm_old_code(judge):
    blamed = submit(
        confirmed(code="def total(items):", change_path=PATH, change_code="never written")
    )
    findings, *_ = judge(ONE, blamed, blamed, blamed, EMPTY_SWEEP, SUMMARY)
    assert findings["C1"].status is Status.needs_human


def test_a_question_for_people_needs_no_link_to_the_change(judge):
    question = confirmed(status="needs_human", code="def total(items):", impact="")
    findings, *_ = judge(ONE, submit(question), EMPTY_SWEEP, SUMMARY)
    assert (findings["C1"].status, findings["C1"].reason) == (Status.needs_human, "read it")


def test_what_is_published_comes_from_the_decision_and_the_source(judge):
    full = confirmed(fix=" guard it ", replacement="    return 0", code=DIVISION.strip())
    findings, *_ = judge(ONE, submit(full), EMPTY_SWEEP, SUMMARY)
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
    findings, *_ = judge(ONE, submit(part), EMPTY_SWEEP, SUMMARY)
    assert findings["C1"].status is Status.confirmed
    assert findings["C1"].replacement is None


def test_a_repeated_quote_is_anchored_where_the_reviewer_pointed(tmp_path, config, pr):
    git(tmp_path, "init", "-q", "-b", "main")
    base = commit(tmp_path, {PATH: "start = 1\n"})
    block = "def f(x):\n    return x.value\n\n"
    head = commit(tmp_path, {PATH: "start = 1\n" + block * 3})
    repo = Repo(tmp_path, base, head)
    decision = confirmed(code="    return x.value", replacement="    return 0")
    lane = FakeLane(submit(decision), EMPTY_SWEEP, SUMMARY)
    candidates = cluster([raw("Alpha", "x may be None", start=6)], repo)
    [f], *_ = Adjudicator(repo, config, lane, pr, [PATH]).run(candidates)
    assert f.anchor
    assert (f.anchor.start_line, f.replacement) == (6, "    return 0")


THREE = [raw("Alpha", "one", 9), raw("Beta", "two", 9), raw("Gamma", "three", 10)]


def duplicate(identifier, of):
    return {"id": identifier, "status": "duplicate", "duplicate_of": of, "reason": "same"}


def test_a_chain_of_duplicates_credits_the_original(judge):
    chain = submit(duplicate("C1", "C2"), duplicate("C2", "C3"), confirmed("C3"))
    findings, record, _, lane = judge(THREE, chain, chain, chain, EMPTY_SWEEP, SUMMARY)
    assert "C1: duplicate_of must point at the original" in told(lane)
    assert findings["C3"].reviewers == ["Alpha", "Beta", "Gamma"]
    assert [findings[i].duplicate_of for i in ("C1", "C2", "C3")] == ["C3", "C3", None]
    assert record.verified


def test_a_dangling_duplicate_is_not_lost(judge):
    lost = submit(duplicate("C1", "C9"))
    findings, record, *_ = judge(ONE, lost, lost, lost, EMPTY_SWEEP, SUMMARY)
    assert (findings["C1"].status, findings["C1"].duplicate_of) == (Status.unverified, None)
    assert not record.verified


def test_later_batches_can_point_at_earlier_decisions(repo, config, pr):
    small = config.adjudicator.model_copy(update={"batch_size": 1})
    config = config.model_copy(update={"adjudicator": small})
    raws = [raw("Alpha", "one", 9), raw("Beta", "two", 10)]
    lane = FakeLane(submit(confirmed()), submit(duplicate("C2", "C1")), EMPTY_SWEEP, SUMMARY)
    findings, record, _ = Adjudicator(repo, config, lane, pr, [PATH]).run(cluster(raws, repo))
    assert {f.id: f.reviewers for f in findings}["C1"] == ["Alpha", "Beta"]
    assert record.verified
    second = lane.payloads[1]["messages"][1]["content"]
    assert f"C1: {PATH}: Crashes on an empty list" in second
    assert "--- C2" in second
    assert "--- C1" not in second


def test_an_adjudicator_that_never_submits_is_stopped(repo, config, pr):
    short = config.adjudicator.model_copy(update={"max_steps": 3})
    config = config.model_copy(update={"adjudicator": short})
    lane = FakeLane(*[tool_call("list_files")] * 50)
    findings, record, _ = Adjudicator(repo, config, lane, pr, [PATH]).run(cluster(ONE, repo))
    assert len(lane.payloads) == 12  # one conversation may be bad luck, a second is not
    assert "Call submit now" in told(lane, 3)
    assert record.error == "the adjudicator did not submit a usable answer"
    assert findings[0].status is Status.unverified


def test_the_sweep_can_be_turned_off(repo, config, pr):
    off = config.adjudicator.model_copy(update={"sweep": False})
    config = config.model_copy(update={"adjudicator": off})
    lane = FakeLane(submit(confirmed()), SUMMARY)
    _, record, summary = Adjudicator(repo, config, lane, pr, [PATH]).run(cluster(ONE, repo))
    assert (record.verified, record.swept, record.error) == (True, False, "")
    assert summary == "Adds average."


def test_a_refusal_by_the_provider_is_not_retried(judge):
    *_, record, _, lane = judge(ONE, Response(401, b"{}"))
    assert record.error == "the provider refused the request (HTTP 401)"
    assert len(lane.payloads) == 1


def test_running_out_of_time_stops_adjudication(repo, config, pr):
    late = config.adjudicator.model_copy(update={"timeout_minutes": 1e-9})
    config = config.model_copy(update={"adjudicator": late})
    lane = FakeLane()
    findings, record, _ = Adjudicator(repo, config, lane, pr, [PATH]).run(cluster(ONE, repo))
    assert record.error == "adjudication timed out"
    assert findings[0].status is Status.unverified


def test_the_most_severe_findings_come_first(repo, config, pr):
    answers = submit(confirmed(severity="low"), confirmed("C2", severity="critical"))
    lane = FakeLane(answers, EMPTY_SWEEP, SUMMARY)
    raws = [raw("Alpha", "one", 9), raw("Beta", "two", 10)]
    findings, *_ = Adjudicator(repo, config, lane, pr, [PATH]).run(cluster(raws, repo))
    assert [f.id for f in findings] == ["C2", "C1"]


def test_tool_output_is_bounded(judge, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.TOOL_CHARS", 40)
    *_, lane = judge(
        ONE, tool_call("read_file", path=PATH), submit(confirmed()), EMPTY_SWEEP, SUMMARY
    )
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
    *_, lane = judge(ONE, call, submit(confirmed()), EMPTY_SWEEP, SUMMARY)
    assert told(lane) == answer


def test_a_long_file_is_read_in_parts(judge, monkeypatch):
    monkeypatch.setattr(Repo, "read", lambda *_: "\n".join("x" * 900))
    call = tool_call("read_file", path=PATH, start_line=2, end_line=900)
    *_, lane = judge([], call, EMPTY_SWEEP, SUMMARY)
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
    [candidate] = cluster([raw("Alpha", "Null value", 50)], Repo(tmp_path, base, head))
    anchor, problem = verify_quote(Repo(tmp_path, base, head), decision, _near(decision, candidate))
    assert problem == ""
    assert anchor
    assert anchor.start_line == 1


STEP = {"source": "cart()", "target": "average()", "text": "no items"}


def test_steps_are_kept_for_the_diagram(judge):
    findings, *_, lane = judge(ONE, submit(confirmed(steps=[STEP, STEP])), EMPTY_SWEEP, SUMMARY)
    assert [s.text for s in findings["C1"].steps] == ["no items", "no items"]
    assert "also give `steps`" in lane.payloads[0]["messages"][0]["content"]


@pytest.mark.parametrize(
    "steps",
    [None, "a -> b", [STEP], [STEP] * 9, [STEP, {"source": "x"}], [STEP, STEP | {"text": "x" * 101}]],
)  # fmt: skip
def test_unusable_steps_cost_neither_the_finding_nor_a_retry(judge, steps):
    findings, record, _, lane = judge(ONE, submit(confirmed(steps=steps)), EMPTY_SWEEP, SUMMARY)
    assert (findings["C1"].status, findings["C1"].steps) == (Status.confirmed, [])
    assert record.verified
    assert len(lane.payloads) == 3
    # The publish job validates again, because the artifact may have been edited.
    edited = findings["C1"].model_dump() | {"steps": steps}
    assert Finding.model_validate(edited) == findings["C1"]


def test_steps_are_not_asked_for_when_diagrams_are_off(repo, config, pr):
    config = config.model_copy(update={"publish": Publish(diagrams=False)})
    lane = FakeLane(submit(confirmed()), EMPTY_SWEEP, SUMMARY)
    Adjudicator(repo, config, lane, pr, [PATH]).run(cluster(ONE, repo))
    assert "`steps`" not in lane.payloads[0]["messages"][0]["content"]


def test_one_stuck_batch_does_not_stop_the_others(repo, config, pr):
    judge = config.adjudicator.model_copy(update={"batch_size": 1, "max_steps": 3})
    raws = [raw("Alpha", "Division by zero"), raw("Beta", "Blows up without any products")]
    silent = [{"role": "assistant", "content": "hm"}]
    lane = FakeLane(*[silent] * 6, submit(confirmed("C2")), EMPTY_SWEEP, SUMMARY)
    findings, record, summary = Adjudicator(
        repo, config.model_copy(update={"adjudicator": judge}), lane, pr, [PATH]
    ).run(cluster(raws, repo))
    assert {f.id: f.status for f in findings} == {
        "C1": Status.unverified,
        "C2": Status.confirmed,
    }
    assert (record.verified, record.swept, summary) == (False, True, "Adds average.")
    assert record.error == "the adjudicator did not submit a usable answer"


MISSED = tool_call(
    "submit",
    findings=[{"path": PATH, "code": DIVISION, "severity": "critical", "message": "By zero"}],
)


def test_a_sweep_finding_that_cannot_be_checked_is_still_reported(judge):
    findings, record, *_ = judge([], MISSED, Response(402, b"{}"))
    assert (findings["S1"].status, findings["S1"].severity) == (Status.unverified, "critical")
    assert not record.verified


def test_what_the_sweep_found_before_an_unusable_reply_is_kept(judge, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.DIFF_CHARS", 120)
    broken = [{"content": None, "tool_calls": ["not a call"]}]
    findings, record, *_ = judge([], MISSED, broken, submit(confirmed("S1")))
    assert findings["S1"].status is Status.confirmed
    assert (record.swept, record.error) == (False, "internal error: AttributeError")


def test_what_the_sweep_found_before_it_failed_is_still_checked(judge, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.DIFF_CHARS", 120)
    findings, record, *_ = judge([], MISSED, Response(503, b""), submit(confirmed("S1")), SUMMARY)
    assert findings["S1"].status is Status.confirmed
    assert not record.swept
    assert "503" in record.error


def test_a_part_the_sweep_got_no_answer_for_makes_it_incomplete(repo, config, pr, monkeypatch):
    monkeypatch.setattr("wisdom.adjudicate.DIFF_CHARS", 120)
    short = config.adjudicator.model_copy(update={"max_steps": 3})
    config = config.model_copy(update={"adjudicator": short})
    silent = [{"role": "assistant", "content": "hm"}]
    lane = FakeLane(*[silent] * 6, *[MISSED] * 3, submit(confirmed("S1")), SUMMARY)
    findings, record, _ = Adjudicator(repo, config, lane, pr, [PATH]).run([])
    assert [f.status for f in findings] == [Status.confirmed]  # the later parts were still searched
    assert not record.swept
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
    lane = FakeLane(submit(confirmed()), EMPTY_SWEEP, SUMMARY)
    Adjudicator(repo, config, lane, pr, [PATH]).run(cluster(ONE, repo))
    assert all(("cache_control" in payload) is cached for payload in lane.payloads)


def test_an_empty_answer_is_sent_back_in_a_valid_form(judge):
    *_, lane = judge(ONE, [{"content": None}], submit(confirmed()), EMPTY_SWEEP, SUMMARY)
    assert lane.payloads[1]["messages"][-2] == {"role": "assistant", "content": "(no answer)"}


def test_cut_off_arguments_are_sent_back_as_valid_json(judge):
    cut = {"id": "t", "type": "function", "function": {"name": "submit", "arguments": '{"deci'}}
    findings, *_, lane = judge(ONE, cut, submit(confirmed()), EMPTY_SWEEP, SUMMARY)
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
    limits = config.limits.model_copy(update={"request_retries": 2})
    config = config.model_copy(update={"limits": limits})
    adjudicator = Adjudicator(repo, config, lane, pr, [PATH])
    _, record, _ = adjudicator.run(cluster(ONE, repo))
    assert record.error == "adjudication timed out"
    assert sleeps == [0.5]
