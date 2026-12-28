"""The reusable workflow and its examples."""

import re
from pathlib import Path

from wisdom.config import Config, parse_config

ROOT = Path(__file__).parent.parent
REVIEW = (ROOT / ".github/workflows/review.yml").read_text(encoding="utf-8")


def test_only_the_review_step_receives_provider_keys():
    steps = re.split(r"\n(?=      - )", REVIEW.split("\njobs:")[1])
    # `secrets.X && 'set'` says whether a key exists without passing its value.
    holders = [s for s in steps if re.search(r"secrets\.\w+_API_KEY }}", s)]
    assert len(holders) == 1
    assert "name: Review\n" in holders[0]
    assert "github.token" not in holders[0]


def test_every_declared_key_reaches_the_review():
    declared = re.findall(r"^      (\w+_API_KEY):$", REVIEW, re.MULTILINE)
    assert declared
    for name in declared:
        assert f"{name}: ${{{{ secrets.{name} }}}}" in REVIEW
        assert f"{name}: ${{{{ secrets.{name} && 'set' }}}}" in REVIEW


def test_the_result_cannot_overwrite_the_publishing_code():
    publish = REVIEW.split("\n  publish:")[1]
    assert "name: wisdom-result\n          path: result\n" in publish
    assert "--result result/result.json" in publish


def test_example_configuration_is_valid():
    text = (ROOT / "examples/wisdom.toml").read_text(encoding="utf-8")
    assert parse_config(text).limits == Config().limits
    privacy = parse_config(re.sub(r"^# (?=\[|\w+ = )", "", text, flags=re.MULTILINE))
    provider = privacy.provider("openrouter")
    assert provider.extra_body == {"provider": {"data_collection": "deny", "zdr": True}}
    assert provider.model_copy(update={"extra_body": {}}) == Config().provider("openrouter")


def test_every_job_applies_the_same_settings():
    commands = re.findall(r"bin/wisdom (resolve|check|review|publish) ", REVIEW)
    assert sorted(commands) == ["check", "publish", "resolve", "review"]
    assert REVIEW.count("WISDOM_CONFIG: ${{ secrets.WISDOM_CONFIG }}") == len(commands)


def test_only_publishing_receives_the_app_key():
    before, publish = REVIEW.split("\n  publish:")
    assert "secrets.WISDOM_APP_PRIVATE_KEY }}" not in before
    assert publish.count("secrets.WISDOM_APP_PRIVATE_KEY }}") == 1
    assert "steps.app.outputs.token" not in before


def test_only_the_person_already_checked_can_re_run_a_paid_review():
    review = REVIEW.split("\n  review:")[1].split("\n    steps:")[0]
    condition = " ".join(review.split("if: >-")[1].split("runs-on:")[0].split())
    assert condition == (
        "needs.resolve.outputs.proceed == 'true' && "
        "(inputs.preflight || github.triggering_actor == github.actor)"
    )
    # The concurrency group too, or a refused re-run could cancel a paid review.
    assert review.count("github.triggering_actor == github.actor") == 2


def test_the_owl_is_posted_only_for_a_comment_that_starts_a_review():
    seen = REVIEW.split("\n  seen:")[1].split("\n  clear:")[0]
    condition = " ".join(seen.split("if: >-")[1].split("runs-on:")[0].split())
    assert condition == (
        "github.event_name == 'issue_comment' && !inputs.preflight && "
        "needs.resolve.outputs.proceed == 'true' && "
        "github.triggering_actor == github.actor"
    )


def test_the_owl_jobs_receive_no_secret_and_cannot_hold_up_a_review():
    owl = REVIEW.split("\n  seen:")[1].split("\n  review:")[0]
    assert "secrets." not in owl
    assert "uses:" not in owl
    # `always()`, so that a failed or cancelled review is reported.
    assert "if: always() && needs.seen.outputs.comment != ''" in owl
    for job in ("review", "publish"):
        needs = REVIEW.split(f"\n  {job}:")[1].split("needs: ")[1].splitlines()[0]
        assert "seen" not in needs
        assert "clear" not in needs
