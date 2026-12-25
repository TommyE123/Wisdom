"""The reusable workflow and its examples."""

import re
from pathlib import Path

from wisdom.config import Config, parse_config

ROOT = Path(__file__).parent.parent
REVIEW = (ROOT / ".github/workflows/review.yml").read_text(encoding="utf-8")


def test_only_the_review_step_receives_provider_keys():
    steps = re.split(r"\n(?=      - )", REVIEW.split("\njobs:")[1])
    # `secrets.X && 'set'` says whether a key exists without passing its value.
    holders = [s for s in steps if re.search(r"secrets\.\w+ }}", s)]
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
