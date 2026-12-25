"""Command line."""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from . import __version__
from .bench import load_cases, markdown, run_cases
from .config import DEFAULT_PATH, OVERLAY_ENV, Config, ConfigError, load_config
from .engine import Engine, EngineError
from .gateway import Gateway
from .github import GitHub, GitHubError, Trigger, publish, resolve
from .history import collect, load, missed_by_all, statistics, table
from .models import PullRequest, ReviewResult
from .pipeline import review, reviewable_files
from .repo import Repo, RepoError
from .report import render, without_diagrams

log = logging.getLogger("wisdom")


def _github(args: argparse.Namespace, token: str = "") -> GitHub:
    token = token or os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise ConfigError("GITHUB_TOKEN is not set")
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    github = GitHub(args.github_repo, token, api)
    if args.app_slug:
        github.trust_app(args.app_slug)
    return github


def _check_app(args: argparse.Namespace) -> None:
    """Refuse a half-configured app now, not after paying for a review it cannot post."""
    settings = {
        "app-client-id": args.app_client_id,
        "app-slug": args.app_slug,
        # The workflow says only whether this is set. The key itself never reaches this job's steps.
        "WISDOM_APP_PRIVATE_KEY": os.environ.get("WISDOM_APP_PRIVATE_KEY"),
    }
    missing = [name for name, value in settings.items() if not value]
    if missing and len(missing) < len(settings):
        raise ConfigError(f"the GitHub App is only partly set up; missing: {', '.join(missing)}")


def _overlay() -> str:
    return os.environ.get(OVERLAY_ENV, "")


def _config(args: argparse.Namespace) -> Config:
    path = args.config or args.repo / DEFAULT_PATH
    return load_config(path, required=bool(args.config), overlay=_overlay())


def _commit(repo: Path, ref: str) -> str:
    command = [
        "git",
        "-C",
        str(repo),
        "rev-parse",
        "--verify",
        "--end-of-options",
        f"{ref}^{{commit}}",
    ]
    done = subprocess.run(  # noqa: S603 - fixed command, ref cannot be an option
        command, capture_output=True, text=True, check=False
    )
    if done.returncode:
        raise RepoError(f"unknown commit '{ref}'")
    return done.stdout.strip()


def _pull_request(args: argparse.Namespace) -> PullRequest:
    if args.pr_file:
        return PullRequest.model_validate_json(args.pr_file.read_bytes())
    if not args.base:
        raise ConfigError("give --base (and optionally --head), or --pr-file")
    return PullRequest(
        repo="local",
        number=0,
        base_sha=_commit(args.repo, args.base),
        head_sha=_commit(args.repo, args.head),
    )


