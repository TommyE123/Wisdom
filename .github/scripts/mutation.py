"""Runs mutation testing in parts, on several machines at once, and puts the results together.

mutation.py run --part 2/5                      one part of a full run, for the nightly score
mutation.py run --part 2/3 --changed            one part of a quick run: only what a pull request
            [--limit SECONDS]                   changed, on its merge commit
mutation.py combine                             the nightly results: main.json and stats.json
mutation.py comment                             the pull request comment, on standard output

`run` writes part.json. With --changed, it reads main.json if there is one.
The other two read parts/*/part.json. See docs/mutation-testing.md.
"""  # noqa: INP001 - run directly, not a package

import argparse
import ast
import collections
import fnmatch
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
CAUGHT = ("killed", "timeout")
MAX_LISTED = 40
BASE = "HEAD^1"


def git(*args: str) -> str:
    """The output of a git command."""
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout  # noqa: S603, S607


def functions(source: str) -> list[tuple[str, int, int]]:
    """The name Mutmut gives each function and method, with its first and last line."""
    found = []
    tree = ast.parse(source)
    for owner in [tree, *(node for node in tree.body if isinstance(node, ast.ClassDef))]:
        prefix = f"xǁ{owner.name}ǁ" if isinstance(owner, ast.ClassDef) else "x_"
        for node in owner.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                found.append((prefix + node.name, first, node.end_lineno or node.lineno))
    return found


def touched(path: str, *, old: bool) -> set[str]:
    """The functions with a changed line, as they are now or as they were before."""
    lines: set[int] = set()
    for hunk in HUNK.finditer(git("diff", "--no-renames", "-U0", BASE, "HEAD", "--", path)):
        start, count = hunk.group(1, 2) if old else hunk.group(3, 4)
        size = int(count or 1)
        # Size 0: nothing on this side. In the new code, lines were removed between this one and the next.
        lines.update(range(int(start), int(start) + (size if old or size else 2)))
    source = git("show", f"{BASE if old else 'HEAD'}:{path}") if lines else ""
    return {name for name, first, last in functions(source) if lines & set(range(first, last + 1))}


def changed(main: dict[str, Any]) -> list[str]:
    """What a quick run tests, as Mutmut names and patterns.

    Everything in a changed function, and what main catches with a test that was changed or removed.
    """
    paths = git("diff", "--no-renames", "--name-only", BASE, "HEAD").splitlines()
    tests = {
        (path, re.sub(r"^x(_|ǁ.*ǁ)", "", name))
        for path in paths
        if fnmatch.fnmatch(path, "tests/*test_*.py")
        for name in touched(path, old=True)
    }
    weaker = {
        function
        for function, ids in main.get("tests", {}).items()
        if any((i.split("::")[0], i.split("::")[-1].split("[")[0]) in tests for i in ids)
    }
    caught: dict[str, list[int]] = collections.defaultdict(list)
    for name in main.get("caught", []):
        function, _, number = name.rpartition("__mutmut_")
        caught[function].append(int(number))
    picked = []
    # Only names made from this source reach the command line, never text from main.json.
    for path in git("ls-files", "src/*.py").splitlines():
        module = path.removeprefix("src/").removesuffix(".py").removesuffix("/__init__")
        code = touched(path, old=False) if path in paths else set()
        for name in sorted({name for name, _, _ in functions(git("show", f"HEAD:{path}"))}):
            function = f"{module.replace('/', '.')}.{name}"
            if name in code:
                picked.append(f"{function}__mutmut_*")
            elif function in weaker:
                picked += [f"{function}__mutmut_{number}" for number in caught[function]]
    return picked


def in_part(names: list[str], part: int, parts: int) -> list[str]:
    """This part's share. A mutant belongs to a part by the last digit of its number."""
    digits = [d for d in range(10) if d % parts == part % parts]
    patterns = [name + str(d) for name in names if name.endswith("*") for d in digits]
    return patterns + [n for n in names if not n.endswith("*") and int(n[-1]) in digits]


def read_results(picked: list[str]) -> dict[str, Any]:
    """What Mutmut found, from the files that it leaves in mutants/."""
    from mutmut.mutation.data import SourceFileMutationData  # noqa: PLC0415
    from mutmut.mutation.diff_apply import get_diff_for_mutant  # noqa: PLC0415
    from mutmut.stats import status_by_exit_code  # noqa: PLC0415

    exact = set(picked)
    patterns = re.compile("|".join(fnmatch.translate(p) for p in picked if "*" in p) or r"(?!)")
    results: dict[str, str] = {}
    missed: dict[str, dict[str, Any]] = {}
    generated = 0
    lost = []
    for meta in sorted(Path("mutants/src").rglob("*.meta")):
        path = meta.relative_to("mutants").with_suffix("")
        try:
            json.loads(meta.read_text(encoding="utf-8"))
        except ValueError:  # stopped while Mutmut was writing it, which Mutmut reads as no results
            lost.append(str(path))
            continue
        data = SourceFileMutationData(path=path)
        data.load()
        generated += len(data.exit_code_by_key)
        for name, code in data.exit_code_by_key.items():
            if name not in exact and not patterns.match(name):
                continue
            results[name] = status_by_exit_code[code]
            if results[name] in {"survived", "no tests"}:
                diff = get_diff_for_mutant(name, path=path).splitlines()
                span = data.source_span_by_key.get(name)
                missed[name] = {
                    "file": str(path),
                    "line": span.start_line if span else None,
                    "change": "\n".join(
                        line for line in diff if re.match(r"[-+](?!--|\+\+)", line)
                    ),
                }
    return {"generated": generated, "results": results, "missed": missed, "lost": lost}


