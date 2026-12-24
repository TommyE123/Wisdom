import pytest

from wisdom.findings import cluster, fingerprint
from wisdom.models import RawFinding, Severity

PATH = "shop/pricing.py"


def raw(reviewer, message, start=10, end=10, **kw):
    return RawFinding(
        reviewer=reviewer,
        path=kw.pop("path", PATH),
        start_line=start,
        end_line=end,
        message=message,
        **kw,
    )


def test_same_report_from_several_reviewers_merges_with_attribution(repo):
    found = cluster(
        [
            raw("B", "Division by zero when items is empty", severity=Severity.high),
            raw("A", "division by zero, when `items` is empty.", severity=Severity.medium),
            raw("A", "Division by zero when items is empty"),
        ],
        repo,
    )
    assert len(found) == 1
    assert found[0].reviewers == ["A", "B"]
    assert found[0].severity is Severity.high
    assert len(found[0].reports) == 3


def test_different_defects_on_one_line_stay_apart(repo):
    found = cluster(
        [
            raw("A", "Division by zero when items is empty"),
            raw("B", "Float rounding loses pennies here"),
        ],
        repo,
    )
    assert [c.reviewers for c in found] == [["A"], ["B"]]


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("`user` may be null when dereferenced", "`order` may be null when dereferenced"),
        ("The value is null", "The value is not null"),
        ("a runs before b", "b runs before a"),
    ],
)
def test_similar_wording_is_left_to_the_adjudicator(repo, one, other):
    assert len(cluster([raw("A", one), raw("B", other)], repo)) == 2


def test_same_words_elsewhere_stay_apart(repo):
    text = "Division by zero when items is empty"
    assert (
        len(cluster([raw("A", text), raw("B", text, 1, 2), raw("C", text, path="x.py")], repo)) == 3
    )


def test_missing_location_is_recovered_from_the_quote(repo):
    found = cluster([raw("A", "x", 0, 0, existing_code="return total(items) / len(items)")], repo)
    assert found[0].start_line == 10


def test_fingerprint_ignores_indentation_and_position():
    assert fingerprint("a", "  x = foo()\n") == fingerprint("a", "x  =  foo()")
    assert fingerprint("a", "x = foo()") != fingerprint("b", "x = foo()")