def cmd_resolve(args: argparse.Namespace) -> int:
    """Find the commits to review, or say why there is nothing to do."""
    trigger = Trigger(args.event, args.actor, args.action, args.preflight)
    pr, reason = resolve(_github(args), args.pr, trigger, args.config_path, _overlay())
    if pr:
        _check_app(args)
        args.out.write_text(pr.model_dump_json(indent=2), encoding="utf-8")
        log.info("reviewing #%d at %s against %s", pr.number, pr.head_sha, pr.base_sha)
    else:
        log.info("not reviewing: %s", reason)
        if path := os.environ.get("GITHUB_STEP_SUMMARY"):
            Path(path).write_text(f"Wisdom did not review this: {reason}.\n", encoding="utf-8")
    outputs = {"proceed": str(bool(pr)).lower()}
    if pr:
        outputs |= {"base": pr.base_sha, "head": pr.head_sha}
        outputs["trusted-base"] = str(pr.on_default_branch).lower()
    if path := os.environ.get("GITHUB_OUTPUT"):
        with Path(path).open("a", encoding="utf-8") as handle:
            handle.writelines(f"{k}={v}\n" for k, v in outputs.items())
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    """Validate the setup and show what would be reviewed, without calling a model."""
    config = _config(args)
    engine = Engine.load(args.engine)
    pr = _pull_request(args)
    repo = Repo(args.repo, pr.base_sha, pr.head_sha)
    reviewed, excluded, hidden = reviewable_files(engine, repo, config)
    keys = sorted(
        {config.provider(r.provider).api_key_env for r in (*config.panel, config.adjudicator)}
    )
    print(
        f"wisdom: OpenCodeReview {engine.version}, commits {pr.base_sha[:12]}..{pr.head_sha[:12]}"
    )
    for ref in config.panel:
        print(f"wisdom: reviewer {ref.name}: {ref.model} via {ref.provider}")
    print(f"wisdom: adjudicator: {config.adjudicator.model} via {config.adjudicator.provider}")
    print(f"wisdom: spending cap ${config.limits.max_usd:.2f}")
    for key in keys:
        print(f"wisdom: {key} is {'set' if os.environ.get(key) else 'NOT set'}")
    print(f"wisdom: {len(reviewed)} file(s) to review, {len(excluded)} excluded")
    if hidden:
        print(f"wisdom: {len(hidden)} too large or unreadable, so the review would be incomplete")
    for path in reviewed:
        print(f"wisdom:   {json.dumps(path)}")
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    """Review a pull request or a local range and write the result."""
    config = _config(args)
    engine = Engine.load(args.engine)
    pr = _pull_request(args)
    repo = Repo(args.repo, pr.base_sha, pr.head_sha)
    with Gateway(config) as gateway:
        # Keys now live only in the gateway: nothing started later can inherit them.
        for name in gateway.keys:
            os.environ.pop(name, None)
        result = review(repo, config, engine, gateway, pr)
        text = gateway.redact(result.model_dump_json(indent=2))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    shown = result if config.publish.diagrams else without_diagrams(result)
    markdown = render(shown, show_reviewers=config.publish.show_reviewers)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        Path(path).write_text(gateway.redact(markdown), encoding="utf-8")
    else:
        print(gateway.redact(markdown))
    log.info("%s, $%.4f, written to %s", result.verdict, result.total.cost_usd, args.out)
    if not result.complete and result.files_reviewed:
        log.warning("incomplete: %s", "; ".join(result.incomplete_reasons))
        return 0 if args.allow_incomplete else 3
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    """Publish a result, after checking it belongs to this pull request."""
    result = ReviewResult.model_validate_json(args.result.read_bytes())
    expected = (args.github_repo.lower(), args.pr, args.head)
    if (result.pr.repo.lower(), result.pr.number, result.pr.head_sha) != expected:
        raise ConfigError("the result belongs to a different pull request or commit")
    # The configuration is read with the job's token, so an app needs no access to the code.
    config = _github(args).config_at(args.base, args.config_path, _overlay())
    if config.sha256() != result.config_sha256:
        # Re-running only this job picks up an edited variable, which would change the verdict.
        raise ConfigError(
            f"{OVERLAY_ENV} has changed since the review; restore it or start a new review"
        )
    trusted = args.trusted_base == "true"
    writer = _github(args, os.environ.get("WISDOM_APP_TOKEN", ""))
    url = publish(writer, result, config, trusted_base=trusted)
    if url:
        log.info("published %s", url)
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    """Download results and reactions."""
    log.info("%d new result(s)", collect(_github(args), args.dir))
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    """Print reviewer statistics."""
    results, feedback = load(args.dir)
    stats = statistics(results, feedback)
    if args.json:
        print(json.dumps([s.model_dump() for s in stats], indent=2))
    else:
        print(table(stats, missed_by_all(results)))
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    """Score the models on planted bugs. Says what it could cost, and stops there without --yes."""
    path = args.config or Path(DEFAULT_PATH)
    config = load_config(path, required=bool(args.config), overlay=_overlay())
    cases = load_cases(args.cases, args.case)
    engine = Engine.load(args.engine)
    each = config.limits.max_usd
    if not args.max_usd >= each:
        raise ConfigError(f"--max-usd must cover at least one review, capped at ${each:.2f}")
    out = args.out or Path(f"wisdom-out/bench-{datetime.now(UTC):%Y%m%d-%H%M%S}")
    if out.exists():
        raise ConfigError(f"{out} already exists")
    most = min(args.max_usd, each * len(cases))
    print(f"wisdom: {len(cases)} review(s) by {len(config.panel)} reviewers and the adjudicator")
    print(
        f"wisdom: this can cost up to ${most:.2f}, at most ${each:.2f} for each review", flush=True
    )
    if most < each * len(cases):
        print("wisdom: a review starts only if its whole cap still fits, so some may not run")
    if not args.yes:
        print("wisdom: nothing was run; add --yes to spend that")
        return 0
    report = run_cases(cases, config, engine, most, out)
    print(markdown(report))
    log.info("written to %s", out)
    return 3 if report.not_run or any(c.incomplete_reasons for c in report.cases) else 0


