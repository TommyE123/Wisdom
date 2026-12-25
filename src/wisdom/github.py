"""GitHub access: resolving pull requests and publishing one review."""

from __future__ import annotations

import logging
import re
import time
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import quote

import httpx

from .config import DEFAULT_PATH, Config, ConfigError, parse_config
from .models import PullRequest, ReviewResult, Verdict
from .pipeline import decide, gaps
from .report import (
    REVIEW_MARK,
    inline_comment,
    is_inline,
    marked_fingerprint,
    render,
    run_id,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

log = logging.getLogger("wisdom")
PAGE = 100
BOT = "github-actions[bot]"
type Attempt = tuple[Verdict, set[str], list[dict[str, Any]]]
_SLUG = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")
_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$")


class GitHubError(Exception):
    """A GitHub request failed."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class GitHub:
    """A small REST client for one repository."""

    def __init__(
        self,
        repo: str,
        token: str,
        api: str = "https://api.github.com",
        client: httpx.Client | None = None,
    ) -> None:
        if not _REPO.match(repo):
            raise GitHubError(f"invalid repository '{repo}'")
        self.repo = repo
        # Accounts whose reviews and comments count as Wisdom's own. Anyone can copy a marker.
        self.accounts = {BOT}
        self.client = client or httpx.Client()
        self.client.base_url = httpx.URL(api)
        self.client.timeout = httpx.Timeout(30)
        self.client.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
        )

    def trust_app(self, slug: str) -> None:
        """Also count the owner's app. The default account stays, for reviews from before the app."""
        if not _SLUG.fullmatch(slug):
            raise ConfigError("app-slug must be the last part of https://github.com/apps/...")
        self.accounts = {BOT, f"{slug}[bot]"}

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Reads are retried. Writes are not, because a lost reply does not mean a lost write."""
        url = f"/repos/{self.repo}/{path}"
        error = GitHubError("no request was made")
        for attempt in range(3 if method == "GET" else 1):
            if attempt:
                time.sleep(2**attempt)
            try:
                reply = self.client.request(method, url, **kwargs)
            except httpx.HTTPError as exc:
                error = GitHubError(f"{method} {path}: {type(exc).__name__}")
                continue
            if reply.is_success or reply.is_redirect:
                return reply
            try:
                message = str(reply.json().get("message", ""))[:200]
            except (ValueError, AttributeError):
                message = ""
            error = GitHubError(
                f"{method} {path}: HTTP {reply.status_code} {message}".strip(), reply.status_code
            )
            if not reply.is_server_error and reply.status_code != HTTPStatus.TOO_MANY_REQUESTS:
                break
        raise error

    def pages(self, path: str, key: str | None = None) -> Iterator[dict[str, Any]]:
        for page in range(1, 101):
            data = self.request("GET", path, params={"per_page": PAGE, "page": page}).json()
            items = data[key] if key else data
            yield from items
            if len(items) < PAGE:
                return

    def pull(self, number: int) -> dict[str, Any]:
        data: dict[str, Any] = self.request("GET", f"pulls/{number}").json()
        return data

    def can_write(self, user: str) -> bool:
        if not re.fullmatch(r"[A-Za-z0-9-]+(\[bot\])?", user):
            return False
        try:
            data = self.request("GET", f"collaborators/{user}/permission").json()
        except GitHubError:
            return False
        return data.get("permission") in ("admin", "write")

    def config_at(self, sha: str, path: str = DEFAULT_PATH, overlay: str = "") -> Config:
        try:
            reply = self.request(
                "GET",
                f"contents/{path}",
                params={"ref": sha},
                headers={"Accept": "application/vnd.github.raw+json"},
            )
        except GitHubError as exc:
            if exc.status == HTTPStatus.NOT_FOUND:
                if path != DEFAULT_PATH:
                    raise ConfigError(f"{path} not found at {sha[:12]}") from exc
                return parse_config("", overlay)
            raise
        return parse_config(reply.text, overlay)

    def on_default_branch(self, number: int, sha: str) -> bool:
        """Whether a commit is in the default branch's history. Unknown counts as no.

        Whoever opens a pull request picks its base, so they could pick a branch of their own with
        lenient settings, and then change the base once Wisdom has approved.
        """
        try:
            branch = quote(self.pull(number)["base"]["repo"]["default_branch"], safe="")
            status = self.request("GET", f"compare/{branch}...{sha}").json()["status"]
        except (GitHubError, ValueError, KeyError, TypeError) as exc:
            log.warning("could not compare the base with the default branch: %s", exc)
            return False
        return status in ("identical", "behind")


class Trigger(NamedTuple):
    """The GitHub event that started the workflow."""

    event: str
    actor: str = ""
    action: str = ""
    preflight: bool = False


def _skip_automatic(github: GitHub, number: int, action: str, config: Config) -> str:
    """Why this pull request event should not start a paid review; empty if it should."""
    when = config.review.when
    if when == "manual":
        return "reviews run only when asked (review.when is 'manual')"
    if when == "first":
        # Not `synchronize`: a push while the first review runs would cancel it and pay again.
        if action not in ("opened", "reopened", "ready_for_review"):
            return "only the first version is reviewed automatically (review.when is 'first')"
        if _own_reviews(github, number):
            return "Wisdom has already reviewed this pull request (review.when is 'first')"
    return ""


def resolve(
    github: GitHub,
    number: int,
    trigger: Trigger,
    config_path: str = DEFAULT_PATH,
    overlay: str = "",
) -> tuple[PullRequest | None, str]:
    """The commits to review, or the reason not to."""
    event = trigger.event
    if event not in ("pull_request", "workflow_dispatch", "issue_comment"):
        return None, f"Wisdom does not run on '{event}' events"
    data = github.pull(number)
    if data["state"] != "open":
        return None, "the pull request is not open"
    head_repo = (data["head"].get("repo") or {}).get("full_name")
    if event == "pull_request" and head_repo != data["base"]["repo"]["full_name"]:
        return None, "pull requests from forks are reviewed only when a maintainer asks"
    if event == "issue_comment" and not github.can_write(trigger.actor):
        return None, "only people with write access can request a review"
    if not trigger.preflight:
        # An unreadable configuration raises, so it never leads to a review nobody wanted.
        config = github.config_at(data["base"]["sha"], config_path, overlay)
        if event == "pull_request" and (
            reason := _skip_automatic(github, number, trigger.action, config)
        ):
            return None, reason
    return (
        PullRequest(
            repo=github.repo,
            number=number,
            title=data.get("title") or "",
            body=data.get("body") or "",
            base_sha=data["base"]["sha"],
            head_sha=data["head"]["sha"],
        ),
        "",
    )


def _own_reviews(github: GitHub, number: int) -> list[dict[str, Any]]:
    """Reviews Wisdom posted. Markers count only from our accounts: anyone can type one."""
    return [
        r
        for r in github.pages(f"pulls/{number}/reviews")
        if (r.get("user") or {}).get("login") in github.accounts
        and REVIEW_MARK in (r.get("body") or "")
    ]


def _open_comments(github: GitHub, number: int) -> dict[str, str]:
    """Fingerprint to URL of our comments that still sit on the current diff."""
    return {
        mark: str(c["html_url"])
        for c in github.pages(f"pulls/{number}/comments")
        if (c.get("user") or {}).get("login") in github.accounts
        and c.get("line") is not None  # null once GitHub considers the comment outdated
        and (mark := marked_fingerprint(c.get("body") or ""))
    }


def publish(
    github: GitHub, result: ReviewResult, config: Config, *, trusted_base: bool = True
) -> str:
    """Publish one review and return its URL. Safe to run again for the same result.

    `trusted_base` says whether the settings came from the default branch's history. If not, the
    review never approves, and never lifts an earlier request for changes.
    """
    number, policy = result.pr.number, config.publish
    if not result.files_reviewed:
        log.info("nothing was reviewed; not publishing")
        return ""
    identifier = f"{REVIEW_MARK}{run_id(result)} -->"
    own = _own_reviews(github, number)
    for previous in own:
        # Ours comes last; anything earlier is text we quoted, such as a file name.
        if previous["body"].rstrip().endswith(identifier):
            log.info("this result is already published")
            return str(previous["html_url"])

    # Recomputed here, so an edited artifact cannot turn findings or gaps into an approval.
    missing = gaps(result.reviewers, result.adjudication, config)
    complete = result.complete and not missing
    verdict = decide(result.findings, complete, policy)
    result = result.model_copy(
        update={
            "verdict": verdict,
            "complete": complete,
            "incomplete_reasons": result.incomplete_reasons or missing,
        }
    )
    event, notes = verdict, []
    current = github.pull(number)
    stale = current["head"]["sha"] != result.pr.head_sha
    if stale:
        notes.append(f"The branch has moved on; this review covers {result.pr.head_sha[:12]}.")
    allowed = {Verdict.approve: policy.approve, Verdict.request_changes: policy.request_changes}
    if stale or not allowed.get(verdict, True):
        event = Verdict.comment
    elif verdict is Verdict.approve and not trusted_base:
        event = Verdict.comment
        notes.append("Wisdom approves only pull requests based on the default branch.")

    open_comments = _open_comments(github, number)
    seen = set(open_comments)
    comments, inline = [], set()
    for finding in result.findings:
        if is_inline(finding) and finding.fingerprint not in seen:
            seen.add(finding.fingerprint)
            inline.add(finding.id)
            comments.append(inline_comment(finding, policy.show_reviewers))

    def post(event: Verdict, inline: set[str], comments: list[dict[str, Any]]) -> dict[str, Any]:
        body = render(
            result, show_reviewers=policy.show_reviewers, inline=inline,
            already_open=open_comments, notes=notes,
        )  # fmt: skip
        payload = {
            "commit_id": result.pr.head_sha,
            "event": event.value,
            "body": body,
            "comments": comments,
        }
        data: dict[str, Any] = github.request(
            "POST", f"pulls/{number}/reviews", json=payload
        ).json()
        return data

    # 422 is a rejected line position, or an event the repository or the author's account does not
    # allow. It means nothing was created, so posting again cannot duplicate the review.
    fallback = Verdict.comment if event is Verdict.approve else event
    attempt: Attempt = (event, inline, comments)
    simpler: list[Attempt] = [(fallback, set(), []), (Verdict.comment, set(), [])]
    while True:
        try:
            review = post(*attempt)
            break
        except GitHubError as exc:
            if exc.status != HTTPStatus.UNPROCESSABLE_ENTITY or not simpler:
                raise
            log.warning("GitHub rejected the review (%s); posting a simpler one", exc)
            attempt = simpler.pop(0)

    if complete and not stale and trusted_base and verdict is not Verdict.request_changes:
        _supersede(github, number, own, result.pr.head_sha)
    return str(review["html_url"])


def _supersede(github: GitHub, number: int, own: list[dict[str, Any]], sha: str) -> None:
    """Dismiss our earlier requests for changes: GitHub keeps them blocking until then."""
    message = f"Superseded: Wisdom no longer finds a blocking problem at {sha[:12]}."
    for review in own:
        if review.get("state") != "CHANGES_REQUESTED":
            continue
        path = f"pulls/{number}/reviews/{review['id']}/dismissals"
        try:
            github.request("PUT", path, json={"message": message})
        except GitHubError as exc:
            log.warning("could not dismiss the earlier request for changes: %s", exc)
