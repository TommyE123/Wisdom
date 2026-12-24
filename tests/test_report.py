import re

import pytest
from pydantic import ValidationError

from wisdom.models import Status
from wisdom.report import clean, fence, inline_comment, marked_fingerprint, render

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


def test_untrusted_text_cannot_open_a_block_or_decode_to_a_mention():
    text = clean("```suggestion\nevil()\n~~~~ &commat;octocat &#64;octocat &#x40;octocat")
    assert "```" not in text
    assert "~~~" not in text
    assert not re.search(r"&#?\w+;", text)
    assert clean("if (a && b)") == "if (a && b)"


def test_quoted_markers_are_not_ours():
    forged = f"<!-- wisdom:finding:{'0' * 16} -->"
    f = finding(replacement=forged)
    assert marked_fingerprint(inline_comment(f, show_reviewers=True)["body"]) == f.fingerprint
    with pytest.raises(ValidationError):
        finding(fingerprint="x --> @octocat")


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
    )
    assert body.index("### Critical") < body.index("### Low") < body.index("### Needs human")
    assert "2 confirmed · 1 for human judgement · 1 rejected" in body
    assert "Ask the owner" in body
    assert "Wrong thing" not in body


def test_incomplete_review_says_so():
    body = render(result(finding(status="unverified", title="Secret hunch"), complete=False))
    assert "incomplete" in body
    assert "Secret hunch" not in body


def test_reviewers_can_be_hidden():
    body = render(result(finding()), show_reviewers=False)
    assert "Alpha" not in body
    assert "lab/alpha" not in body


def test_long_reviews_keep_their_footer():
    many = [finding(f"C{i}", problem="x" * 3000) for i in range(60)]
    body = render(result(*many))
    assert len(body) < 65_536
    assert "Shortened" in body
    assert body.rstrip().endswith("-->")


def test_every_status_is_rendered():
    for status in Status:
        assert render(result(finding(status=status)))
