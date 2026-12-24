import pytest

from wisdom.repo import Repo, RepoError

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


def test_search(repo):
    assert repo.search("average") == ["shop/pricing.py:9:def average(items):"]
    assert repo.search("disc.*nt", regex=True, prefix="shop/cart.py")
    assert repo.search("-e --help") == []
    with pytest.raises(RepoError):
        repo.search("(", regex=True)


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
