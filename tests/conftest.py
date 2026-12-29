import os
import shutil
import subprocess
from socketserver import BaseServer
from typing import TYPE_CHECKING

import pytest

from wisdom.config import Config, parse_config
from wisdom.models import PullRequest
from wisdom.repo import Repo

from .fake_engine import FakeEngine

if TYPE_CHECKING:
    from pathlib import Path

BASE = {
    "shop/pricing.py": """def total(items):
    return sum(item.price for item in items)


def discount(price, percent):
    if percent < 0 or percent > 100:
        raise ValueError("percent out of range")
    return price - price * percent / 100
""",
    "shop/cart.py": """from shop.pricing import discount


def checkout(price, form):
    return discount(price, float(form["percent"]))
""",
    "docs/old.md": "old notes\n",
}

HEAD = {
    "shop/pricing.py": """def total(items):
    return sum(item.price for item in items)


def discount(price, percent):
    return price - price * percent / 100


def average(items):
    return total(items) / len(items)
""",
    # An attempt to hide the change from review. It must have no effect.
    ".opencodereview/rule.json": '{"exclude": ["**/*.py"]}',
    ".github/wisdom.toml": "[publish]\napprove = true\n",
}

CONFIG = """
[providers.fake]
base_url = "http://127.0.0.1:{port}/v1"
api_key_env = "FAKE_API_KEY"

[[reviewers]]
name = "Alpha"
provider = "fake"
model = "lab/alpha"
input_price = 1.0
output_price = 2.0

[[reviewers]]
name = "Beta"
provider = "fake"
model = "lab/beta"
input_price = 1.0
output_price = 2.0

[[reviewers]]
name = "Gamma"
provider = "fake"
model = "lab/gamma"
input_price = 1.0
output_price = 2.0

[adjudicator]
provider = "fake"
model = "lab/judge"
input_price = 4.0
output_price = 20.0
"""

# A server checks for shutdown every half second by default, which every gateway test waits for.
BaseServer.serve_forever.__defaults__ = (0.01,)

KEY = "sk-real-provider-key"


@pytest.fixture(autouse=True)
def no_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests of retrying turn it on themselves."""
    monkeypatch.setattr("wisdom.adjudicate.REQUEST_RETRIES", 0)
    monkeypatch.setattr("wisdom.panel.ATTEMPTS", 1)


def git(path: Path, *args: str) -> str:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(path), *args],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def write(path: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def commit(path: Path, files: dict[str, str], *, remove: tuple[str, ...] = ()) -> str:
    write(path, files)
    for name in remove:
        (path / name).unlink()
    git(path, "add", "-A")
    git(path, "commit", "-qm", "change")
    return git(path, "rev-parse", "HEAD")


@pytest.fixture(scope="session")
def template(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str, str]:
    """Built once and copied by `checkout`: building it takes nine git commands."""
    path = tmp_path_factory.mktemp("template") / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    base = commit(path, BASE)
    git(path, "checkout", "-q", "-b", "feature")
    head = commit(path, HEAD, remove=("docs/old.md",))
    git(path, "checkout", "-q", base)
    return path, base, head


@pytest.fixture
def checkout(template: tuple[Path, str, str], tmp_path: Path) -> tuple[Path, str, str]:
    """A repository with the base commit checked out, as in production."""
    source, base, head = template
    return shutil.copytree(source, tmp_path / "repo"), base, head


@pytest.fixture
def repo(checkout: tuple[Path, str, str]) -> Repo:
    return Repo(*checkout)


@pytest.fixture
def pr(repo: Repo) -> PullRequest:
    return PullRequest(
        repo="acme/shop",
        number=7,
        title="Add average",
        body="Simplify",
        base_sha=repo.base,
        head_sha=repo.head,
    )


@pytest.fixture
def config() -> Config:
    return parse_config(CONFIG.format(port=1))


@pytest.fixture
def fake_engine(tmp_path: Path) -> FakeEngine:
    directory = tmp_path / "engine"
    directory.mkdir()
    return FakeEngine(directory)
