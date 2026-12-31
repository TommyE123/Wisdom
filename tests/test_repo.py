import os
import resource
import subprocess
import sys
from types import SimpleNamespace

import pytest

from wisdom.repo import Repo, RepoError, quote_lines

from .conftest import commit, git


def test_diff_index(repo):
    diff = repo.files["shop/pricing.py"]
    assert diff.status == "M"
    assert {8, 9, 10} <= diff.added | {8}
    assert [text for _, text in diff.removed] == [
        "    if percent < 0 or percent > 100:",
        '        raise ValueError("percent out of range")',
    ]
    assert diff.touches(6, 6)  # where the guard was removed
    assert diff.touches(9, 10)
    assert not diff.touches(1, 2)
    assert repo.files["docs/old.md"].status == "D"
    assert "shop/cart.py" not in repo.files


def test_commentable_stays_within_one_hunk(tmp_path):
    path = tmp_path
    git(path, "init", "-q")
    lines = [f"line number {i}" for i in range(1, 61)]
    base = commit(path, {"a.txt": "\n".join(lines) + "\n"})
    lines[4], lines[49] = "changed five", "changed fifty"
    head = commit(path, {"a.txt": "\n".join(lines) + "\n"})
    diff = Repo(path, base, head).files["a.txt"]
    assert sorted(diff.added) == [5, 50]
    assert diff.commentable(2, 8)
    assert not diff.commentable(1, 5)
    assert not diff.commentable(5, 50)
    assert not diff.commentable(25, 25)


def test_added_lines_that_look_like_headers(tmp_path):
    git(tmp_path, "init", "-q")
    base = commit(tmp_path, {"a.txt": "one\n"})
    head = commit(tmp_path, {"a.txt": "one\n++ b/fake\n@@ -1 +1 @@\n-- gone"})
    diff = Repo(tmp_path, base, head).files["a.txt"]
    assert sorted(diff.added) == [2, 3, 4]
    assert len(diff.hunks) == 1


def test_odd_names_renames_and_binary(tmp_path):
    git(tmp_path, "init", "-q")
    body = "".join(f"content line {i}\n" for i in range(20))
    base = commit(tmp_path, {"old name.txt": body, "*.txt": "star\n"})
    git(tmp_path, "mv", "old name.txt", "n\u00e9w\tname.txt")
    (tmp_path / "blob.bin").write_bytes(b"\0\1\2")
    head = commit(tmp_path, {"*.txt": "changed\n"})
    repo = Repo(tmp_path, base, head)
    assert set(repo.files) == {"n\u00e9w\tname.txt", "*.txt", "blob.bin"}
    assert repo.files["n\u00e9w\tname.txt"].old_path == "old name.txt"
    assert sorted(repo.files["*.txt"].added) == [1]  # pathspec magic is off
    assert repo.read("blob.bin") is None


def test_reads_commits_not_the_working_tree(repo):
    (repo.path / "shop/pricing.py").write_text("tampered")
    assert "average" in repo.read("shop/pricing.py")
    assert "average" not in repo.read("shop/pricing.py", "base")
    assert not (repo.path / ".opencodereview").exists()


def test_symlinks_and_traversal_do_not_escape(tmp_path):
    (tmp_path / "secret").write_text("top secret")
    path = tmp_path / "r"
    path.mkdir()
    git(path, "init", "-q")
    base = commit(path, {"a": "x\n"})
    (path / "link").symlink_to("../secret")
    head = commit(path, {"a": "y\n"})
    repo = Repo(path, base, head)
    assert repo.read("link") == "../secret"
    assert repo.read("../secret") is None


def test_locate(repo):
    found = repo.locate("shop/pricing.py", "return   total(items) / len(items)\n")
    assert (found.start, found.end, found.whole_lines) == (10, 10, True)
    assert repo.locate("shop/pricing.py", "total(items) / len").whole_lines is False
    assert repo.locate("shop/pricing.py", "return total(items) // len(items)") is None
    assert repo.locate("shop/pricing.py", ")") is None
    assert repo.locate("missing.py", "return total(items)") is None


def test_quotes_change(repo):
    path = "shop/pricing.py"
    assert repo.quotes_change(path, "return total(items) / len(items)")
    assert repo.quotes_change(path, "if percent < 0 or percent > 100:")
    assert not repo.quotes_change(path, "return sum(item.price for item in items)")
    assert not repo.quotes_change("shop/cart.py", "def checkout(price, form):")


def test_removed_lines_must_have_been_together(tmp_path):
    git(tmp_path, "init", "-q")
    base = commit(tmp_path, {"a.py": "allow()\nlog()\nkeep = 1\ncommit()\n"})
    head = commit(tmp_path, {"a.py": "keep = 1\n"})
    repo = Repo(tmp_path, base, head)
    assert repo.quotes_change("a.py", "allow()\nlog()")
    assert repo.quotes_change("a.py", "commit()")
    assert not repo.quotes_change("a.py", "log()\ncommit()")