def new_misses(missed: dict[str, Any], main_missed: dict[str, Any]) -> dict[str, Any]:
    """The misses that main doesn't have, whatever number Mutmut gives them."""

    def key(item: tuple[str, dict[str, Any]]) -> tuple[str, str]:
        return item[0].rpartition("__mutmut_")[0], item[1]["change"]

    known = collections.Counter(map(key, main_missed.items()))
    new = {}
    for item in missed.items():
        if known[key(item)]:
            known[key(item)] -= 1
        else:
            new[item[0]] = item[1]
    return new


def run(part: int, parts: int, limit: int | None, *, quick: bool) -> None:
    """Test one part, and write part.json."""
    main_file = Path("main.json")
    main = json.loads(main_file.read_text(encoding="utf-8")) if main_file.exists() else {}
    picked = in_part(changed(main) if quick else ["*__mutmut_*"], part, parts)
    output: dict[str, Any] = {"generated": 0, "results": {}, "missed": {}}
    if picked:
        process = subprocess.Popen(["./mutation.sh", *picked], start_new_session=True)  # noqa: S603
        stopped = False
        try:
            process.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            stopped = True
            os.killpg(process.pid, signal.SIGINT)  # Mutmut keeps what it has finished
            process.wait(timeout=30)
        output = read_results(picked)
        # Mutmut also fails if nothing matches, such as when only a decorated function changed.
        if process.returncode and not stopped and (output["results"] or not output["generated"]):
            sys.exit(process.returncode)
    if quick:
        output["main"] = main.get("missed")
    else:
        stats = json.loads(Path("mutants/mutmut-stats.json").read_text(encoding="utf-8"))
        output["tests"] = stats["tests_by_mangled_function_name"]
    Path("part.json").write_text(json.dumps(output), encoding="utf-8")


def combine(parts: list[dict[str, Any]]) -> None:
    """Write main.json, for the quick runs, and stats.json, for `mutmut badge`."""
    results = {name: status for part in parts for name, status in part["results"].items()}
    total = parts[0]["generated"]
    if not total or len(results) != total or "not checked" in results.values():
        sys.exit(f"::error::Only part of the {total} results are there, so there is no score.")
    count = collections.Counter(results.values())
    main = {
        "tests": parts[0]["tests"],
        "caught": [name for name, status in results.items() if status in CAUGHT],
        "missed": {name: miss for part in parts for name, miss in part["missed"].items()},
    }
    Path("main.json").write_text(json.dumps(main), encoding="utf-8")
    stats = {"total": total, "skipped": count["skipped"]} | {s: count[s] for s in CAUGHT}
    Path("stats.json").write_text(json.dumps(stats), encoding="utf-8")
    print("## Mutation testing\n")
    print(", ".join(f"{number} {status}" for status, number in count.most_common()))


def comment(parts: list[dict[str, Any]]) -> None:
    """Print what a quick run found."""
    statuses = [status for part in parts for status in part["results"].values()]
    tried = len(statuses) - statuses.count("not checked")
    lost = sorted({path for part in parts for path in part.get("lost", [])})
    done = tried == len(statuses) and not lost
    # All the parts together, because copies of one mistake can be in different parts.
    found = {name: miss for part in parts for name, miss in part["missed"].items()}
    missed = list(new_misses(found, parts[0]["main"] or {}).values())
    missed.sort(key=lambda miss: (miss["file"], miss["line"] or 0))
    print("### 🧬 Mutation check\n")
    if not statuses and not lost:
        print("Nothing to test: no function changed, and no test that `main` relies on.")
    elif not missed:
        print("✅ Nothing newly missed." if done else "Nothing newly missed so far.")
    else:
        new = "" if parts[0]["main"] is None else " that `main` doesn't have"
        print(f"⚠️ **The tests miss {len(missed)} mistake(s){new}.**")
        print("Improve the tests, or say why a mistake doesn't matter.")
    for miss in missed[:MAX_LISTED]:
        place = f"{miss['file']}:{miss['line']}" if miss["line"] else miss["file"]
        print(f"\n`{place}`\n\n````diff\n{miss['change']}\n````")
    if len(missed) > MAX_LISTED:
        print(f"\nAnd {len(missed) - MAX_LISTED} more, in the run's files.")
    if tried < len(statuses):
        print(f"\n⏱️ Time ran out after {tried} of {len(statuses)}. The nightly run tests the rest.")
    if lost:
        print(f"\n⏱️ Time ran out while saving, so these aren't covered: {', '.join(lost)}.")
    if statuses and parts[0]["main"] is None:
        print("\nThere are no results from `main` to compare with, so older misses are listed too.")
    print(f"\n<sub>Tried {tried} mistakes in the changed code. Never blocks a merge.</sub>")


def main() -> None:
    """Read the command line."""
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    runner = commands.add_parser("run")
    runner.add_argument("--part", required=True, help="such as 2/5, with at most 10 parts")
    runner.add_argument("--changed", action="store_true")
    runner.add_argument("--limit", type=int)
    commands.add_parser("combine")
    commands.add_parser("comment")
    args = parser.parse_args()
    if args.command == "run":
        part, parts = map(int, args.part.split("/"))
        run(part, parts, args.limit, quick=args.changed)
    else:
        files = sorted(Path("parts").glob("*/part.json"))
        loaded = [json.loads(file.read_text(encoding="utf-8")) for file in files]
        (combine if args.command == "combine" else comment)(loaded)


if __name__ == "__main__":
    main()
