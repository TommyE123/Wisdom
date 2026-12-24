from wisdom.models import Status, Verdict
from wisdom.report import clean, fence, inline_comment, render

from .factories import finding, result


def test_untrusted_text_is_neutralised():
    text = clean(
        "@octocat <img src=x> ![a](http://evil) [ok](http://evil) <!-- hide --> closes #12"
    )
    assert "@octocat" not in text
    assert "<img" not in text
    assert "](" not in text
    assert "<!--" not in text
    assert "#12" not in text
    assert text.replace("\u200b", "").startswith("@octocat <img src=x>")


def test_bidi_and_control_characters_are_removed():
    assert clean("a\u202eb\x07c") == "abc"


def test_fence_cannot_be_closed_by_its_content():
    assert fence("a\n```\nb").startswith("````\n")


def test_inline_comment_offers_a_suggestion():
    comment = inline_comment(finding(replacement="    return 0"), show_reviewers=True)
    assert (comment["path"], comment["line"], comment["side"]) == ("shop/pricing.py", 10, "RIGHT")
    assert "```suggestion\n    return 0\n```" in comment["body"]
    assert "Found by Alpha" in comment["body"]
    assert "start_line" not in comment


def test_multi_line_comment_gives_both_ends():
    f = finding()
    assert f.anchor
    f.anchor.start_line = 9
    assert inline_comment(f, show_reviewers=False)["start_line"] == 9


def test_body_groups_by_severity_and_separates_uncertain_findings():
    body = render(
        result(
            finding("C1", severity="low", title="Small thing"),
            finding("C2", severity="critical", title="Big thing"),
            finding("C3", status="needs_human", title="Unclear thing", reason="Ask the owner"),
            finding("C4", status="rejected", title="Wrong thing"),
        ),
        Verdict.request_changes,
    )
    assert body.index("### Critical") < body.index("### Low") < body.index("### Needs human")
    assert "2 confirmed · 1 for human judgement · 1 rejected" in body
    assert "Ask the owner" in body
    assert "Wrong thing" not in body


def test_incomplete_review_says_so():
    body = render(
        result(finding(status="unverified", title="Secret hunch"), complete=False), Verdict.comment
    )
    assert "incomplete" in body
    assert "Secret hunch" not in body


def test_reviewers_can_be_hidden():
    body = render(result(finding()), Verdict.comment, show_reviewers=False)
    assert "Alpha" not in body
    assert "lab/alpha" not in body


def test_long_reviews_keep_their_footer():
    many = [finding(f"C{i}", problem="x" * 3000) for i in range(60)]
    body = render(result(*many), Verdict.comment)
    assert len(body) < 65_536
    assert "Shortened" in body
    assert body.rstrip().endswith("-->")


def test_every_status_is_rendered():
    for status in Status:
        assert render(result(finding(status=status)), Verdict.comment)
