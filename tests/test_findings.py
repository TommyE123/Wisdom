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
        ("Use < instead of <=.", "Use > instead of >=."),
        ("Should be `n - 1`", "Should be `n + 1`"),
        ("Fails when x ≤ y", "Fails when x ≥ y"),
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


def test_reports_without_a_location_merge_only_when_they_quote_the_same_code(repo):
    gone, text = "code_that_is_gone()", "Division by zero"
    same = [raw("A", text, 0, 0, existing_code=gone), raw("B", text, 0, 0, existing_code=gone)]
    [found] = cluster(same, repo)
    assert (found.reviewers, found.start_line, found.end_line) == (["A", "B"], 0, 0)
    other = raw("B", text, 0, 0, existing_code="something_else()")
    located = raw("C", text, existing_code=gone)
    assert len(cluster([same[0], other, located], repo)) == 3


def test_a_given_location_is_not_moved(repo):
    [found] = cluster([raw("A", "x", 3, 4, existing_code="return total(items) / len(items)")], repo)
    assert (found.start_line, found.end_line) == (3, 4)


def test_merged_reports_cover_the_widest_range_and_stay_in_order(repo):
    first, *_, last = cluster(
        [raw("A", "later", 30, 31), raw("A", "x", 2, 6), raw("B", "x", 5, 9)], repo
    )
    assert (first.id, first.start_line, first.end_line) == ("C1", 2, 9)
    assert (last.id, last.start_line) == ("C2", 30)


def test_fingerprint_depends_on_the_path_and_the_code():
    assert len({fingerprint(p, c) for p in ("a", "b") for c in ("x = foo()", "x = bar()")}) == 4
