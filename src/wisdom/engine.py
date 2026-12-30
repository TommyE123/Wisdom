"""OpenCodeReview (OCR), the underlying review engine.

Everything Wisdom knows about OCR's command line and output format lives here. The integration tests run
the pinned binary, so an engine upgrade that breaks this contract fails them.
"""

import contextlib
import json
import math
import os
import platform
import re
import shutil
import signal
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .deepwiki import TOOL
from .gateway import REQUEST_TIMEOUT_S, WIKI_PATH
from .models import RawFinding, ReviewerState, Severity

if TYPE_CHECKING:
    from .config import Config, Reviewer
    from .gateway import Lane
    from .repo import Repo

PACKAGE = "@alibaba-group/open-code-review"
EFFORT_ROUNDS = {"low": 1, "medium": 2, "high": 3}
INTERRUPT_GRACE_S = 20
_SEVERITY = {
    "critical": Severity.critical, "blocker": Severity.critical,
    "high": Severity.high, "major": Severity.high, "error": Severity.high,
    "medium": Severity.medium, "moderate": Severity.medium, "warning": Severity.medium,
    "low": Severity.low, "minor": Severity.low, "info": Severity.low, "nit": Severity.low,
}  # fmt: skip


class EngineError(Exception):
    """OpenCodeReview is missing, unpinned or unusable."""


@dataclass
class EngineOutcome:
    """What one engine run produced."""

    state: ReviewerState
    error: str = ""
    findings: list[RawFinding] = field(default_factory=list)
    selected: int = 0
    completed: int = 0
    retryable: bool = False
    commit_confirmed: bool = False


@dataclass(frozen=True)
class Engine:
    """An installed, version-checked OpenCodeReview."""

    binary: Path
    version: str

    @classmethod
    def load(cls, directory: Path) -> Engine:
        """Find the installed engine and insist it is exactly the pinned version."""
        manifest = json.loads((directory / "package.json").read_text(encoding="utf-8"))
        pinned = manifest["dependencies"][PACKAGE]
        if not re.fullmatch(r"\d+\.\d+\.\d+", pinned):
            raise EngineError(f"engine version must be pinned exactly, found '{pinned}'")
        arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(
            platform.machine().lower(), platform.machine().lower()
        )
        name = f"ocr-{platform.system().lower()}-{arch}"
        # The native binary is called directly: the package's launcher script can self-update.
        binary = directory / "node_modules" / "@alibaba-group" / name / "bin" / "opencodereview"
        if not binary.is_file():
            raise EngineError(
                f"engine not installed; run: npm ci --ignore-scripts --prefix {directory}"
            )
        with tempfile.TemporaryDirectory(prefix="wisdom-") as home:
            done = subprocess.run(  # noqa: S603 - fixed binary, no shell
                [binary, "version"], env=_clean_env(Path(home)), capture_output=True, text=True,
                timeout=30, check=False,
            )  # fmt: skip
        match = re.search(r"\bv?(\d+\.\d+\.\d+)\b", done.stdout)
        actual = match[1] if match else "unknown"
        if actual != pinned:
            raise EngineError(f"engine version is {actual} but {pinned} is pinned")
        return cls(binary.resolve(), actual)

    def preview(self, repo: Repo, config: Config) -> dict[str, Any]:
        """Which files OCR would review. Makes no model calls."""
        with tempfile.TemporaryDirectory(prefix="wisdom-") as tmp:
            home = Path(tmp)
            out = home / "preview.json"
            done = subprocess.run(  # noqa: S603 - fixed binary, no shell
                [*self._command(repo, config, out), "--preview"], env=_clean_env(home, repo.path),
                capture_output=True, text=True, timeout=120, check=False, cwd=repo.path,
            )  # fmt: skip
            text = out.read_text(encoding="utf-8") if out.exists() else done.stdout
        if done.returncode:
            raise EngineError(f"engine preview failed: {done.stderr.strip()[-300:]}")
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise EngineError("engine preview is not valid JSON") from exc
        if not isinstance(data, dict):
            raise EngineError("engine preview is not a JSON object")
        return data

    def _command(self, repo: Repo, config: Config, output: Path) -> list[str]:
        command = [
            str(self.binary), "review", "--repo", str(repo.path),
            "--from", repo.base, "--to", repo.head,
            "--format", "json", "--audience", "agent", "--color", "never", "--output", str(output),
        ]  # fmt: skip
        if config.review.exclude:
            command += ["--exclude", ",".join(config.review.exclude)]
        return command

    def review(
        self, repo: Repo, config: Config, reviewer: Reviewer, lane: Lane, background: str
    ) -> EngineOutcome:
        engine = config.engine
        deadline = config.limits.reviewer_timeout_minutes * 60
        with tempfile.TemporaryDirectory(prefix="wisdom-") as tmp:
            home = Path(tmp)
            output = home / "result.json"
            settings: dict[str, Any] = {
                "provider": "wisdom",
                "model": reviewer.model,
                "language": "English",
                "custom_providers": {
                    "wisdom": {
                        "url": lane.url,
                        "protocol": "openai",
                        "api_key": lane.token,
                        "model": reviewer.model,
                        "timeout_sec": REQUEST_TIMEOUT_S + 10,
                    }
                },
            }
            if config.review.deepwiki:
                settings["mcp_servers"] = {
                    "deepwiki": {
                        "type": "remote",
                        "url": lane.url + WIKI_PATH,
                        "headers": {"Authorization": f"Bearer {lane.token}"},
                        "tools": [TOOL],
                    }
                }
            env = _clean_env(home, repo.path)
            (home / "ocr" / "config.json").write_text(json.dumps(settings), encoding="utf-8")
            command = self._command(repo, config, output)
            command += ["--effort", engine.effort, "--concurrency", str(engine.concurrency)]
            command += [
                "--timeout",
                str(max(1, math.floor(deadline / 60 / EFFORT_ROUNDS[engine.effort]))),
            ]
            if background:
                (home / "background.md").write_text(background, encoding="utf-8")
                command += ["--background-file", str(home / "background.md")]

            # Engine output can quote source code, so it is discarded rather than logged.
            process = subprocess.Popen(  # noqa: S603 - fixed binary, no shell
                command, env=env, cwd=repo.path, start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )  # fmt: skip
            timed_out = False
            try:
                process.wait(timeout=deadline)
            except subprocess.TimeoutExpired:
                timed_out = True
                process.send_signal(signal.SIGINT)  # lets OCR write what it has
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=INTERRUPT_GRACE_S)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
            text = output.read_text(encoding="utf-8", errors="replace") if output.exists() else ""
        outcome = parse_output(text, process.returncode, reviewer.name, repo.head)
        if timed_out:
            outcome.error = "timed out"
            outcome.retryable = False
            if outcome.state is ReviewerState.complete:
                outcome.state = ReviewerState.partial
        return outcome


