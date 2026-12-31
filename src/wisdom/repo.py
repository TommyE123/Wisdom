"""Read-only git access at fixed commits.

Nothing here touches the working tree: file contents come from git objects, so pull request files are
never written to disk, symlinks are never followed and no repository hook or filter runs.
"""

import os
import re
import subprocess
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from itertools import groupby
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

GIT_TIMEOUT_S = 60
SEARCH_TIMEOUT_S = 15
SEARCH_MEMORY_KB = 1024 * 1024
MIN_QUOTE_CHARS = 3  # word characters; a lone brace or `else:` identifies nothing
MIN_FRAGMENT_CHARS = 12  # shortest part of a line accepted as a quote
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


class RepoError(Exception):
    """A git object is missing or git failed."""


@dataclass(frozen=True)
class Hunk:
    """One hunk of a file's diff."""

    start: int  # first line on the new side
    length: int
    text: str


@dataclass(frozen=True)
class FileDiff:
    """One changed file, indexed by new-side line number."""

    path: str
    old_path: str
    status: str  # A, M, D, R, C, T
    hunks: list[Hunk] = field(default_factory=list)
    added: frozenset[int] = frozenset()
    # New-side line number at which each removed line used to sit, with its text.
    removed: tuple[tuple[int, str], ...] = ()

    @property
    def header(self) -> str:
        renamed = f" (renamed from {self.old_path})" if self.old_path != self.path else ""
        kind = {"A": "added", "D": "deleted"}.get(self.status, "modified")
        return f"=== {self.path} [{kind}]{renamed}"

    @property
    def text(self) -> str:
        body = "\n".join(h.text for h in self.hunks) or "(no textual changes)"
        return f"{self.header}\n{body}"

    def commentable(self, start: int, end: int) -> bool:
        """GitHub accepts comments only where the whole range lies inside a single hunk."""
        return any(h.start <= start and end < h.start + h.length for h in self.hunks)

    def touches(self, start: int, end: int) -> bool:
        return any(start <= n <= end for n in self.added) or any(
            start <= n <= end + 1 for n, _ in self.removed
        )


@dataclass(frozen=True)
class Location:
    """Where quoted code was found."""

    start: int
    end: int
    whole_lines: bool


def _squash(line: str) -> str:
    return " ".join(line.split())


