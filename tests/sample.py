"""The simulated review pictured in the README. `uv run python -m tests.sample` prints its Markdown.

Everything here is made up: the pull request, the findings, the costs and the times. Only the layout
is real, because `wisdom.report` writes it.
"""

from wisdom.config import DEFAULT_REVIEWERS, Adjudicator
from wisdom.models import Adjudication, Anchor, Usage, Verdict
from wisdom.report import inline_comment, is_inline, on_the_diff, render

from .factories import finding, result, run


def sample():
    """A finished review of an imaginary pull request."""
    spent = [0.412, 0.287, 0.031]
    raised = [3, 2, 4]
    noise = {"reviewer": "x", "path": "shop/pricing.py", "message": "x"}
    reviewers = [
        run(r.name, model=r.model, usage=Usage(cost_usd=cost), duration_s=70 + 31 * i,
            findings=[noise] * count)
        for i, (r, cost, count) in enumerate(zip(DEFAULT_REVIEWERS, spent, raised, strict=True))
    ]  # fmt: skip
    judge = Adjudication(
        provider="openrouter", model=Adjudicator().model, verified=True,
        duration_s=148, usage=Usage(cost_usd=0.634),
    )  # fmt: skip
    checkout, pricing = "shop/checkout.py", "shop/pricing.py"
    return result(
        finding(
            "C1",
            severity="critical",
            reviewers=["DeepSeek"],
            title="A discount over 100% pays the customer",
            problem="The range check on `percent` was removed, and `checkout()` passes the form value "
            "straight in. A value of 150 gives a negative total.",
            impact="Anyone can place an order for less than nothing.",
            fix="Restore the check in `discount()`.",
            steps=[
                {"source": "Shopper", "target": "checkout()", "text": "percent = 150"},
                {"source": "checkout()", "target": "discount()", "text": "price, 150"},
                {
                    "source": "discount()",
                    "target": "checkout()",
                    "text": "no range check: total < 0",
                    "fault": True,
                },
                {"source": "checkout()", "target": "Shopper", "text": "pays the shopper"},
            ],
            anchor=Anchor(path=checkout, start_line=18, end_line=18, code="x", in_diff=True),
        ),
        finding(
            "C2",
            severity="high",
            reviewers=["Gemini", "OpenAI"],
            title="average() crashes on an empty basket",
            problem="`len(items)` is 0 when the basket is empty, so the division raises an error.",
            impact="The basket page fails for every new visitor.",
            replacement="    return total(items) / len(items) if items else 0",
            anchor=Anchor(path=pricing, start_line=10, end_line=10, code="x", in_diff=True),
        ),
        finding(
            "C3",
            status="needs_human",
            severity="medium",
            reviewers=["OpenAI"],
            title="Totals are no longer rounded",
            problem="`total()` used to return whole pennies and now returns fractions of one.",
            impact="",
            reason="Check whether the payment provider rounds amounts or rejects them.",
            anchor=Anchor(path=pricing, start_line=2, end_line=2, code="x", in_diff=True),
        ),
        *[finding(f"R{i}", status="rejected", reviewers=["DeepSeek"]) for i in range(5)],
        head="4f2a91c7be03" + "0" * 28,
        verdict=Verdict.request_changes,
        reviewers=reviewers,
        adjudication=judge,
        total=Usage(cost_usd=sum(spent) + 0.634, input_tokens=918_204, output_tokens=61_377),
        duration_s=392,
        wisdom_version="0.1.0",
    )


if __name__ == "__main__":
    review = sample()
    on_lines = [f for f in review.findings if is_inline(f)]
    print(
        render(
            review, inline={f.id: on_the_diff(review.pr, f.anchor) for f in on_lines if f.anchor}
        )
    )
    print(f"\n---\n\n{inline_comment(on_lines[0], show_reviewers=True, pr=review.pr)['body']}")
