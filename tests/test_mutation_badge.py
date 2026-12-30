"""The scripts and workflows that run the mutation tests and keep the score up to date.

If it isn't certain that a pull request only updates the score, every check must run. A damaged score
file must never pass. The real scripts run here, with only `gh` replaced.
"""

import importlib.util
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[1]
BADGE = ".github/badges/mutation.json"
UPDATER = (ROOT / ".github/workflows/update-mutation-results.yml").read_text(encoding="utf-8")

needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")

# Applies the script's own --jq filter to a saved reply.
GH = """#!/usr/bin/env bash
[ -z "${FAIL:-}" ] || exit 1
while [ "$1" != --jq ]; do shift; done
jq -r "$2" "$REPLY_FILE"
"""


def run(script, *args, env=None):
    return subprocess.run(  # noqa: S603 - the repository's own scripts
        [ROOT / ".github/scripts" / script, *args], env=env, capture_output=True, check=False
    ).returncode


def detect(tmp_path, files, event="pull_request", fail=""):
    gh = tmp_path / "gh"
    gh.write_text(GH)
    gh.chmod(0o755)
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps(files))
    output = tmp_path / "output"
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "EVENT_NAME": event,
        "PR": "1",
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_OUTPUT": str(output),
        "REPLY_FILE": str(reply),
        "FAIL": fail,
    }
    assert run("badge-only.sh", env=env) == 0
    return output.read_text().strip()


@needs_jq
def test_a_score_update_is_recognised(tmp_path):
    assert detect(tmp_path, [{"filename": BADGE}]) == "badge-only=true"


@needs_jq
@pytest.mark.parametrize(
    ("files", "options"),
    [
        ([], {}),
        ([{"filename": "src/wisdom/cli.py"}], {}),
        ([{"filename": BADGE}, {"filename": "src/wisdom/cli.py"}], {}),
        ([{"filename": BADGE + ".bak"}], {}),
        ([{"filename": BADGE + "\n"}], {}),
        ([{"filename": BADGE, "previous_filename": "src/wisdom/cli.py"}], {}),
        ([{"filename": BADGE}], {"event": "push"}),
        ([{"filename": BADGE}], {"fail": "1"}),
    ],
    ids=[
        "empty",
        "code",
        "score-and-code",
        "similar-name",
        "newline",
        "renamed",
        "push",
        "api-failure",
    ],
)
def test_anything_else_gets_every_check(tmp_path, files, options):
    assert detect(tmp_path, files, **options) == "badge-only=false"


@needs_jq
@pytest.mark.parametrize(
    "change",
    [
        {"schemaVersion": 2},
        {"label": ""},
        {"message": "66%"},
        {"message": "100.1%"},
        {"message": None},
        {"color": "red"},
    ],
)
def test_a_damaged_score_is_refused(tmp_path, change):
    good = {"schemaVersion": 1, "label": "Mutation", "message": "66.0%", "color": "#adff00"}
    badge = tmp_path / "mutation.json"
    badge.write_text(json.dumps(good))
    assert run("validate-badge.sh", badge) == 0
    badge.write_text(json.dumps(good | change))
    assert run("validate-badge.sh", badge) != 0
    badge.write_text(json.dumps(good)[:-1])
    assert run("validate-badge.sh", badge) != 0


def test_only_the_steps_that_open_and_merge_the_update_get_the_token():
    steps = re.split(r"\n(?=      - )", UPDATER)
    holders = [step for step in steps if "BADGE_PUSH_TOKEN }}" in step]
    assert [re.findall(r"name: (.+)", step)[0] for step in holders] == [
        "Create or update the pull request",
        "Enable auto-merge",
    ]
    assert "add-paths: .github/badges/mutation.json\n" in holders[0]
    assert '[ "$files" = "$BADGE_FILE" ] || {' in holders[1]
    assert '--match-head-commit "$SHA"' in holders[1]


