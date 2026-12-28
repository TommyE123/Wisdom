import re

import pytest
from pydantic import ValidationError

from wisdom.models import Severity, Status, Usage
from wisdom.report import (
    BODY_LIMIT,
    claim,
    clean,
    code_span,
    fence,
    inline_comment,
    is_inline,
    line,
    marked_fingerprint,
    render,
    run_id,
)

from .factories import finding, result, run


def test_long_file_names_cannot_make_the_review_too_long_to_post():
    names = [f"{i}{'x' * 900}.lock" for i in range(150)]
    body = render(result(finding(), files_excluded=names))
    assert len(body) <= BODY_LIMIT
    assert f"0{'x' * 39}…" in body
    assert f"{'x' * 74}.lock`" in body
    assert "150 changed file(s) not reviewed" in body
    assert "Crashes on an empty list" in body


def test_untrusted_text_is_neutralised():
    text = clean(
        "@octocat <img src=x> @<1234-ab> ![a](http://evil) [ok](http://evil) <!-- hide --> closes #12"
    )
    assert "@octocat" not in text
    assert "@<" not in text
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


def test_a_comment_is_checked_again_without_who_found_it_or_what_to_replace():
    step = {"source": "a", "target": "b", "text": "c"}
    f = finding(replacement="return 0", steps=[step, step], fix="Return 0 for @nobody")
    severity, text = claim(inline_comment(f, show_reviewers=True)["body"])
    assert severity is Severity.high
    assert "len(items) is 0" in text
    assert text.endswith("**Fix:** Return 0 for @nobody")
    assert claim("edited by hand")[0] is Severity.high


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
    assert (
        body.index("🔴 Critical:") < body.index("🔵 Low:") < body.index("🤔 Needs human judgement:")
    )
    assert "2 confirmed · 1 for human judgement · 1 rejected" in body
    assert "Ask the owner" in body
    assert body.index("🤔 Needs human judgement:") < body.index("Wrong thing")


def test_rejected_findings_are_folded_with_the_reason():
    wrong = finding(
        "C1", status="rejected", title="Leaks @me", problem="No lock", reason="The caller locks",
        anchor=None,
    )  # fmt: skip
    body = render(result(wrong, finding("C2", status="needs_human"), reviewers=[]))
    section = body[body.index("<summary>1 rejected finding(s), and why</summary>") :]
    head = "<b>🗑️ Rejected:</b> Leaks @\u200bme (<code>shop/pricing.py</code>, high)"
    assert f"{head}\n\nNo lock" in section
    assert "**Why it was rejected:** The caller locks" in section
    assert "Found by Alpha" in section
    assert section.count("</details>") == 1
    assert "Alpha" not in render(result(wrong, reviewers=[]), show_reviewers=False)
    assert "Rejected" not in render(result(finding()))


def test_a_rejected_path_cannot_add_markup():
    f = finding(
        status="rejected", title="Odd ` tick", path="@octocat <img src=x> <!-- x", anchor=None
    )
    body = render(result(f))
    assert "<img" not in body
    assert "<!-- x" not in body
    assert "Odd &#96; tick (<code>@octocat &lt;img src=x&gt; &lt;!-- x</code>, high)" in body


def test_a_long_review_shortens_rejected_findings_first():
    wrong = [finding(f"R{i}", status="rejected", problem="w" * 3000) for i in range(20)]
    body = render(result(*wrong, finding("C1", problem="x" * 3000)))
    assert len(body) <= BODY_LIMIT
    assert "20 rejected finding(s). This review is too long to list them" in body
    assert "w" * 3000 not in body
    assert "x" * 3000 in body


def test_rejected_findings_never_cost_a_diagram():
    wrong = [finding(f"R{i}", status="rejected", problem="w" * 3000) for i in range(20)]
    body = render(result(*wrong, finding("C1", steps=[step()] * 3)))
    assert len(body) <= BODY_LIMIT
    assert "```mermaid" in body
    assert "Shortened" not in body


def test_incomplete_review_says_so():
    assert "incomplete" in render(result(complete=False))


def test_findings_never_checked_come_last_and_say_so():
    unchecked = finding("C1", status="unverified", title="A hunch @me", severity="critical")
    body = render(result(unchecked, finding("C2", status="needs_human"), complete=False))
    assert "0 confirmed · 1 for human judgement · 1 not checked" in body
    assert "> 1 finding(s) were raised but never checked." in body
    assert "<b>❔ Not checked:</b> A hunch @\u200bme" in body
    assert body.index("Needs human judgement:") < body.index("Not checked:")


