"""Configuration, from the base commit and the owner's overlay. Never from the pull request."""

import hashlib
import tomllib
from typing import TYPE_CHECKING, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .models import Severity

if TYPE_CHECKING:
    from pathlib import Path

DEFAULT_PATH = ".github/wisdom.toml"
# Settings from outside the repository, laid over the file. In GitHub Actions, a variable.
OVERLAY_ENV = "WISDOM_CONFIG"


class ConfigError(Exception):
    """The configuration is invalid."""


class Section(BaseModel):
    """Base for configuration tables; unknown keys are errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Provider(Section):
    """An endpoint speaking the OpenAI chat-completions protocol."""

    base_url: str
    # The suffix rule stops a configuration from sending an unrelated variable, such as a GitHub token.
    api_key_env: str = Field(pattern=r"^[A-Z][A-Z0-9_]*_API_KEY$")
    pricing: Literal["openrouter", "config"] = "config"
    extra_body: dict[str, Any] = Field(default_factory=dict)

    @field_validator("base_url")
    @classmethod
    def _https(cls, value: str) -> str:
        url = urlsplit(value)
        if "@" in url.netloc:  # what looks like the host may be a user name
            raise ValueError("base_url must not contain a user name")
        local = url.scheme == "http" and url.hostname == "127.0.0.1"
        if not url.hostname or not (url.scheme == "https" or local):
            raise ValueError("base_url must use https")
        return value.rstrip("/")


class ModelRef(Section):
    """A model at a provider."""

    provider: str = "openrouter"
    model: str = Field(min_length=1)
    max_usd: float | None = Field(default=None, gt=0)
    extra_body: dict[str, Any] = Field(default_factory=dict)
    # USD per million tokens. Required when the provider does not publish prices.
    input_price: float | None = Field(default=None, ge=0)
    output_price: float | None = Field(default=None, ge=0)


class Reviewer(ModelRef):
    """One member of the panel."""

    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}$")
    enabled: bool = True


class Adjudicator(ModelRef):
    """The adjudicator's model and limits."""

    model: str = "anthropic/claude-opus-5.6"
    batch_size: int = Field(default=8, ge=1, le=30)
    max_steps: int = Field(default=30, ge=3, le=100)
    timeout_minutes: float = Field(default=20, gt=0)


class Engine(Section):
    """How OpenCodeReview runs."""

    effort: Literal["low", "medium", "high"] = "low"
    filter: bool = True
    concurrency: int = Field(default=4, ge=1, le=32)
    language: str = "English"


class Limits(Section):
    """Spending, time and call limits."""

    max_usd: float = Field(default=5.0, gt=0)
    adjudication_share: float = Field(default=0.4, gt=0, lt=1)
    parallel_reviewers: int = Field(default=6, ge=1)
    min_reviewers: int = Field(default=2, ge=1)
    reviewer_timeout_minutes: float = Field(default=20, gt=0)
    reviewer_attempts: int = Field(default=2, ge=1, le=5)
    request_timeout_seconds: int = Field(default=300, ge=5)
    request_retries: int = Field(default=2, ge=0, le=10)
    max_calls_per_reviewer: int = Field(default=300, ge=1)


class Review(Section):
    """What is reviewed, and when."""

    # Pull request events only: the owner's comment or "Run workflow" button always works.
    when: Literal["every_push", "first", "manual"] = "manual"
    exclude: list[str] = Field(default_factory=list)
    include_pr_description: bool = True

    @field_validator("exclude")
    @classmethod
    def _patterns(cls, value: list[str]) -> list[str]:
        """OpenCodeReview splits on every comma, and matches files, so these would exclude nothing."""
        for pattern in value:
            if "," in pattern:
                raise ValueError(f"'{pattern}' has a comma; list each pattern separately")
            if pattern.endswith("/"):
                raise ValueError(f"'{pattern}' matches no file; write '{pattern}**'")
        return value


