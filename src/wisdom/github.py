"""GitHub access: resolving pull requests and publishing one review."""

import logging
import re
import time
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import quote

import httpx

from .config import DEFAULT_PATH, Config, ConfigError, Publish, parse_config
from .models import EarlierComment, PullRequest, ReviewResult, Status, Verdict
from .pipeline import recheck, still_open
from .report import (
    REVIEW_MARK,
    claim,
    fixed_comment,
    folded,
    inline_comment,
    is_inline,
    marked_fingerprint,
    on_the_diff,
    open_count,
    render,
    run_id,
    without_diagrams,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

log = logging.getLogger("wisdom")
PAGE = 100
REPLY_CHARS = 2000
BOT = "github-actions[bot]"
type Attempt = tuple[Verdict, dict[str, str], list[dict[str, Any]]]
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
            except ValueError, AttributeError:
                message = ""
            error = GitHubError(
                f"{method} {path}: HTTP {reply.status_code} {message}".strip(), reply.status_code
            )
            if not reply.is_server_error and reply.status_code != HTTPStatus.TOO_MANY_REQUESTS:
                break
        raise error

    def pages(self, path: str) -> Iterator[dict[str, Any]]:
        for page in range(1, 101):
            items = self.request("GET", path, params={"per_page": PAGE, "page": page}).json()
            yield from items
            if len(items) < PAGE:
                return

    def pull(self, number: int) -> dict[str, Any]:
        data: dict[str, Any] = self.request("GET", f"pulls/{number}").json()
        return data

    def is_admin(self, user: str) -> bool:
        if not re.fullmatch(r"[A-Za-z0-9-]+(\[bot\])?", user):
            return False
        try:
            data = self.request("GET", f"collaborators/{user}/permission").json()
        except GitHubError as exc:
            if exc.status == HTTPStatus.NOT_FOUND:  # not a user, such as an app
                return False
            raise
        return bool(data.get("permission") == "admin")

    def config_at(self, sha: str, overlay: str = "") -> Config:
        try:
            reply = self.request(
                "GET",
                f"contents/{DEFAULT_PATH}",
                params={"ref": sha},
                headers={"Accept": "application/vnd.github.raw+json"},
            )
        except GitHubError as exc:
            if exc.status == HTTPStatus.NOT_FOUND:
                return parse_config("", overlay)
            raise
        return parse_config(reply.text, overlay)

    def tip(self, branch: str) -> str:
        data = self.request("GET", f"git/ref/heads/{quote(branch)}").json()
        return str(data["object"]["sha"])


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
        return None, "pull requests from forks are reviewed only when the owner asks"
    # A review spends the owner's money. In a personal repository only the owner has admin access.
    if not trigger.preflight and not github.is_admin(trigger.actor):
        return None, "only the repository's owner, or an organisation's admin, can start a review"
    # The branch as it is now. The pull request's own record of it can be older, and comparing with an
    # old commit would hide that newer work, such as a security fix, was undone.
    base = data["base"]
    base_sha = github.tip(base["ref"])
    if not trigger.preflight:
        # An unreadable configuration raises, so it never leads to a review nobody wanted.
        config = github.config_at(base_sha, overlay)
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
            base_sha=base_sha,
            head_sha=data["head"]["sha"],
            on_default_branch=base["ref"] == base["repo"]["default_branch"],
            earlier=[] if trigger.preflight else _earlier_with_replies(github, number),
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


def _comments(github: GitHub, number: int) -> list[dict[str, Any]]:
    """Everyone's comments on the code, replies included."""
    return list(github.pages(f"pulls/{number}/comments"))


def _own_comments(github: GitHub, comments: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Our comments on the code, by id. One that was marked as fixed no longer has a marker."""
    return {
        c["id"]: c
        for c in comments
        if (c.get("user") or {}).get("login") in github.accounts
        and marked_fingerprint(c.get("body") or "")
    }


def _earlier(own: dict[int, dict[str, Any]]) -> list[EarlierComment]:
    """Our comments, for the adjudicator to check again."""
    comments = []
    for identifier, c in own.items():
        severity, text = claim(c["body"])
        comments.append(
            EarlierComment(
                id=identifier,
                url=c["html_url"],
                path=c["path"],
                line=c.get("line") or 0,  # null once GitHub considers the comment outdated
                commit=c["original_commit_id"],
                severity=severity,
                claim=text,
                fingerprint=marked_fingerprint(c["body"]) or "",
            )
        )
    return comments


def _earlier_with_replies(github: GitHub, number: int) -> list[EarlierComment]:
    """Our comments, each with what the owner replied. Anyone else's reply is ignored."""
    comments = _comments(github, number)
    earlier = _earlier(_own_comments(github, comments))
    ours = {e.id for e in earlier}
    replies = [c for c in comments if c.get("in_reply_to_id") in ours]
    people = {(c.get("user") or {}).get("login") or "" for c in replies}
    # An app isn't a person, and looking up its access could fail the whole run.
    owners = {p for p in people if not p.endswith("[bot]") and github.is_admin(p)}
    said: dict[int, list[str]] = {}
    for c in sorted(replies, key=lambda c: int(c["id"])):
        if (c.get("user") or {}).get("login") in owners:
            said.setdefault(c["in_reply_to_id"], []).append(c.get("body") or "")
    # The last words count most, so a long exchange loses its start.
    return [
        e.model_copy(update={"reply": "\n\n".join(said.get(e.id, [])).strip()[-REPLY_CHARS:]})
        for e in earlier
    ]


def _still_there(result: ReviewResult, comments: dict[int, dict[str, Any]]) -> ReviewResult:
    """Bring the earlier comments up to date with what happened since the review started.

    Those deleted or marked as fixed are left out. Those that were posted or edited since count as
    unverified, because this review never checked what they say now.
    """
    said = {"severity", "claim", "fingerprint"}
    now = {e.id: e for e in _earlier(comments)}
    for e in result.pr.earlier:
        new = now.get(e.id)
        if new and new.model_dump(include=said) == e.model_dump(include=said):
            now[e.id] = e.model_copy(update={"url": new.url})
    pr = result.pr.model_copy(update={"earlier": list(now.values())})
    return result.model_copy(update={"pr": pr})


def _links(result: ReviewResult, comments: dict[int, dict[str, Any]]) -> dict[str, str]:
    """Fingerprint to URL of our comments that still sit on the current diff.

    A finding that the adjudicator matched with one of them counts, even if it quotes other lines.
    """
    settled = (Status.fixed, Status.rejected, Status.answered)
    closed = {e.id for e in result.pr.earlier if e.disputed or e.status in settled}
    current = {i: c for i, c in comments.items() if c.get("line") is not None and i not in closed}
    links = {str(marked_fingerprint(c["body"])): str(c["html_url"]) for c in current.values()}
    same = {e.duplicate_of: e.url for e in result.pr.earlier if e.id in current}
    matched = {f.fingerprint: same[f.id] for f in result.findings if f.id in same}
    return links | {mark: url for mark, url in matched.items() if mark}


def _event(
    pull: dict[str, Any], result: ReviewResult, policy: Publish, trusted_base: bool
) -> tuple[Verdict, list[str], bool]:
    """What to post, what to say about it, and whether the result still speaks for the pull request."""
    if pull["head"]["sha"] != result.pr.head_sha:
        moved = f"The branch has moved on; this review covers {result.pr.head_sha[:12]}."
        return Verdict.comment, [moved], False
    base = pull["base"]  # it can be changed while the review runs
    trusted_base = trusted_base and base["ref"] == base["repo"]["default_branch"]
    allowed = {Verdict.approve: policy.approve, Verdict.request_changes: policy.request_changes}
    if not allowed.get(result.verdict, True):
        return Verdict.comment, [], trusted_base
    if result.verdict is Verdict.approve and not trusted_base:
        note = "Wisdom approves only pull requests into the default branch."
        return Verdict.comment, [note], False
    return result.verdict, [], trusted_base


def publish(
    github: GitHub, result: ReviewResult, config: Config, *, trusted_base: bool = False
) -> tuple[str, ReviewResult]:
    """Publish one review. Safe to run again for the same result.

    Returns its URL and the result it shows, so that the check counts the same comments.

    `trusted_base` says whether it was reviewed against the default branch. If not, the review never
    approves, and never lifts an earlier request for changes: whoever opens a pull request picks its
    base, so they could pick one that hides a change or has lenient settings, then switch.
    """
    number, policy = result.pr.number, config.publish
    if not result.files_reviewed:
        log.info("nothing was reviewed; not publishing")
        return "", result
    identifier = f"{REVIEW_MARK}{run_id(result)} -->"
    own = _own_reviews(github, number)
    # Ours comes last; anything earlier is text we quoted, such as a file name.
    mine = (i for i, r in enumerate(own) if r["body"].rstrip().endswith(identifier))
    published = next(mine, None)

    comments_now = _own_comments(github, _comments(github, number))
    result = recheck(_still_there(result, comments_now), config)
    if not policy.diagrams:
        result = without_diagrams(result)
    event, notes, current = _event(pull := github.pull(number), result, policy, trusted_base)
    # The model may only be less sure than last time about a bug that is still there.
    unsettled = any(
        f.status is Status.needs_human and f.severity.rank <= policy.request_changes_at.rank
        for f in result.findings
    ) or any(
        e.severity.rank <= policy.request_changes_at.rank
        for e in still_open(result.pr.earlier, result.findings)
    )
    blocking = unsettled or result.verdict is Verdict.request_changes
    clean = result.complete and current and not blocking
    if published is not None:
        log.info("this result is already published")
        if clean:  # lifting an earlier request for changes may have failed; a later one stands
            _supersede(github, number, own[:published], result.pr.head_sha)
        if current:
            _tidy(github, result, own[:published], comments_now)
        return str(own[published]["html_url"]), result

    open_comments = _links(result, comments_now)
    seen = set(open_comments)
    comments, inline = [], {}
    for finding in result.findings:
        if finding.anchor and is_inline(finding) and finding.fingerprint not in seen:
            seen.add(finding.fingerprint)
            inline[finding.id] = on_the_diff(result.pr, finding.anchor)
            comments.append(inline_comment(finding, policy.show_reviewers, result.pr))

    def post(
        event: Verdict, inline: dict[str, str], comments: list[dict[str, Any]], *, pinned: bool
    ) -> dict[str, Any]:
        body = render(
            result, show_reviewers=policy.show_reviewers, inline=inline,
            already_open=open_comments, notes=notes,
        )  # fmt: skip
        commit = {"commit_id": result.pr.head_sha} if pinned else {}
        payload = commit | {"event": event.value, "body": body, "comments": comments}
        data: dict[str, Any] = github.request(
            "POST", f"pulls/{number}/reviews", json=payload
        ).json()
        return data

    # 422 is a rejected line position, an event the repository or the author's account does not allow,
    # or a commit that a force push removed from the pull request. It means nothing was created, so
    # posting again cannot duplicate the review. Naming no commit makes GitHub use the newest one, so
    # that is only for the last attempt, once the text says that the branch has moved on. If a force
    # push comes after that was checked, the run fails instead, and publishing again sees the move.
    fallback = Verdict.comment if event is Verdict.approve else event
    attempt: Attempt = (event, inline, comments)
    simpler: list[Attempt] = [(fallback, {}, []), (Verdict.comment, {}, [])]
    while True:
        try:
            review = post(
                *attempt, pinned=bool(simpler) or pull["head"]["sha"] == result.pr.head_sha
            )
            break
        except GitHubError as exc:
            if exc.status != HTTPStatus.UNPROCESSABLE_ENTITY or not simpler:
                raise
            log.warning("GitHub rejected the review (%s); posting a simpler one", exc)
            attempt = simpler.pop(0)

    if clean:
        _supersede(github, number, own, result.pr.head_sha)
    if current:
        _tidy(github, result, own, comments_now)
    return str(review["html_url"]), result


def outcome(result: ReviewResult, config: Config) -> tuple[str, str]:
    """The commit status for a finished review: its state, and a line of text."""
    if not result.files_reviewed:
        # The last reason only says that nothing was reviewed. Any other means code was missed.
        if result.incomplete_reasons[:-1]:
            return "error", "Not reviewed: files were too large or unreadable"
        return "success", "Nothing to review"
    result = recheck(result, config)
    count = open_count(result)
    found = f"{count or 'no'} finding{'' if count == 1 else 's'}"
    if result.verdict is Verdict.request_changes and config.publish.request_changes:
        return "failure", f"Changes requested: {found}"
    if not result.complete:
        return "error", f"Incomplete review: {found}"
    return "success", f"Reviewed: {found}"


def _supersede(github: GitHub, number: int, own: list[dict[str, Any]], sha: str) -> None:
    """Dismiss our earlier requests for changes: GitHub keeps them blocking until then."""
    message = f"Superseded: Wisdom no longer finds a blocking problem at {sha[:12]}."
    for review in own:
        if review.get("state") != "CHANGES_REQUESTED":
            continue
        path = f"pulls/{number}/reviews/{review['id']}/dismissals"
        try:
            github.request("PUT", path, json={"message": message})
            review["state"] = "DISMISSED"
        except GitHubError as exc:
            log.warning("could not dismiss the earlier request for changes: %s", exc)


def _tidy(
    github: GitHub, result: ReviewResult, older: list[dict[str, Any]], comments: dict[int, Any]
) -> None:
    """Mark fixed comments and, after a complete review, fold older ones. The review is out already."""
    edits = [
        (
            "PATCH",
            f"pulls/comments/{e.id}",
            fixed_comment(comments[e.id]["body"], result.pr.head_sha, e.reason),
        )
        for e in result.pr.earlier
        # The commit is checked again, because the result could have been edited.
        if e.status is Status.fixed and comments[e.id]["original_commit_id"] != result.pr.head_sha
    ]
    if result.complete:
        edits += [
            ("PUT", f"pulls/{result.pr.number}/reviews/{r['id']}", folded(r["body"]))
            for r in older
            # One that still blocks merging must stay easy to read.
            if r.get("state") != "CHANGES_REQUESTED" and folded(r["body"]) != r["body"]
        ]
    for method, path, body in edits:
        try:
            github.request(method, path, json={"body": body})
        except GitHubError as exc:
            log.warning("could not tidy up an earlier comment or review: %s", exc)
