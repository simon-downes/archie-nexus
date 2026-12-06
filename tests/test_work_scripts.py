"""Tests for the work skills' worktree.py and pr.py, run as subprocesses against temp repos.

pr.py is exercised only up to the point where it would call GitHub: the outcomes it
returns before then ("no remote", "no change") and its errors.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[1] / "persona/skills/work/scripts"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def git(*args: str, cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, **GIT_ENV},
    )
    return proc.stdout.strip()


def script(name: str, *args: str, ok: bool = True) -> dict:
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        capture_output=True,
        text=True,
        env={**os.environ, **GIT_ENV},
    )
    assert (proc.returncode == 0) is ok, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git("init", "-q", "-b", "main", cwd=root)
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    git("add", "README.md", cwd=root)
    git("commit", "-q", "-m", "init", cwd=root)
    return root


def start(repo: Path, slug: str = "demo") -> dict:
    return script("worktree.py", "start", "--repo", str(repo), "--slug", slug)


def test_start_creates_work_branch_and_records_base(repo: Path):
    (repo / "notes.txt").write_text("uncommitted\n", encoding="utf-8")
    head = git("rev-parse", "HEAD", cwd=repo)

    started = start(repo)

    wt = Path(started["worktree"])
    assert started["branch"] == "work/demo"
    assert wt == repo / ".git" / "work-worktrees" / "demo"
    assert git("symbolic-ref", "--short", "HEAD", cwd=wt) == "work/demo"
    assert (started["base_branch"], started["base_sha"]) == ("main", head)
    assert git("config", "--get", "branch.work/demo.workbase", cwd=repo) == f"main {head}"
    assert started["uncommitted"] == ["?? notes.txt"]
    assert not (wt / "notes.txt").exists()


def test_start_refuses_an_existing_slug(repo: Path):
    start(repo)

    failed = script("worktree.py", "start", "--repo", str(repo), "--slug", "demo", ok=False)

    assert "already exists" in failed["error"]


def test_resume_recreates_a_deleted_worktree_with_the_same_base(repo: Path):
    started = start(repo)
    wt = Path(started["worktree"])
    (wt / "a.txt").write_text("work\n", encoding="utf-8")
    git("add", "a.txt", cwd=wt)
    git("commit", "-q", "-m", "feat: a", cwd=wt)
    shutil.rmtree(wt)

    resumed = script("worktree.py", "resume", "--repo", str(repo), "--branch", "work/demo")

    assert resumed["recreated"] is True
    assert Path(resumed["worktree"]) == wt
    assert (wt / "a.txt").read_text(encoding="utf-8") == "work\n"
    assert resumed["base_sha"] == started["base_sha"]


def test_resume_without_a_recorded_base_changes_nothing(repo: Path):
    git("branch", "work/other", cwd=repo)

    failed = script(
        "worktree.py", "resume", "--repo", str(repo), "--branch", "work/other", ok=False
    )

    assert "no recorded base" in failed["error"]
    assert not (repo / ".git" / "work-worktrees" / "other").exists()


def test_resume_rejects_a_branch_that_is_not_work(repo: Path):
    failed = script("worktree.py", "resume", "--repo", str(repo), "--branch", "main", ok=False)

    assert "no such work branch" in failed["error"]


def test_remove_deletes_named_leftovers_and_keeps_the_branch(repo: Path):
    wt = Path(start(repo)["worktree"])
    (wt / ".env").write_text("copied\n", encoding="utf-8")

    removed = script(
        "worktree.py", "remove", "--repo", str(repo), "--worktree", str(wt), "--leftover", ".env"
    )

    assert removed["deleted_leftovers"] == [".env"]
    assert not wt.exists()
    assert git("branch", "--list", "work/demo", cwd=repo)


def test_remove_accepts_a_leftover_directory(repo: Path):
    """`git status --short` shows a new directory, not its files, so implement records that."""
    wt = Path(start(repo)["worktree"])
    cache = wt / "__pycache__"
    cache.mkdir()
    (cache / "a.pyc").write_bytes(b"\x00")
    (cache / "b.pyc").write_bytes(b"\x00")

    removed = script(
        "worktree.py",
        "remove",
        "--repo",
        str(repo),
        "--worktree",
        str(wt),
        "--leftover",
        "__pycache__/",
    )

    assert sorted(removed["deleted_leftovers"]) == ["__pycache__/a.pyc", "__pycache__/b.pyc"]
    assert not wt.exists()


def test_remove_refuses_the_main_checkout_before_deleting_anything(repo: Path):
    start(repo)
    (repo / "stuff").mkdir()
    (repo / "stuff" / "notes.txt").write_text("mine\n", encoding="utf-8")

    failed = script(
        "worktree.py",
        "remove",
        "--repo",
        str(repo),
        "--worktree",
        str(repo),
        "--leftover",
        "stuff",
        ok=False,
    )

    assert "main checkout" in failed["error"]
    assert (repo / "stuff" / "notes.txt").read_text(encoding="utf-8") == "mine\n"


def test_remove_keeps_a_worktree_with_other_untracked_files(repo: Path):
    wt = Path(start(repo)["worktree"])
    (wt / "stray.txt").write_text("x\n", encoding="utf-8")

    failed = script("worktree.py", "remove", "--repo", str(repo), "--worktree", str(wt), ok=False)

    assert "stray.txt" in failed["error"]
    assert wt.exists()


def open_pr(wt: Path, tmp_path: Path, ok: bool = True) -> dict:
    body = tmp_path / "body.md"
    body.write_text("Why and what.\n", encoding="utf-8")
    return script(
        "pr.py",
        "open",
        "--worktree",
        str(wt),
        "--title",
        "feat: demo",
        "--body-file",
        str(body),
        ok=ok,
    )


def test_pr_open_without_a_remote_reports_no_remote(repo: Path, tmp_path: Path):
    started = start(repo)

    opened = open_pr(Path(started["worktree"]), tmp_path)

    assert opened["outcome"] == "no remote"
    assert (opened["base_branch"], opened["base_sha"]) == ("main", started["base_sha"])


def test_pr_open_with_no_commits_reports_no_change(repo: Path, tmp_path: Path):
    bare = tmp_path / "origin.git"
    git("init", "-q", "--bare", str(bare), cwd=tmp_path)
    git("remote", "add", "origin", str(bare), cwd=repo)
    wt = Path(start(repo)["worktree"])

    opened = open_pr(wt, tmp_path)

    assert opened["outcome"] == "no change"
    assert opened["remote"] == "origin"


def test_pr_open_refuses_a_branch_that_is_not_work(repo: Path, tmp_path: Path):
    failed = open_pr(repo, tmp_path, ok=False)

    assert "not on a work branch" in failed["error"]


def test_pr_open_needs_a_recorded_base(repo: Path, tmp_path: Path):
    git("switch", "-q", "-c", "work/manual", cwd=repo)

    failed = open_pr(repo, tmp_path, ok=False)

    assert "no recorded base" in failed["error"]