def test_search(repo):
    assert repo.search("average") == ["shop/pricing.py:9:def average(items):"]
    assert repo.search("disc.*nt", regex=True, prefix="shop/cart.py")
    assert repo.search("-e --help") == []
    with pytest.raises(RepoError):
        repo.search("(", regex=True)


@pytest.mark.parametrize("pattern", ["((a{1,99}){1,99}){1,99}b", "(a+)+$"])
def test_a_search_that_never_ends_well_is_refused(checkout, pattern):
    path, base, _ = checkout
    head = commit(path, {"long.txt": "a" * 60 + "!\n"})
    with pytest.raises(RepoError, match="too complex"):
        Repo(path, base, head).search(pattern, regex=True)


@pytest.mark.skipif(sys.platform != "linux", reason="other systems may not enforce the limit")
def test_a_search_cannot_take_all_the_memory(checkout, monkeypatch, tmp_path_factory):
    path, base, _ = checkout
    home = tmp_path_factory.mktemp("home")
    (home / ".gitconfig").write_text("[grep]\n\tthreads = 16\n")  # git's default on 16 cores
    monkeypatch.setenv("HOME", str(home))
    repo = Repo(path, base, commit(path, {"long.txt": "a" * 60_000 + "!\n"}))
    monkeypatch.setattr("wisdom.repo.SEARCH_MEMORY_KB", 100 * 1024)
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    with pytest.raises(RepoError, match="too complex"):
        repo.search("(*NO_JIT)" + "()" * 1000 + "(a|a)*$", regex=True)
    assert resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss <= max(before, 400 * 1024)
    assert repo.search(r"a!$", regex=True)


def test_a_killed_search_is_not_an_empty_result(repo, monkeypatch):
    killed = SimpleNamespace(returncode=-9, stdout=b"")
    monkeypatch.setattr(repo, "_run", lambda *_, **__: killed)
    with pytest.raises(RepoError):
        repo.search("average")


