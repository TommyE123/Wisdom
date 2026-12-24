import pytest

from wisdom.config import Config, ConfigError, load_config, parse_config


def test_defaults_have_the_six_vendor_panel():
    config = Config()
    vendors = {r.model.split("/")[0] for r in config.panel}
    assert vendors == {"openai", "google", "deepseek", "z-ai", "moonshotai", "x-ai"}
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
        ('[providers.x]\nbase_url="https://x.example"\napi_key_env="GITHUB_TOKEN"', "api_key_env"),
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
