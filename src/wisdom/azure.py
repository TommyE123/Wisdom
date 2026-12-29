"""Azure DevOps access: finding a pull request's commits and posting the review as comments.

Wisdom only comments here. It never votes, so nothing it does can approve a pull request.
"""

import logging
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx

from .config import DEFAULT_PATH, Config, parse_config
from .models import Anchor, PullRequest, ReviewResult, Verdict
from .pipeline import recheck
from .report import (
    REVIEW_MARK,
    inline_comment,
    is_inline,
    marked_fingerprint,
    plain,
    render,
    run_id,
    without_diagrams,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

log = logging.getLogger("wisdom")
API = {"api-version": "7.1"}


class AzureError(Exception):
    """An Azure DevOps request failed."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class Azure:
    """A small REST client for one pull request."""

    def __init__(
        self, env: Mapping[str, str], number: int, client: httpx.Client | None = None
    ) -> None:
        """Read the variables Azure Pipelines sets. The pipeline must pass the token itself."""
        names = (
            "SYSTEM_COLLECTIONURI",
            "SYSTEM_TEAMPROJECTID",
            "BUILD_REPOSITORY_ID",
            "SYSTEM_ACCESSTOKEN",
        )
        if missing := [name for name in names if not env.get(name)]:
            raise AzureError(f"not set: {', '.join(missing)}")
        organization, project, repo, token = (env[name] for name in names)
        self.organization = organization.rstrip("/")
        self.number = number
        self.git = f"{project}/_apis/git/repositories/{repo}"
        self.client = client or httpx.Client(transport=httpx.HTTPTransport(retries=2))
        self.client.timeout = httpx.Timeout(30)
        self.client.headers["Authorization"] = f"Bearer {token}"

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Not retried: finding the commits is free, and publishing can be run again."""
        try:
            reply = self.client.request(method, f"{self.organization}/{path}", **kwargs)
        except httpx.HTTPError as exc:
            raise AzureError(f"{method} {path}: {type(exc).__name__}") from exc
        # A token that isn't accepted can get a sign-in page with status 203 or a redirect.
        if reply.status_code in (HTTPStatus.OK, HTTPStatus.CREATED):
            return reply
        try:
            message = str(reply.json().get("message", ""))[:200]
        except ValueError, AttributeError:
            message = ""
        text = f"{method} {path}: HTTP {reply.status_code} {message}".strip()
        raise AzureError(text, reply.status_code)

    def pull(self) -> PullRequest:
        """The pull request, with its newest commit and the tip of its target branch."""
        path = f"{self.git}/pullRequests/{self.number}"
        data = self.request("GET", path, params=API).json()
        if data["status"] != "active":
            raise AzureError("the pull request is not open")
        target = data["targetRefName"]
        home = self.request("GET", self.git, params=API).json()
        if target != home["defaultBranch"]:
            # Its settings could send the key elsewhere, and whoever opens it picks the target.
            raise AzureError(f"only pull requests into {home['defaultBranch']} are reviewed")
        # The filter matches the start of a name, so it can also return other branches.
        params = API | {"filter": target.removeprefix("refs/")}
        refs = self.request("GET", f"{self.git}/refs", params=params).json()["value"]
        base = next((ref["objectId"] for ref in refs if ref["name"] == target), None)
        if not base:
            raise AzureError(f"{target} was not found")
        # Not `lastMergeSourceCommit`, which stays behind until Azure has tried the merge again.
        pushes = self.request("GET", f"{path}/iterations", params=API).json()["value"]
        newest = max(pushes, key=lambda push: push["id"])
        return PullRequest(
            repo=f"{home['project']['name']}/{home['name']}",
            number=self.number,
            title=data.get("title") or "",
            body=data.get("description") or "",
            base_sha=base,
            head_sha=newest["sourceRefCommit"]["commitId"],
        )

    def config_at(self, sha: str) -> Config:
        """The configuration file at a commit, or the defaults if there is none."""
        version = {"versionDescriptor.version": sha, "versionDescriptor.versionType": "commit"}
        params = API | version | {"path": f"/{DEFAULT_PATH}", "download": "true"}
        try:
            text = self.request("GET", f"{self.git}/items", params=params).text
        except AzureError as exc:
            if exc.status != HTTPStatus.NOT_FOUND:
                raise
            text = ""
        return parse_config(text)

    def own_threads(self) -> dict[int, str]:
        """The first comment of each thread Wisdom started. Anyone can copy a marker."""
        try:
            me = self.request("GET", "_apis/connectionData").json()["authenticatedUser"]["id"]
        except (AzureError, KeyError, ValueError) as exc:
            # Repeating a comment is better than losing a review that has been paid for.
            log.warning("could not recognise earlier comments, so some may repeat: %s", exc)
            return {}
        path = f"{self.git}/pullRequests/{self.number}/threads"
        firsts = {
            thread["id"]: thread["comments"][0]
            for thread in self.request("GET", path, params=API).json()["value"]
            if thread.get("comments") and not thread.get("isDeleted")
        }
        return {
            number: first.get("content") or ""
            for number, first in firsts.items()
            if (first.get("author") or {}).get("id") == me and not first.get("isDeleted")
        }

    def comment(self, body: str, *, active: bool, anchor: Anchor | None = None) -> int:
        """Start a thread, on the changed lines if there is an anchor, and return its number."""
        thread: dict[str, Any] = {
            "comments": [{"parentCommentId": 0, "content": body, "commentType": "text"}],
            "status": "active" if active else "closed",
        }
        if anchor:
            width = len(anchor.code.split("\n")[-1])
            thread["threadContext"] = {
                "filePath": f"/{anchor.path}",
                "rightFileStart": {"line": anchor.start_line, "offset": 1},
                "rightFileEnd": {"line": anchor.end_line, "offset": width + 1},
            }
        path = f"{self.git}/pullRequests/{self.number}/threads"
        return int(self.request("POST", path, params=API, json=thread).json()["id"])


def publish(azure: Azure, result: ReviewResult, config: Config, pr: PullRequest) -> str:
    """Post the review and return its address. Safe to run again for the same result.

    `pr` is the pull request as it is now. The summary goes last, so a run that stopped partway
    is finished by the next one.
    """
    if not result.files_reviewed:
        log.info("nothing was reviewed; not publishing")
        return ""
    # Microsoft documents Mermaid only for wikis, so a diagram might show as source.
    result = without_diagrams(recheck(result, config))
    policy = config.publish
    project, repo = (quote(part) for part in pr.repo.split("/", 1))
    page = f"{azure.organization}/{project}/_git/{repo}/pullrequest/{pr.number}?discussionId="
    own = azure.own_threads()
    identifier = f"{REVIEW_MARK}{run_id(result)} -->"
    for number, body in own.items():
        if body.rstrip().endswith(identifier):
            log.info("this result is already published")
            return f"{page}{number}"

    already_open = {
        mark: f"{page}{number}"
        for number, body in own.items()
        if (mark := marked_fingerprint(body))
    }
    notes, inline, seen = [], {}, set(already_open)
    if pr.head_sha != result.pr.head_sha:
        # The lines may have moved too, so every finding goes in the summary.
        notes = [f"The branch has moved on; this review covers {result.pr.head_sha[:12]}."]
    else:
        for finding in result.findings:
            if not is_inline(finding) or finding.fingerprint in seen:
                continue
            body = inline_comment(finding, policy.show_reviewers)["body"]
            try:
                number = azure.comment(plain(body), active=True, anchor=finding.anchor)
            except AzureError as exc:
                log.warning("could not comment on the code, so the summary has it: %s", exc)
                continue
            seen.add(finding.fingerprint)
            inline[finding.id] = f"{page}{number}"

    summary = render(
        result, show_reviewers=policy.show_reviewers, inline=inline,
        already_open=already_open, notes=notes,
    )  # fmt: skip
    # An open thread blocks merging if the branch requires comments to be resolved.
    blocking = policy.request_changes and result.verdict is Verdict.request_changes
    return f"{page}{azure.comment(plain(summary), active=blocking)}"