@pytest.fixture
def mutation():
    spec = importlib.util.spec_from_file_location("mutation", ROOT / ".github/scripts/mutation.py")
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BEFORE = {
    "src/wisdom/shop.py": """
        LIMIT = 1

        class Shop:
            @old
            def buy(self):
                return 1

            def sell(self):
                a = 1
                return a

        def total():
            return 1
        """,
    "tests/test_shop.py": """
        def helper():
            return 1

        def test_buy():
            assert 1

        def test_sell():
            assert 2

        def test_total():
            assert 3
        """,
}
MAIN = {
    "tests": {
        "wisdom.shop.xǁShopǁbuy": ["tests/test_shop.py::test_buy[a::b]", "tests/test_x.py::test_x"],
        "wisdom.shop.xǁShopǁsell": ["tests/test_shop.py::test_sell"],
        "wisdom.shop.x_total": ["tests/test_shop.py::test_total"],
    },
}


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        (("src/wisdom/shop.py", "LIMIT = 1", "LIMIT = 2"), []),
        (("src/wisdom/shop.py", "total():\n    return 1", "total():\n    return 2"), ["x_total"]),
        (("src/wisdom/shop.py", "        a = 1\n", ""), ["xǁShopǁsell"]),
        (("src/wisdom/shop.py", "    @old\n", ""), ["xǁShopǁbuy"]),
        (("src/wisdom/shop.py", "    @old\n", "    @old\n    @cache\n"), ["xǁShopǁbuy"]),
        (("tests/test_shop.py", "assert 1", "assert True"), ["xǁShopǁbuy"]),
        (("tests/test_shop.py", "    assert 3", "    return\n    assert 3"), ["x_total"]),
        (("tests/test_shop.py", "def test_total():\n    assert 3\n", ""), ["x_total"]),
        (("tests/test_shop.py", "assert 3\n", "assert 3\n\ndef test_new():\n    pass\n"), []),
        (("tests/test_shop.py", "    return 1", "    return 2"), []),
        (("tests/test_shop.py", None, None), ["x_total", "xǁShopǁbuy"]),
    ],
    ids=[
        "constant",
        "function",
        "removed-line",
        "removed-decorator",
        "decorator",
        "test-changed",
        "test-line-added",
        "test-removed",
        "test-added",
        "helper",
        "file-removed",
    ],
)
def test_a_quick_run_tests_what_changed(mutation, tmp_path, monkeypatch, edit, expected):
    path, old, new = edit
    monkeypatch.chdir(tmp_path)

    def git(*args):
        identity = ["-c", "user.name=a", "-c", "user.email=a@example.com"]
        subprocess.run(["git", *identity, *args], check=True, capture_output=True)  # noqa: S603, S607

    git("init")
    for name, text in BEFORE.items():
        (tmp_path / name).parent.mkdir(parents=True)
        (tmp_path / name).write_text(textwrap.dedent(text))
    git("add", ".")
    git("commit", "-m", "before")
    file = tmp_path / path
    if old is None:
        file.unlink()
        expected = [*expected, "xǁShopǁsell"]
    else:
        text = file.read_text()
        assert old in text
        file.write_text(text.replace(old, new, 1))
    git("commit", "-am", "after")
    names = [f"wisdom.shop.{name}__mutmut_*" for name in expected]
    assert sorted(mutation.changed(MAIN)) == sorted(names)


@pytest.mark.parametrize("parts", [1, 3, 5, 10])
def test_every_mutant_is_in_exactly_one_part(mutation, parts):
    patterns = [mutation.in_part(["x*"], part, parts) for part in range(1, parts + 1)]
    assert sorted(itertools.chain(*patterns)) == [f"x*{digit}" for digit in range(10)]


def test_the_results_are_read_from_mutmut_files(mutation, tmp_path, monkeypatch):
    # Mutmut isn't installed for these tests, so this stands in for the parts that are used.
    class Data:
        def __init__(self, path):
            self.path = path
            self.source_span_by_key = {}

        def load(self):
            meta = Path("mutants", f"{self.path}.meta").read_text()
            self.exit_code_by_key = json.loads(meta)["exit_code_by_key"]

    codes = {1: "killed", 0: "survived", 35: "suspicious", -11: "segfault", None: "not checked"}
    codes[33] = "no tests"
    for name, content in {
        "mutmut.mutation.data": {"SourceFileMutationData": Data},
        "mutmut.mutation.diff_apply": {
            "get_diff_for_mutant": lambda name, path: f"--- {path}\n+++ {path}\n-a\n+{name}"
        },
        "mutmut.stats": {"status_by_exit_code": codes},
    }.items():
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**content))
    monkeypatch.chdir(tmp_path)
    folder = Path("mutants/src")
    folder.mkdir(parents=True)
    found = {"a1": 1, "a2": 0, "a3": 35, "a4": -11, "a5": None, "a6": 33, "b1": 0}
    (folder / "shop.py.meta").write_text(json.dumps({"exit_code_by_key": found}))
    (folder / "cut.py.meta").write_text('{"exit_code_by_key": {"a')
    output = mutation.read_results(["a*"])
    assert output["generated"] == 7
    assert output["results"] == {f"a{n + 1}": s for n, s in enumerate(codes.values())} | {
        "src/cut.py": "not checked"
    }
    assert {name: miss["change"] for name, miss in output["missed"].items()} == {
        name: f"-a\n+{name}"
        for name in ("a2", "a6")  # not a3 and a4, which crashed
    }


