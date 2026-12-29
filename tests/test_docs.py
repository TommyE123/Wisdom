"""The documentation must match the code."""

import re
import tomllib
from pathlib import Path

import pytest

from wisdom.config import Config, ModelRef, Provider, Reviewer, parse_config
from wisdom.report import render

from .sample import sample

DOCS = Path(__file__).parents[1] / "docs"
CONFIGURATION = (DOCS / "configuration.md").read_text()
BLOCKS = re.findall(r"^```toml\n(.*?)^```", CONFIGURATION, re.DOTALL | re.MULTILINE)


def test_documented_defaults_are_the_real_ones():
    assert parse_config(BLOCKS[0]) == Config()


def test_every_setting_is_documented():
    shown = tomllib.loads(BLOCKS[0])
    for name in Config.model_fields.keys() - {"providers", "reviewers"}:
        section = type(getattr(Config(), name))
        described_in_the_table = ModelRef.model_fields if name == "adjudicator" else {}
        assert section.model_fields.keys() - shown[name].keys() <= set(described_in_the_table), name
    for setting in {**Reviewer.model_fields, **Provider.model_fields}:
        assert f"| `{setting}`" in CONFIGURATION


@pytest.mark.parametrize("block", BLOCKS[1:])
def test_documented_examples_are_valid(block):
    # The provider example shows one reviewer, which is fewer than the default minimum.
    parse_config(block + ("" if "[limits]" in block else "[limits]\nmin_reviewers = 1\n"))


def test_the_sample_review_adds_up():
    result = sample()
    spent = sum(r.usage.cost_usd for r in result.reviewers) + result.adjudication.usage.cost_usd
    assert result.total.cost_usd == pytest.approx(spent)
    assert "## 🦉 Wisdom: fix before merging" in render(result)