def test_reviewers_can_be_hidden():
    body = render(result(finding()), show_reviewers=False)
    assert "Alpha" not in body
    assert "lab/alpha" not in body


def test_long_reviews_keep_their_footer():
    many = [finding(f"C{i}", problem="x" * 3000) for i in range(60)]
    body = render(result(*many))
    assert len(body) < 65_536
    assert "Shortened" in body
    # The first keep their detail, the last become one line, none disappears, and every section closes.
    assert "x" * 3000 in body
    assert body.count("(<code>shop/pricing.py:10</code>)") == len(many)
    assert 1 < body.count("<details>") == body.count("</details>") < len(many)
    assert body.rstrip().endswith("-->")


def test_every_status_is_rendered():
    for status in Status:
        assert render(result(finding(status=status)))


def test_numbers_in_the_review_match_the_result():
    body = render(
        result(
            finding("C1", reviewers=["Alpha", "Beta"]),
            finding("C2", reviewers=["Beta"], status="rejected"),
            reviewers=[
                run("Alpha"),
                run("Beta", state="partial", error="1 of 2 | files"),
            ],
            total=Usage(cost_usd=1.234, input_tokens=12345, output_tokens=678, cost_estimated=True),
        )
    )
    assert "| Alpha | `lab/alpha` | complete | 0 | 1 | $0.100 | 10s |" in body
    assert "| Beta | `lab/beta` | partial: 1 of 2 / files | 0 | 1 | $0.100 | 10s |" in body
    assert "| Adjudicator | `lab/judge` | complete | | | $0.000 | 0s |" in body
    assert "about $1.23 of $5.00 · 12,345 tokens in, 678 out · 1.0 min" in body
    assert f"Commit {'a' * 12} ·" in body


def test_reviewers_whose_commit_is_unknown_are_mentioned():
    runs = [
        run("Alpha", commit_confirmed=False),
        run("Beta"),
        run("Gamma", state="partial", commit_confirmed=False),
    ]
    assert "> The commit that 2 of 3 reviewers looked at couldn't be" in render(
        result(reviewers=runs)
    )
    # A failed reviewer contributed nothing, so there is nothing to warn about.
    assert "looked at" not in render(
        result(reviewers=[run(state="failed", commit_confirmed=False)])
    )


def test_a_finding_shows_everything_a_person_needs():
    f = finding(fix="Guard it", replacement="    return 0")
    shown = render(result(f))
    for part in (
        "<summary><b>🟠 High:</b> Crashes on an empty list (<code>shop/pricing.py:10</code>)</summary>\n\n",
        "len(items) is 0",
        "**Impact:** Checkout fails",
        "**Fix:** Guard it",
        "```\n    return 0\n```",
        "<sub>Found by Alpha</sub>",
    ):
        assert part in shown
    # Only a comment on the diff can carry a suggestion that GitHub applies.
    assert "```suggestion" not in shown


def test_a_replacement_equal_to_the_code_is_not_suggested():
    f = finding(replacement="    return total(items) / len(items)")
    assert "suggestion" not in inline_comment(f, show_reviewers=True)["body"]


def test_detail_moves_to_the_diff_or_the_earlier_comment():
    f = finding()
    inline = render(result(f), inline={"C1"})
    assert (
        "Crashes on an empty list (<code>shop/pricing.py:10</code>): see the comment on the code."
        in inline
    )
    assert "Checkout fails" not in inline
    open_already = render(result(f), already_open={f.fingerprint: "https://old"})
    assert "Raised before, [see the earlier comment](https://old)." in open_already
    # The earlier comment names only the reviewers of its own run.
    assert "<sub>Found by Alpha</sub>" in open_already
    hidden = render(result(f), already_open={f.fingerprint: "https://old"}, show_reviewers=False)
    assert "Found by" not in hidden


def test_only_confirmed_findings_on_the_diff_are_inline():
    assert is_inline(finding())
    assert not is_inline(finding(status="needs_human"))
    assert not is_inline(finding(anchor=None))
    with pytest.raises(ValueError, match="no anchor"):
        inline_comment(finding(anchor=None), show_reviewers=True)


def test_files_left_out_are_counted_and_listed():
    body = render(result(files_excluded=["a.png", "b`.lock"]), notes=["Read @this"])
    assert "> 2 changed file(s) were not reviewed, listed below." in body
    assert "- `a.png`\n- `b.lock`" in body
    assert "> Read @\u200bthis" in body


def test_long_text_is_cut_and_kept_on_one_line():
    assert clean("abcdef", 4) == "abc…"
    assert clean("abcd", 4) == "abcd"
    assert line(" a\n b ") == "a b"
    assert code_span("a`b\nc") == "`ab c`"
    assert code_span("`") == "`?`"