class Publish(Section):
    """What may be published."""

    request_changes: bool = True
    request_changes_at: Severity = Severity.high
    # Off by default: a bot approval can satisfy a branch protection rule meant for people.
    approve: bool = False
    show_reviewers: bool = True
    diagrams: bool = True


OPENROUTER = Provider(
    base_url="https://openrouter.ai/api/v1", api_key_env="OPENROUTER_API_KEY", pricing="openrouter"
)

DEFAULT_REVIEWERS = [
    Reviewer(name="OpenAI", model="openai/gpt-6.2-sol"),
    Reviewer(name="Gemini", model="google/gemini-helium"),
    Reviewer(name="DeepSeek", model="deepseek/deepseek-v4.1-flash-1214"),
]


class Config(Section):
    """The whole configuration."""

    providers: dict[str, Provider] = Field(default_factory=dict)
    reviewers: list[Reviewer] = Field(default_factory=lambda: list(DEFAULT_REVIEWERS))
    adjudicator: Adjudicator = Field(default_factory=Adjudicator)
    engine: Engine = Field(default_factory=Engine)
    limits: Limits = Field(default_factory=Limits)
    review: Review = Field(default_factory=Review)
    publish: Publish = Field(default_factory=Publish)

    @model_validator(mode="after")
    def _check(self) -> Self:
        names = [r.name.lower() for r in self.reviewers]
        if len(names) != len(set(names)):
            raise ValueError("reviewer names must be unique")
        if "adjudicator" in names:
            raise ValueError("'adjudicator' is reserved")
        if len(self.panel) < self.limits.min_reviewers:
            raise ValueError(
                f"{len(self.panel)} reviewer(s) enabled but limits.min_reviewers is {self.limits.min_reviewers}"
            )
        for ref in (*self.panel, self.adjudicator):
            provider = self.provider(ref.provider)
            if provider.pricing == "config" and (
                ref.input_price is None or ref.output_price is None
            ):
                raise ValueError(
                    f"{ref.model}: provider '{ref.provider}' publishes no prices, so input_price and "
                    "output_price are required; without them the spending cap cannot be enforced"
                )
        return self

    @property
    def panel(self) -> list[Reviewer]:
        return [r for r in self.reviewers if r.enabled]

    def provider(self, name: str) -> Provider:
        if name in self.providers:
            return self.providers[name]
        if name == "openrouter":
            return OPENROUTER
        raise ValueError(f"unknown provider '{name}'")

    def sha256(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Tables merge key by key; anything else, lists included, is replaced."""
    merged = dict(base)
    if {"model", "provider"} & over.keys():
        # Prices describe one model. Keeping them for another would break the spending cap.
        merged = {k: v for k, v in base.items() if k not in ("input_price", "output_price")}
    for key, value in over.items():
        old = merged.get(key)
        if isinstance(old, dict) and isinstance(value, dict):
            merged[key] = _merge(old, value)
        else:
            merged[key] = value
    return merged


def _toml(text: str, source: str = "") -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{source}invalid TOML: {exc}") from exc


def parse_config(text: str, overlay: str = "") -> Config:
    """Parse TOML text, lay the overlay over it and validate the result."""
    data = _merge(_toml(text), _toml(overlay, f"{OVERLAY_ENV}: "))
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        lines = [f"{'.'.join(map(str, e['loc'])) or 'config'}: {e['msg']}" for e in exc.errors()]
        source = f" (from the configuration file and {OVERLAY_ENV})" if overlay.strip() else ""
        raise ConfigError("; ".join(lines) + source) from exc


def load_config(path: Path, *, required: bool = False, overlay: str = "") -> Config:
    """Load a file, or the defaults if it does not exist, and apply the overlay."""
    if path.is_file():
        return parse_config(path.read_text(encoding="utf-8"), overlay)
    if required:
        raise ConfigError(f"{path} not found")
    return parse_config("", overlay)
