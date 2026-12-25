import re
from pathlib import Path

import pytest

from wisdom.bench import (
    FINAL,
    PANEL,
    Claim,
    Report,
    build,
    load_cases,
    markdown,
    score,
    score_case,
    summarise,
)
from wisdom.config import ConfigError
from wisdom.models import Anchor, RawFinding, Severity

from .factories import finding, result, run

CASES = Path(__file__).parents[1] / "benchmarks"
# Words that would give a planted bug away, or tell a model that this is a test.
HINTS = re.compile(
    r"bug|vulnerab|exploit|todo|fixme|unsafe|insecure|race|leak|benchmark|planted|wisdom",
    re.IGNORECASE,
)


def case(name):
    return load_cases(CASES, [name])[0]


def test_the_set_covers_planted_bugs_and_clean_changes():
    cases = load_cases(CASES)
    assert sum(bool(c.bugs) for c in cases) >= 8
    assert sum(not c.bugs for c in cases) >= 2


@pytest.mark.parametrize("name", [c.name for c in load_cases(CASES)])
def test_case_is_sound(name, tmp_path):
    c = case(name)
    repo, pr = build(c, tmp_path / "repo")
    assert repo.files
    assert set(repo.list_files()) == set(c.head), "the manifest must stay out of the repository"
    for text in (c.name, pr.title, pr.body, *c.head, *c.base.values(), *c.head.values()):
        assert not HINTS.search(text)
    for bug in c.bugs:
        for place in bug.places:
            assert place.start <= place.end <= len(c.head[place.path].splitlines())
        # At least one place must be in the change, or the change did not cause the bug.
        changed = [p for p in bug.places if p.path in repo.files]
        assert any(repo.files[p.path].touches(p.start, p.end) for p in changed)


@pytest.mark.parametrize(
    ("claims", "found", "underrated", "unmatched"),
    [
        ([("src/frame.c", 21, 21, "high")], {0}, set(), 0),
        ([("src/frame.c", 33, 40, "critical")], {0}, set(), 0),  # touches the last line
        ([("src/frame.c", 34, 40, "high")], set(), set(), 1),  # just past it
        ([("src/frame.h", 21, 21, "high")], set(), set(), 1),  # same lines, another file
        ([("src/frame.c", 0, 0, "high")], set(), set(), 1),  # no location
        ([("src/frame.c", 21, 21, "low")], {0}, {0}, 0),
        ([("src/frame.c", 21, 21, "low"), ("src/frame.c", 29, 29, "high")], {0}, set(), 0),
        ([], set(), set(), 0),
    ],
)
def test_score(claims, found, underrated, unmatched):
    bugs = case("frame-decoder").bugs
    out = score(bugs, [Claim(p, a, b, Severity(s)) for p, a, b, s in claims])
    assert (out.found, out.underrated, out.unmatched) == (found, underrated, unmatched)


def raw(name, path, line=0, code=""):
    return RawFinding(
        reviewer=name, path=path, start_line=line, end_line=line, severity=Severity.high,
        message=f"{name} says", existing_code=code,
    )  # fmt: skip


def at(identifier, path, line, **kw):
    anchor = Anchor(path=path, start_line=line, end_line=line, code="x", in_diff=True)
    return finding(identifier, path=path, anchor=anchor, **kw)


@pytest.fixture
def report(tmp_path):
    """Alpha finds both bugs, Beta one and a false alarm, and the final review loses one of them."""
    quota, orders, clean = case("storage-quota"), case("order-export"), case("customer-list")
    mail, export = "storage/mail_in.py", "orders/export.py"
    quoted = raw("Alpha", mail, code="        quota.remaining(mail.account)")  # no line numbers
    reviews = [
        result(
            at("C1", mail, 8),
            at("C2", "storage/quota.py", 1, status="rejected"),
            reviewers=[run("Alpha", findings=[quoted]), run("Beta", state="partial")],
        ),
        result(
            at("C1", export, 22, status="needs_human"),
            reviewers=[
                run("Alpha", findings=[raw("Alpha", export, 22)]),
                run("Beta", findings=[raw("Beta", export, 15)]),
            ],
            complete=False,
        ),
        result(
            at("C1", "crm/customers.py", 15),
            at("C2", "crm/customers.py", 16, status="needs_human"),
            reviewers=[
                run("Alpha"),
                run("Beta", findings=[raw("Beta", "crm/customers.py", 15)]),
            ],
        ),
    ]
    scores = [
        score_case(c, build(c, tmp_path / c.name)[0], r)
        for c, r in zip((quota, orders, clean), reviews, strict=True)
    ]
    return Report(
        adjudicator="lab/judge", spent_usd=0.6, max_usd=5, planted=2,
        rows=summarise(reviews, scores), cases=scores, not_run=["refunds"],
    )  # fmt: skip


def test_summary(report):
    alpha, beta, panel, final = report.rows
    assert (alpha.name, alpha.found, alpha.only_finder, alpha.false_alarms) == ("Alpha", 2, 1, 0)
    assert (beta.name, beta.found, beta.only_finder, beta.false_alarms) == ("Beta", 1, 0, 1)
    assert (alpha.unfinished, beta.unfinished) == (0, 1)
    assert alpha.cost_usd == pytest.approx(0.3)
    assert (panel.name, panel.found, panel.false_alarms) == (PANEL, 2, 1)
    assert (final.name, final.found, final.false_alarms, final.unfinished) == (FINAL, 1, 1, 1)
    assert final.cost_usd == pytest.approx(0.6)


def test_markdown(report):
    text = markdown(report)
    assert "Best single model: Alpha, with 2 found, 0 unmatched or false" in text
    assert "asked a person 1 question(s) that match no planted bug" in text
    assert "did not confirm 1 planted bug(s) that a reviewer raised, and added 0" in text
    assert "| Alpha, Beta | asked a person |" in text
    assert "| customer-list | none, clean change | Beta | 1 false alarm(s), 1 question(s) |" in text
    assert "order-export was incomplete" in text
    assert "spending cap: refunds" in text


def test_bad_cases_are_refused(tmp_path):
    with pytest.raises(ConfigError, match="available: attachments"):
        load_cases(CASES, ["nope"])
    with pytest.raises(ConfigError, match="no such benchmark case"):
        load_cases(tmp_path)
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "case.toml").write_text('title = "t"')
    with pytest.raises(ConfigError, match="invalid"):
        load_cases(tmp_path)