@pytest.mark.parametrize(
    ("mutmut", "fails"),
    [
        (("touch mutants/mutmut-stats.json", {}), False),
        (("", {}), True),
        (("touch mutants/mutmut-stats.json", {"a": "not checked"}), True),
    ],
    ids=["nothing matched", "failed before looking", "failed while testing"],
)
def test_only_finding_no_match_is_not_a_failure(mutation, tmp_path, monkeypatch, mutmut, fails):
    monkeypatch.chdir(tmp_path)
    save, results = mutmut
    script = Path("mutation.sh")
    script.write_text(f"#!/bin/sh\nmkdir mutants\n{save}\nexit 1\n")
    script.chmod(0o755)
    monkeypatch.setattr(mutation, "changed", lambda _main: ["m.x_a__mutmut_*"])
    found = {"generated": 3, "results": results, "missed": {}}
    monkeypatch.setattr(mutation, "read_results", lambda _picked: found)
    if fails:
        with pytest.raises(SystemExit):
            mutation.run(1, 5, quick=True)
    else:
        mutation.run(1, 5, quick=True)
    assert Path("part.json").exists() is not fails


def miss(change, line=1):
    return {"file": "src/wisdom/shop.py", "line": line, "change": change}


def test_a_miss_that_main_also_has_is_not_new(mutation):
    main = {"m.x_a__mutmut_1": miss("-a\n+b"), "m.x_b__mutmut_1": miss("-c\n+d")}
    missed = {
        "m.x_a__mutmut_7": miss("-a\n+b", line=9),  # the same mistake with another number
        "m.x_a__mutmut_8": miss("-a\n+b"),  # main has it only once
        "m.x_a__mutmut_9": miss("-c\n+d"),  # main has it in another function
    }
    assert list(mutation.new_misses(missed, main)) == ["m.x_a__mutmut_8", "m.x_a__mutmut_9"]
    assert mutation.new_misses(missed, {}) == missed


def part(results, missed=(), **more):
    given = {"generated": 3, "tests": {}, "main": {}, "results": results, "missed": dict(missed)}
    return given | more


def test_the_parts_are_put_together(mutation, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    first = part({"a": "killed", "b": "survived"}, {"b": miss("-a\n+b")})
    mutation.combine([first, part({"c": "timeout"})])
    main = json.loads(Path("main.json").read_text())
    assert list(main["missed"]) == ["b"]
    stats = json.loads(Path("stats.json").read_text())
    assert stats == {"total": 3, "skipped": 0, "killed": 1, "timeout": 1}


@pytest.mark.parametrize("last", [{}, {"c": "not checked"}], ids=["missing", "unfinished"])
def test_there_is_no_score_without_every_result(mutation, tmp_path, monkeypatch, last):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="no score"):
        mutation.combine([part({"a": "killed", "b": "killed"}), part(last)])
    assert not Path("stats.json").exists()


def test_the_comment_lists_what_is_newly_missed(mutation, capsys):
    found = {"b": miss("-a\n+b", line=7)}
    mutation.comment([part({"a": "killed", "b": "survived", "c": "not checked"}, found)])
    text = capsys.readouterr().out
    assert "miss 1 mistake" in text
    assert "`src/wisdom/shop.py:7`\n\n````diff\n-a\n+b\n````" in text
    assert "after 2." in text


def test_copies_of_a_mistake_in_different_parts_are_counted_together(mutation, capsys):
    main = {"m.x_a__mutmut_1": miss("-a\n+b")}
    names = ["m.x_a__mutmut_1", "m.x_a__mutmut_2"]
    mutation.comment([part({n: "survived"}, {n: miss("-a\n+b")}, main=main) for n in names])
    assert "miss 1 mistake" in capsys.readouterr().out


def test_crashes_are_counted_but_not_called_missed(mutation, capsys):
    mutation.comment([part({"a": "killed", "b": "suspicious"}), part({"c": "segfault"})])
    text = capsys.readouterr().out
    assert "Nothing newly missed" in text
    assert "2 crashed" in text


def test_an_unfinished_run_is_not_called_clean(mutation, capsys):
    mutation.comment([part({"c": "killed"}), part({"a": "killed", "b": "not checked"})])
    text = capsys.readouterr().out
    assert "✅" not in text
    assert "Time ran out" in text


@pytest.mark.parametrize(
    ("results", "more", "expected"),
    [
        ({"a": "killed"}, {}, "✅"),
        ({}, {}, "Nothing to test"),
        ({}, {"main": None}, "Nothing was tested"),
        ({"a": "killed"}, {"main": None}, "changed tests weren't checked"),
        ({"a": "survived"}, {"missed": {"a": miss("-a")}, "main": None}, "Any older misses"),
    ],
)
def test_the_comment_says_why_nothing_is_listed(mutation, capsys, results, more, expected):
    mutation.comment([part(results, **more)])
    assert expected in capsys.readouterr().out
