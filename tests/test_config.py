import pytest

from wisdom.config import Config, ConfigError, load_config, parse_config


def test_defaults_have_three_reviewers_from_different_companies():
    config = Config()
    vendors = {r.model.split("/")[0] for r in config.panel}
    assert vendors == {"openai", "google", "deepseek"}
    assert config.adjudicator.model not in {r.model for r in config.panel}
    assert config.publish.approve is False


def test_missing_file_uses_defaults_unless_required(tmp_path):
    assert load_config(tmp_path / "none.toml") == Config()
    with pytest.raises(ConfigError):
        load_config(tmp_path / "none.toml", required=True)


def test_reviewers_can_be_disabled_individually():
    config = parse_config("""
[[reviewers]]
name = "A"
model = "a/a"
[[reviewers]]
name = "B"
model = "b/b"
enabled = false
[[reviewers]]
name = "C"
model = "c/c"
""")
    assert [r.name for r in config.panel] == ["A", "C"]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[limits]\nmax_usdd = 1", "max_usdd"),
        ("not toml", "invalid TOML"),
        ("[limits]\nmin_reviewers = 7", "min_reviewers"),
        ('[adjudicator]\nprovider = "nope"', "unknown provider"),
        ('[[reviewers]]\nname="A"\nmodel="a"\n[[reviewers]]\nname="a"\nmodel="b"', "unique"),
        (
            '[[reviewers]]\nname="adjudicator"\nmodel="a"\n[[reviewers]]\nname="b"\nmodel="b"',
            "reserved",
        ),
        ('[providers.x]\nbase_url="http://evil.example"\napi_key_env="X_API_KEY"', "https"),
        (
            '[providers.x]\nbase_url="http://127.0.0.1:80@evil.example/v1"\napi_key_env="X_API_KEY"',
            "user name",
        ),
        ('[providers.x]\nbase_url="http://127.0.0.10:80"\napi_key_env="X_API_KEY"', "https"),
        ('[providers.x]\nbase_url="https://"\napi_key_env="X_API_KEY"', "https"),
        ('[providers.x]\nbase_url="https://x.example"\napi_key_env="GITHUB_TOKEN"', "api_key_env"),
        ('[review]\nexclude = ["**/*.{ts,js}"]', "list each pattern separately"),
        ('[review]\nexclude = ["gen/"]', r"write 'gen/\*\*'"),
        ("[limits]\nmax_usd = inf", "max_usd"),
        ("[limits]\nreviewer_timeout_minutes = inf", "reviewer_timeout_minutes"),
        ("[adjudicator]\ninput_price = inf", "input_price"),
        ("[adjudicator]\nmax_usd = nan", "max_usd"),
        (
            '[providers.x]\nbase_url="https://x.example"\napi_key_env="X_API_KEY"\n'
            '[adjudicator]\nprovider="x"\nmodel="m"',
            "input_price",
        ),
    ],
)
def test_bad_configuration_is_refused(text, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(text)


def test_direct_provider_with_prices():
    config = parse_config("""
[providers.deepseek]
base_url = "https://api.deepseek.com/"
api_key_env = "DEEPSEEK_API_KEY"
[adjudicator]
provider = "deepseek"
model = "m"
input_price = 0.1
output_price = 0.2
""")
    assert config.provider("deepseek").base_url == "https://api.deepseek.com"
    assert config.provider("openrouter").pricing == "openrouter"


FILE = """
[limits]
max_usd = 3
min_reviewers = 1
[[reviewers]]
name = "A"
model = "a/a"
[[reviewers]]
name = "B"
model = "b/b"
[adjudicator]
model = "judge/old"
batch_size = 3
input_price = 0.1
output_price = 0.2
"""


def test_the_overlay_merges_tables_and_replaces_lists():
    config = parse_config(FILE, '[limits]\nmax_usd = 1\n[[reviewers]]\nname = "C"\nmodel = "c/c"')
    assert (config.limits.max_usd, config.limits.min_reviewers) == (1, 1)
    assert [r.name for r in config.reviewers] == ["C"]
    assert config.adjudicator.model == "judge/old"


@pytest.mark.parametrize("empty", ["", " \n", "# nothing"])
def test_an_empty_overlay_changes_nothing(empty):
    assert parse_config(FILE, empty) == parse_config(FILE)


def test_a_new_model_does_not_keep_the_old_models_prices():
    adjudicator = parse_config(FILE, '[adjudicator]\nmodel = "judge/new"').adjudicator
    assert (adjudicator.model, adjudicator.batch_size) == ("judge/new", 3)
    assert (adjudicator.input_price, adjudicator.output_price) == (None, None)
    assert parse_config(FILE, "[adjudicator]\nbatch_size = 4").adjudicator.input_price == 0.1


@pytest.mark.parametrize(
    ("overlay", "message"),
    [
        ("[limits", "WISDOM_CONFIG: invalid TOML"),
        ("[limits]\nmax_usdd = 1", "max_usdd.*WISDOM_CONFIG"),
        ('limits = "none"', "limits.*WISDOM_CONFIG"),
        ('[providers.openrouter]\nbase_url = "http://evil.example"', "https"),
        ('[providers.openrouter]\nbase_url="https://x.example"\napi_key_env="GH_TOKEN"', "api_key"),
    ],
)
def test_a_bad_overlay_is_refused(overlay, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(FILE, overlay)


def test_the_overlay_applies_without_a_file(tmp_path):
    config = load_config(tmp_path / "none.toml", overlay="[limits]\nmax_usd = 2")
    assert config.limits.max_usd == 2