def test_a_git_command_that_fails_or_hangs_is_an_error(repo, monkeypatch):
    with pytest.raises(RepoError, match="git cat-file failed"):
        repo._git("cat-file", "-e", "0" * 40)

    def hang(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr("wisdom.repo.subprocess.run", hang)
    with pytest.raises(RepoError, match="git diff timed out"):
        _ = repo.files


def test_needs_full_local_shas(checkout):
    path, base, _ = checkout
    with pytest.raises(RepoError, match="full commit"):
        Repo(path, "main", base)
    with pytest.raises(RepoError, match="not available"):
        Repo(path, base, "0" * 40)


def test_repeated_code_anchors_to_the_copy_that_changed(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    old = "def a(x):\n    return x.value\n"
    base = commit(tmp_path, {"a.py": old})
    head = commit(tmp_path, {"a.py": old + "\n\ndef b(x):\n    return x.value\n"})
    found = Repo(tmp_path, base, head).locate("a.py", "return x.value")
    assert found
    assert found.start == 6


@pytest.fixture
def twins(tmp_path):
    """The same function three times; only a later line changes."""
    git(tmp_path, "init", "-q", "-b", "main")
    block = "def same(x):\n    return x.value\n\n"
    base = commit(tmp_path, {"a.py": block * 3 + "last = 1\nkeep = 1\n"})
    head = commit(tmp_path, {"a.py": block * 3 + "last = 2\nkeep = 1\n"})
    return Repo(tmp_path, base, head)


@pytest.mark.parametrize(("near", "line"), [(1, 2), (3, 2), (4, 5), (6, 5), (7, 8), (50, 8)])
def test_repeated_code_is_found_nearest_the_reported_line(twins, near, line):
    found = twins.locate("a.py", "return x.value", near)
    assert (found.start, found.end) == (line, line)


def test_a_quote_may_have_blank_edges_and_several_lines(twins):
    found = twins.locate("a.py", "\n\n  def same(x):\n return   x.value\n\n", 5)
    assert (found.start, found.end, found.whole_lines) == (4, 5, True)
    assert twins.locate("a.py", "def same(x):\n    return x.other") is None


def test_a_quote_must_identify_something(twins):
    assert quote_lines("}") == []
    assert quote_lines("ab)") == []
    assert quote_lines("abc") == ["abc"]
    # Part of a line counts only when it is long enough to mean something.
    assert twins.locate("a.py", "return x.val")
    assert twins.locate("a.py", "return x.va") is None
    assert twins.locate("a.py", "def same(x\nreturn x.val") is None


def test_only_the_changed_lines_themselves_count_as_changed(twins):
    assert twins.quotes_change("a.py", "last = 2")
    assert twins.quotes_change("a.py", "last = 1")
    assert not twins.quotes_change("a.py", "keep = 1")
    assert not twins.quotes_change("a.py", "return x.value")
    assert not twins.quotes_change("missing.py", "last = 2")


def test_a_hunk_ends_where_it_ends(twins):
    hunk = twins.files["a.py"].hunks[0]
    last = hunk.start + hunk.length - 1
    assert twins.files["a.py"].commentable(last, last)
    assert not twins.files["a.py"].commentable(last, last + 1)


def test_removed_code_touches_only_its_neighbours(repo):
    diff = repo.files["shop/pricing.py"]  # two lines were removed just before line 6
    assert diff.touches(5, 5)
    assert not diff.touches(4, 4)


def test_code_beside_an_added_line_is_not_changed(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    base = commit(tmp_path, {"a.py": "before = 1\nafter = 1\n"})
    head = commit(tmp_path, {"a.py": "before = 1\nadded = 1\nafter = 1\n"})
    repo = Repo(tmp_path, base, head)
    assert not repo.quotes_change("a.py", "before = 1")
    assert repo.quotes_change("a.py", "added = 1")
    assert not repo.quotes_change("a.py", "after = 1")


def test_git_gets_no_secrets_and_a_time_limit(monkeypatch, repo):
    for name in ("FAKE_API_KEY", "GITHUB_TOKEN", "GIT_DIR", "GIT_EXTERNAL_DIFF"):
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("HOME", "/home/me")
    calls = []
    run = subprocess.run

    def spy(cmd, **options):
        calls.append(options)
        return run(cmd, **options)

    monkeypatch.setattr("wisdom.repo.subprocess.run", spy)
    repo.search("discount")
    [options] = calls
    assert "secret" not in options["env"].values()
    assert (options["env"]["PATH"], options["env"]["HOME"]) == (os.environ["PATH"], "/home/me")
    # A command that waits for a password would hang the whole review.
    assert options["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert options["timeout"] > 0


@pytest.mark.parametrize(
    ("path", "line", "real"),
    [
        ("shop/pricing.py", 10, True),
        ("shop/pricing.py", 0, True),  # about the whole file
        ("shop/pricing.py", 11, False),
        ("shop/cart.py", 5, True),  # not changed here
        ("shop/cart.py", 6, False),
        ("docs/old.md", 1, True),  # deleted
        ("docs/old.md", 2, False),
        ("shop/nowhere.py", 1, False),
    ],
)
def test_whether_a_finding_points_at_a_real_place(repo, path, line, real):
    assert repo.has(path, line) is real


def test_whether_a_file_changed_since_an_earlier_commit(repo):
    assert repo.changed_since(repo.base, "shop/pricing.py")
    assert repo.changed_since(repo.base, "docs/old.md")  # deleted
    assert not repo.changed_since(repo.base, "shop/cart.py")
    assert not repo.changed_since(repo.head, "shop/pricing.py")
    assert not repo.changed_since("d" * 40, "shop/pricing.py")  # lost in a force push
    assert not repo.changed_since("--all", "shop/pricing.py")


def test_what_changed_since_an_earlier_commit(repo):
    changes = repo.changes_since(repo.base, "shop/pricing.py")
    assert "+def average(items):" in changes.splitlines()
    assert "shop/cart.py" not in changes
    assert repo.changes_since(repo.head, "shop/pricing.py") == ""
    assert repo.changes_since("d" * 40, "shop/pricing.py") is None  # lost in a force push
    assert repo.changes_since("--all", "shop/pricing.py") is None
    assert "deleted file" in repo.changes_since(repo.base, "docs/old.md")


def test_changes_that_are_not_utf_8_can_still_be_shown(tmp_path):
    git(tmp_path, "init", "-q")
    base = commit(tmp_path, {"a.py": "x = 1\n"})
    (tmp_path / "a.py").write_bytes(b"x = '\xe9'\n")
    git(tmp_path, "commit", "-qam", "latin-1")
    repo = Repo(tmp_path, base, git(tmp_path, "rev-parse", "HEAD").strip())
    changes = repo.changes_since(base, "a.py")
    assert changes
    assert "+x = '\ufffd'" in changes


def test_making_a_script_executable_counts_as_a_change(tmp_path):
    git(tmp_path, "init", "-q")
    base = commit(tmp_path, {"run.sh": "true\n", "other.sh": "true\n"})
    git(tmp_path, "update-index", "--chmod=+x", "run.sh")
    git(tmp_path, "commit", "-q", "-m", "mode")
    repo = Repo(tmp_path, base, git(tmp_path, "rev-parse", "HEAD").strip())
    assert repo.changed_since(base, "run.sh")
    assert not repo.changed_since(base, "other.sh")


def test_removed_lines_and_old_names_are_real_places(tmp_path):
    git(tmp_path, "init", "-q")
    text = "".join(f"line number {i}\n" for i in range(20))
    base = commit(tmp_path, {"old.py": text, "cut.py": text, "logo.png": "\0"})
    after = {"new.py": text, "cut.py": "line number 0\n", "logo.png": "\0\0"}
    head = commit(tmp_path, after, remove=("old.py",))
    repo = Repo(tmp_path, base, head)
    for path in ("old.py", "new.py", "cut.py"):
        assert repo.has(path, 20)
        assert not repo.has(path, 21)
    assert repo.has("logo.png", 1)  # changed, but there are no lines to count