def _clean_env(home: Path, repo: Path | None = None) -> dict[str, str]:
    """A minimal environment: no provider keys, no GitHub token, no telemetry."""
    (home / "ocr").mkdir(exist_ok=True)
    if repo:
        quoted = str(repo).replace("\\", "\\\\").replace('"', '\\"')
        (home / ".gitconfig").write_text(f'[safe]\n\tdirectory = "{quoted}"\n', encoding="utf-8")
    return {
        "PATH": os.environ.get("PATH") or shutil.which("git") or "/usr/bin:/bin",
        "HOME": str(home),
        "TMPDIR": str(home),
        "LANG": "C.UTF-8",
        "OCR_HOME": str(home / "ocr"),
        "OCR_NO_UPDATE": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }


def parse_output(text: str, exit_code: int, reviewer: str, head: str) -> EngineOutcome:
    """Interpret OCR's JSON. The manifest, not the exit code, says how much was reviewed."""

    def failed(error: str) -> EngineOutcome:
        return EngineOutcome(ReviewerState.failed, error, retryable=True)

    if not text.strip():
        return failed(f"engine exited with status {exit_code} and no output")
    try:
        data = json.loads(text)
        manifest = data["manifest"]
        terminal = manifest["terminal_state"]
        coverage = manifest["coverage"]
        selected, completed = len(coverage["selected"]), len(coverage["completed"])
        reviewed = manifest["input"].get("resolved_head")
        comments = data["comments"] or []
        findings = [normalise(c, reviewer) for c in comments]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return failed(f"engine output does not match the expected format ({type(exc).__name__})")
    if reviewed and reviewed != head:
        return failed(f"engine reviewed {reviewed} instead of {head}")
    if terminal == "complete":
        state, error = ReviewerState.complete, ""
    elif terminal == "skipped":
        state, error = ReviewerState.failed, "engine skipped every file"
    elif terminal == "partial":
        state, error = ReviewerState.partial, f"{completed} of {selected} files reviewed"
    else:
        # Findings from a failed run are still candidates; adjudication decides.
        state = ReviewerState.partial if findings else ReviewerState.failed
        error = _failure(manifest)
    return EngineOutcome(
        state, error, findings, selected, completed,
        retryable=state is ReviewerState.failed, commit_confirmed=reviewed == head,
    )  # fmt: skip


def _failure(manifest: dict[str, Any]) -> str:
    failures = [manifest.get("run_failure") or {}, *(manifest["coverage"].get("failed") or [])]
    kinds = sorted({str(f["classification"]) for f in failures if f.get("classification")})
    return "engine failed" + (f" ({', '.join(kinds)})" if kinds else "")


def normalise(comment: dict[str, Any], reviewer: str) -> RawFinding:
    """Convert an OCR comment to Wisdom's vocabulary."""
    start = max(0, int(comment.get("start_line") or 0))
    return RawFinding(
        reviewer=reviewer,
        path=str(comment["path"]).removeprefix("./"),
        start_line=start,
        end_line=max(start, int(comment.get("end_line") or 0)),
        severity=_SEVERITY.get(str(comment.get("severity") or "").strip().lower(), Severity.medium),
        category=str(comment.get("category") or "other").strip().lower()[:40],
        message=str(comment["content"]).strip(),
        existing_code=str(comment.get("existing_code") or ""),
        suggestion=str(comment.get("suggestion_code") or ""),
    )
