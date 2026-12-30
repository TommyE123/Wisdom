"""A stand-in for the OpenCodeReview binary, so unit tests can run the engine code quickly.

It answers from a script and records how it was called. Only the integration tests, which run the
real binary, show that the real one behaves this way.
"""

import json
import platform
import sys
from typing import TYPE_CHECKING

from wisdom.engine import PACKAGE, Engine

if TYPE_CHECKING:
    from pathlib import Path

VERSION = "1.2.3"

SCRIPT = """#!{python} -IS
import json, os, signal, sys, time
args = sys.argv[1:]
with open({environments!r}, "a") as handle:
    handle.write(json.dumps([args, dict(os.environ)]) + "\\n")
if args == ["version"]:
    print("opencodereview v{version} (fake)")
    sys.exit()
script = json.load(open({script!r}))
if "--preview" in args:
    script = script["preview"]
else:
    home = os.environ["OCR_HOME"]
    config = json.load(open(os.path.join(home, "config.json")))
    seen = {{"args": args, "env": dict(os.environ), "config": config, "cwd": os.getcwd()}}
    if "--background-file" in args:
        seen["background"] = open(args[args.index("--background-file") + 1]).read()
    with open({calls!r}, "a") as handle:
        handle.write(json.dumps(seen) + "\\n")
    script = script["review"][config["model"]]
if script.get("sleep"):
    time.sleep(script["sleep"])
if "text" in script:
    with open(args[args.index("--output") + 1], "w") as handle:
        handle.write(script["text"])
if "hang" in script:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    time.sleep(script["hang"])
sys.stdout.write(script.get("stdout", ""))
sys.stderr.write(script.get("stderr", ""))
sys.exit(script.get("exit", 0))
"""


def report(*comments, head, terminal="complete"):
    """What the engine writes for a finished review of one file."""
    item = [{"item_id": "1", "path": "shop/pricing.py"}]
    coverage = {"selected": item, "completed": item if terminal == "complete" else []}
    manifest = {
        "terminal_state": terminal,
        "input": {"resolved_head": head},
        "coverage": coverage,
    }
    return {"text": json.dumps({"comments": list(comments), "manifest": manifest})}


class FakeEngine:
    """An installed engine directory whose binary plays a script."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.head = ""  # for tests to note the commit under review
        self._script = directory / "script.json"
        self._calls = directory / "calls.jsonl"
        self._environments = directory / "environments.jsonl"
        manifest = {"dependencies": {PACKAGE: VERSION}}
        (directory / "package.json").write_text(json.dumps(manifest))
        arch = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
        name = f"ocr-{platform.system().lower()}-{arch}"
        binary = directory / "node_modules" / "@alibaba-group" / name / "bin" / "opencodereview"
        binary.parent.mkdir(parents=True)
        binary.write_text(
            SCRIPT.format(
                python=sys.executable,
                version=VERSION,
                script=str(self._script),
                calls=str(self._calls),
                environments=str(self._environments),
            )
        )
        binary.chmod(0o755)
        self.binary = binary

    def load(self) -> Engine:
        return Engine.load(self.directory)

    def play(self, files=(), **reviews):
        """`files` is the preview; `reviews` maps a model such as `alpha` to what it does."""
        preview = {"text": json.dumps({"files": list(files)})}
        models = {f"lab/{name}": script for name, script in reviews.items()}
        self._script.write_text(json.dumps({"preview": preview, "review": models}))

    def play_preview(self, **script):
        self._script.write_text(json.dumps({"preview": script}))

    @property
    def calls(self):
        return [json.loads(line) for line in self._calls.read_text().splitlines()]

    @property
    def environments(self):
        """The arguments and environment of every run, the version check and preview included."""
        return [json.loads(line) for line in self._environments.read_text().splitlines()]