def quote_lines(quote: str) -> list[str]:
    """Normalise quoted code for matching; empty if it is too trivial to identify anything."""
    lines = [_squash(line) for line in quote.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return lines if len(re.sub(r"\W", "", "".join(lines))) >= MIN_QUOTE_CHARS else []


def find_lines(haystack: list[str], needle: list[str]) -> list[int]:
    """0-based start indexes of `needle` in `haystack`; both already whitespace-squashed."""
    if not needle:
        return []
    size = len(needle)
    return [
        i
        for i in range(len(haystack) - size + 1)
        if haystack[i] == needle[0] and haystack[i : i + size] == needle
    ]


class Repo:
    """A repository viewed at one base and one head commit."""

    def __init__(self, path: Path, base: str, head: str) -> None:
        for sha in (base, head):
            if not _SHA.match(sha):
                raise RepoError("base and head must be full commit SHAs")
        self.path = path.resolve()
        self.base = base
        self.head = head
        for sha in (base, head):
            if self._run("cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode:
                raise RepoError(f"commit {sha} is not available locally; fetch it first")
        self.merge_base = self._git("merge-base", base, head).strip()

    def _run(
        self, *args: str, check: bool = True, timeout: int = GIT_TIMEOUT_S, memory_kb: int = 0
    ) -> subprocess.CompletedProcess[bytes]:
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR")}
        env |= {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
        cmd = ["git", "-c", f"safe.directory={self.path}", "-c", "core.quotePath=false"]
        cmd += ["--literal-pathspecs", "--no-pager", "-C", str(self.path), *args]
        if memory_kb:
            cmd = ["/bin/sh", "-c", f'ulimit -d {memory_kb}; exec "$@"', "sh", *cmd]
        try:
            done = subprocess.run(  # noqa: S603 - fixed command; arguments never reach a shell's parser
                cmd, capture_output=True, env=env, timeout=timeout, check=False
            )
        except subprocess.TimeoutExpired as exc:
            raise RepoError(f"git {args[0]} timed out") from exc
        if check and done.returncode:
            raise RepoError(
                f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()[:300]}"
            )
        return done

    def _git(self, *args: str) -> str:
        return self._run(*args).stdout.decode("utf-8", errors="replace")

    @cached_property
    def files(self) -> dict[str, FileDiff]:
        """Changed files keyed by head path (old path for deletions), as GitHub diffs them."""
        fields = self._git("diff", "--name-status", "-z", "-M", self.merge_base, self.head).split(
            "\0"
        )
        out: dict[str, FileDiff] = {}
        i = 0
        while i < len(fields) and fields[i]:
            status = fields[i][0]
            old = fields[i + 1]
            new = fields[i + 2] if status in "RC" else old
            i += 3 if status in "RC" else 2
            out[new] = self._file_diff(status, old, new)
        return out

    def _file_diff(self, status: str, old: str, new: str) -> FileDiff:
        paths = [old] if old == new else [old, new]
        patch = self._git(
            "diff", "--no-color", "--no-ext-diff", "--no-textconv", "-M", "-U3",
            self.merge_base, self.head, "--", *paths,
        )  # fmt: skip
        hunks: list[Hunk] = []
        added: set[int] = set()
        removed: list[tuple[int, str]] = []
        lines = patch.split("\n")
        i = 0
        while i < len(lines):
            match = _HUNK.match(lines[i])
            if not match:
                i += 1
                continue
            old_left = int(match[2] or 1)
            start, new_left = int(match[3]), int(match[4] or 1)
            length, line_no, body = new_left, start, [lines[i]]
            if length == 0:  # pure deletion: git reports the line before it
                line_no = start + 1
            i += 1
            while i < len(lines) and (old_left > 0 or new_left > 0 or lines[i].startswith("\\")):
                line = lines[i]
                body.append(line)
                if line.startswith("+"):
                    added.add(line_no)
                    line_no, new_left = line_no + 1, new_left - 1
                elif line.startswith("-"):
                    removed.append((line_no, line[1:]))
                    old_left -= 1
                elif not line.startswith("\\"):
                    line_no, new_left, old_left = line_no + 1, new_left - 1, old_left - 1
                i += 1
            hunks.append(Hunk(start, length, "\n".join(body)))
        return FileDiff(new, old, status, hunks, frozenset(added), tuple(removed))

    @lru_cache(maxsize=512)  # noqa: B019 - few and short-lived Repos per process
    def read(self, path: str, ref: str = "head") -> str | None:
        """File content at head or at the merge base; None if missing or binary."""
        sha = self.head if ref == "head" else self.merge_base
        done = self._run("cat-file", "blob", f"{sha}:{path}", check=False)
        if done.returncode or b"\0" in done.stdout[:8000]:
            return None
        return done.stdout.decode("utf-8", errors="replace")

    def list_files(self, prefix: str = "") -> list[str]:
        names = self._git("ls-tree", "-r", "-z", "--name-only", self.head).split("\0")
        return [n for n in names if n and n.startswith(prefix)]

    def search(self, pattern: str, *, regex: bool = False, prefix: str = "") -> list[str]:
        # Some patterns need gigabytes. Out of memory, -P gives up with an error; -E silently finds less.
        # Each thread reserves memory, and git's default is one per core, so the number is fixed.
        args = ["grep", "--threads=4", "-n", "-I", "--no-color"]
        args += ["-P" if regex else "-F", "-e", pattern, self.head]
        if prefix:
            args += ["--", prefix]
        done = self._run(*args, check=False, timeout=SEARCH_TIMEOUT_S, memory_kb=SEARCH_MEMORY_KB)
        if done.returncode not in (0, 1):  # negative if it was killed
            raise RepoError("invalid or too complex search pattern")
        lines = done.stdout.decode("utf-8", errors="replace").split("\n")
        return [line.removeprefix(f"{self.head}:")[:300] for line in lines if line]

    def _matches(self, path: str, needle: list[str]) -> tuple[list[int], bool]:
        """0-based starts of the quote at head, and whether it matched whole lines."""
        content = self.read(path)
        if content is None or not needle:
            return [], False
        lines = [_squash(line) for line in content.split("\n")]
        starts = find_lines(lines, needle)
        if starts:
            return starts, True
        if len(needle) == 1 and len(needle[0]) >= MIN_FRAGMENT_CHARS:
            return [i for i, line in enumerate(lines) if needle[0] in line], False
        return [], False

    def locate(self, path: str, quote: str, near: int = 0) -> Location | None:
        """Find quoted code in the head version of a file, ignoring whitespace differences."""
        needle = quote_lines(quote)
        starts, whole = self._matches(path, needle)
        if not starts:
            return None
        if near:
            best = min(starts, key=lambda i: abs(i + 1 - near))
        else:
            # Repeated code: the copy this change touched is the one under review.
            diff = self.files.get(path)
            changed = (i for i in starts if diff and diff.touches(i + 1, i + len(needle)))
            best = next(changed, starts[0])
        return Location(best + 1, best + len(needle), whole)

    def quotes_change(self, path: str, quote: str) -> bool:
        """Whether the quoted code overlaps lines this change added, or is code it removed."""
        needle = quote_lines(quote)
        diff = self.files.get(path)
        if diff is None:
            return False
        starts, _ = self._matches(path, needle)
        if any(not diff.added.isdisjoint(range(i + 1, i + len(needle) + 1)) for i in starts):
            return True
        # Lines removed together share a position; others were never next to each other.
        blocks = groupby(diff.removed, key=lambda line: line[0])
        return any(find_lines([_squash(text) for _, text in block], needle) for _, block in blocks)

    def has(self, path: str, line: int) -> bool:
        """Whether a file and line exist at head, or did before this change."""
        diff = next((d for d in self.files.values() if path in (d.path, d.old_path)), None)
        old = self.read(diff.old_path if diff else path, "base")
        texts = [text for text in (self.read(path), old) if text is not None]
        if not texts:  # missing, unless this change touched it: then it is only unreadable
            return diff is not None
        return line <= max(len(text.removesuffix("\n").split("\n")) for text in texts)

    def changed_since(self, sha: str, path: str) -> bool:
        """Whether head has another version of a file. False if `sha` is gone, as after a force push."""
        if not _SHA.match(sha):
            return False
        # Lists the mode too, because making a script executable can be the whole fix.
        old = self._run("ls-tree", "--full-tree", sha, "--", path, check=False)
        new = self._run("ls-tree", "--full-tree", self.head, "--", path)
        return bool(old.stdout) and old.stdout != new.stdout

    def changes_since(self, sha: str, path: str) -> str | None:
        """How a file differs at head from another commit. None if `sha` is gone."""
        if not _SHA.match(sha):
            return None
        done = self._run(
            "diff", "--no-color", "--no-ext-diff", "--no-textconv", sha, self.head, "--", path,
            check=False,
        )  # fmt: skip
        return None if done.returncode else done.stdout.decode("utf-8", errors="replace")

    def lines(self, path: str, start: int, end: int) -> str:
        content = self.read(path) or ""
        return "\n".join(content.split("\n")[start - 1 : end])
