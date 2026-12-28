from wisdom.findings import fingerprint, to_candidates
from wisdom.models import RawFinding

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


def test_every_finding_is_kept_in_file_and_line_order(repo):
    text = "Division by zero"
    raws = [raw("A", "later", 30, 31), raw("A", text), raw("B", text), raw("B", "x", path="a.py")]
    assert [(c.id, c.path, c.start_line, c.reviewer) for c in to_candidates(raws, repo)] == [
        ("C1", "a.py", 10, "B"),
        ("C2", PATH, 10, "A"),
        ("C3", PATH, 10, "B"),
        ("C4", PATH, 30, "A"),
    ]


def test_missing_location_is_recovered_from_the_quote(repo):
    quote = "return total(items) / len(items)"
    [found] = to_candidates([raw("A", "x", 0, 0, existing_code=quote)], repo)
    assert found.start_line == 10


def test_fingerprint_ignores_indentation_and_position():
    assert fingerprint("a", "  x = foo()\n") == fingerprint("a", "x  =  foo()")
    assert fingerprint("a", "x = foo()") != fingerprint("b", "x = foo()")


def test_a_given_location_is_not_moved(repo):
    quote = "return total(items) / len(items)"
    [found] = to_candidates([raw("A", "x", 3, 4, existing_code=quote)], repo)
    assert (found.start_line, found.end_line) == (3, 4)


def test_fingerprint_depends_on_the_path_and_the_code():
    assert len({fingerprint(p, c) for p in ("a", "b") for c in ("x = foo()", "x = bar()")}) == 4