def test_a_result_is_identified_by_commit_and_start():
    one = result()
    assert run_id(one) == run_id(result())
    assert run_id(one) != run_id(result(head="b" * 40))
    assert run_id(one) != run_id(result(started_at="2026-01-02T00:00:00+00:00"))


def test_a_title_cannot_add_html_to_its_summary():
    f = finding(
        title='`x` </summary><img src="//evil"> &commat;me @me ![a](//evil)', path="a<b>.py"
    )
    f.anchor = None
    head = render(result(f)).split("<summary>")[1].split("</summary>")[0]
    assert head.startswith("<b>🟠 High:</b> <code>x</code> ")
    assert "(<code>a&lt;b&gt;.py</code>)" in head
    assert "<img" not in head
    assert "@me" not in head
    assert "&commat;" not in head


def test_a_huge_review_still_fits():
    many = [finding(f"C{i}", title="t" * 160) for i in range(400)]
    body = render(result(*many))
    assert len(body) <= BODY_LIMIT
    assert body.rstrip().endswith("-->")


def test_markdown_in_a_path_or_title_stays_literal():
    f = finding(title="Uses *args", path="a/__init__![x](y).py")
    f.anchor = None
    for body in (
        render(result(f)),
        render(result(f), inline={f.id}),
        render(result(f), already_open={f.fingerprint: "https://old"}),
    ):
        assert "Uses &#42;args (<code>a/&#95;&#95;init&#95;&#95;!&#91;x&#93;(y).py</code>)" in body


def step(source="a()", target="b()", text="calls", **kw):
    return {"source": source, "target": target, "text": text, **kw}


STEPS = [step(), step("b()", "a()", "fails: x > 100", fault=True)]
DIAGRAM = """```mermaid
sequenceDiagram
    autonumber
    participant p1 as a()
    participant p2 as b()
    p1->>p2: calls
    p2-xp1: 💥 fails\uff1a x \uff1e 100
```"""


def test_a_serious_bug_is_drawn_where_it_is_explained():
    f = finding(steps=STEPS)
    assert DIAGRAM in inline_comment(f, show_reviewers=True)["body"]
    assert DIAGRAM in render(result(f))
    assert "mermaid" not in render(result(f), inline={f.id})
    unserious = finding(steps=STEPS, severity="medium")
    unsure = finding(steps=STEPS, status="needs_human")
    for other in (unserious, unsure, finding()):
        assert "mermaid" not in render(result(other))


@pytest.mark.parametrize(
    "hostile",
    [
        "x\n%%{init: {}}%%", "x; p1->>p2: y", "x\n```\n@acme/all", "<img src=x>", "#60;b#62;",
        "wrap: x", "end", "click p1 href", "$$x$$", "\u202ex\u2028y", "[a](javascript:b)",
    ],
)  # fmt: skip
def test_model_text_is_only_ever_a_label(hostile):
    f = finding(steps=[step(hostile, "b", hostile), step(text=hostile, fault=True)])
    body = inline_comment(f, show_reviewers=False)["body"]
    lines = body.split("```mermaid\n")[1].split("\n```")[0].split("\n    ")
    assert len(lines) == 2 + len({hostile, "b", "a()", "b()"}) + 2
    labels = [
        entry.split(": " if "p2: " in entry or "p4: " in entry else " as ", 1)[1]
        for entry in lines[2:]
    ]
    assert not re.search(r"[\n<>%:;#@`$&{}\[\]|~^\\\"\u202e\u2028]", "".join(labels))
    assert body.count("```") == 2


def test_labels_keep_the_signs_that_carry_meaning():
    text = "doesn\u2019t \u2192 total \u2265 \u22121 \u2026 \u20ac5 e\u0301"
    assert f": {text}\n" in render(result(finding(steps=[step(text=text), step()])))


def test_steps_that_cannot_be_drawn_leave_only_the_words():
    many = [step(f"s{i}", f"t{i}") for i in range(4)]
    for steps in (many, [step("\u200b"), step()]):
        body = render(result(finding(steps=steps)))
        assert "mermaid" not in body
        assert "Checkout fails" in body


def test_a_long_review_drops_diagrams_before_words():
    steps = [step(text="x" * 100)] * 8
    findings = [
        finding(f"C{i}", problem=f"problem {i} " + "y" * 650, steps=steps) for i in range(50)
    ]
    assert "mermaid" in render(result(*findings[:5]))
    body = render(result(*findings))
    assert "mermaid" not in body
    assert "Shortened" not in body
    assert all(f"problem {i} " in body for i in range(50))