def _bench_arguments(p: argparse.ArgumentParser, engine: Path) -> None:
    p.add_argument("--cases", type=Path, default=Path("benchmarks"), help="directory of cases")
    p.add_argument("--case", action="append", default=[], help="run only this case; repeatable")
    p.add_argument("--config", type=Path, help=f"default: {DEFAULT_PATH} here, or the defaults")
    p.add_argument("--engine", type=Path, default=engine)
    p.add_argument("--max-usd", type=float, default=20.0, help="cap on the whole run (default: 20)")
    p.add_argument("--yes", action="store_true", help="really call the models and spend money")
    p.add_argument("--out", type=Path, help="a new directory; default: wisdom-out/bench-<time>")
    p.set_defaults(run=cmd_bench)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wisdom", description="Many minds. One considered verdict."
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    local = argparse.ArgumentParser(add_help=False)
    local.add_argument("--repo", type=Path, default=Path(), help="git repository to review")
    local.add_argument("--base", help="commit or branch to compare against")
    local.add_argument("--head", default="HEAD")
    local.add_argument(
        "--pr-file", type=Path, help="output of `wisdom resolve`, instead of --base/--head"
    )
    local.add_argument("--config", type=Path, help=f"default: {DEFAULT_PATH} in the working tree")
    engine = os.environ.get("WISDOM_ENGINE_DIR", "engine")
    local.add_argument(
        "--engine", type=Path, default=Path(engine), help="directory with the pinned engine"
    )

    remote = argparse.ArgumentParser(add_help=False)
    remote.add_argument("--github-repo", required=True, metavar="OWNER/NAME")
    remote.add_argument("--app-slug", default="", help="the GitHub App Wisdom posts as, if any")

    p = commands.add_parser("review", parents=[local], help="run the panel and the adjudicator")
    p.add_argument("--out", type=Path, default=Path("wisdom-out/result.json"))
    p.add_argument(
        "--allow-incomplete", action="store_true", help="exit 0 even if the review is incomplete"
    )
    p.set_defaults(run=cmd_review)

    p = commands.add_parser(
        "check", parents=[local], help="validate the setup without calling a model"
    )
    p.set_defaults(run=cmd_check)

    p = commands.add_parser("resolve", parents=[remote], help="find the commits of a pull request")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--event", default="workflow_dispatch")
    p.add_argument("--action", default="", help="the pull_request event's action")
    p.add_argument("--actor", default="")
    p.add_argument("--config-path", default=DEFAULT_PATH)
    p.add_argument("--app-client-id", default="")
    p.add_argument("--preflight", action="store_true", help="ignore the review.when setting")
    p.add_argument("--out", type=Path, default=Path("pr.json"))
    p.set_defaults(run=cmd_resolve)

    p = commands.add_parser(
        "publish", parents=[remote], help="publish a result as one GitHub review"
    )
    p.add_argument("--result", type=Path, required=True)
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--head", required=True, help="the commit that was reviewed")
    p.add_argument("--base", required=True, help="the commit to read the configuration from")
    p.add_argument(
        "--trusted-base", choices=("true", "false"), default="false",
        help="whether the pull request was reviewed against the default branch; needed to approve",
    )  # fmt: skip
    p.add_argument("--config-path", default=DEFAULT_PATH)
    p.set_defaults(run=cmd_publish)

    p = commands.add_parser("collect", parents=[remote], help="download results and reactions")
    p.add_argument("--dir", type=Path, default=Path("history"))
    p.set_defaults(run=cmd_collect)

    p = commands.add_parser("stats", help="compare reviewers across collected results")
    p.add_argument("--dir", type=Path, default=Path("history"))
    p.add_argument("--json", action="store_true")
    p.set_defaults(run=cmd_stats)

    p = commands.add_parser("bench", help="score the models on planted bugs; needs --yes to spend")
    _bench_arguments(p, Path(engine))
    return parser


def main() -> None:
    """Entry point."""
    logging.basicConfig(level=logging.INFO, format="wisdom: %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    args = _parser().parse_args()
    try:
        sys.exit(args.run(args))
    except (ConfigError, EngineError, RepoError, GitHubError, ValidationError, OSError) as exc:
        text = (
            f"invalid data ({exc.error_count()} problems)"
            if isinstance(exc, ValidationError)
            else str(exc)
        )
        print(f"wisdom: error: {text}", file=sys.stderr)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            # Shown on the run's summary page. Escaped so that the text cannot start a new command.
            escaped = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::error title=Wisdom::{escaped}")
        sys.exit(2)
