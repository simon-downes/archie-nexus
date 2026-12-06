"""Tests for the work skills' worktree.py and raise-pr's pr.py, run as subprocesses.

pr.py is exercised only up to the point where it would call GitHub (the outcomes it
returns before then, "no remote" and "no change", and its errors), and for ``ci`` against
a fake ``gh`` on PATH.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SKILLS = Path(__file__).parents[1] / "persona/skills"
SCRIPTS = {"worktree.py": SKILLS / "work/scripts", "pr.py": SKILLS / "raise-pr/scripts"}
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


def script(name: str, *args: str, ok: bool = True, env: dict | None = None) -> dict:
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS[name] / name), *args],
        capture_output=True,
        text=True,
        env={**os.environ, **GIT_ENV, **(env or {})},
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


def open_pr(wt: Path, tmp_path: Path, *extra: str, ok: bool = True) -> dict:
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
        *extra,
        ok=ok,
    )


def add_origin(repo: Path, tmp_path: Path) -> Path:
    bare = tmp_path / "origin.git"
    git("init", "-q", "--bare", str(bare), cwd=tmp_path)
    git("remote", "add", "origin", str(bare), cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    return bare


def test_pr_open_without_a_remote_reports_no_remote_on_any_branch(repo: Path, tmp_path: Path):
    git("switch", "-q", "-c", "fix/typo", cwd=repo)

    opened = open_pr(repo, tmp_path)

    assert opened["outcome"] == "no remote"
    assert opened["branch"] == "fix/typo"


def test_pr_open_uses_the_base_a_work_worktree_recorded(repo: Path, tmp_path: Path):
    add_origin(repo, tmp_path)
    started = start(repo)

    opened = open_pr(Path(started["worktree"]), tmp_path)

    assert opened["outcome"] == "no change"
    assert (opened["base_branch"], opened["base_sha"]) == ("main", started["base_sha"])


def test_pr_open_finds_the_base_sha_from_the_remote_with_base(repo: Path, tmp_path: Path):
    add_origin(repo, tmp_path)
    main_sha = git("rev-parse", "HEAD", cwd=repo)
    git("switch", "-q", "-c", "fix/typo", cwd=repo)

    opened = open_pr(repo, tmp_path, "--base", "main")

    assert opened["outcome"] == "no change"
    assert (opened["base_branch"], opened["base_sha"]) == ("main", main_sha)


def test_pr_open_refuses_a_base_that_is_not_on_the_remote(repo: Path, tmp_path: Path):
    add_origin(repo, tmp_path)
    git("switch", "-q", "-c", "fix/typo", cwd=repo)

    failed = open_pr(repo, tmp_path, "--base", "develop", ok=False)

    assert "develop is not on origin" in failed["error"]


def test_pr_open_refuses_to_propose_a_base_branch(repo: Path, tmp_path: Path):
    failed = open_pr(repo, tmp_path, ok=False)

    assert "main is a base branch" in failed["error"]


def test_pr_open_refuses_a_detached_head(repo: Path, tmp_path: Path):
    git("switch", "-q", "--detach", cwd=repo)

    failed = open_pr(repo, tmp_path, ok=False)

    assert "detached" in failed["error"]


def test_pr_push_refuses_main(repo: Path, tmp_path: Path):
    add_origin(repo, tmp_path)

    failed = script("pr.py", "push", "--worktree", str(repo), ok=False)

    assert "main is a base branch" in failed["error"]


FAKE_GH = """#!/bin/sh
# A stand-in for gh. `pr checks` reports no checks on the first plain call (or on every
# call with FAKE_GH_NO_CHECKS=always), then passing checks.
calls="$FAKE_GH_DIR/calls"
echo "$*" >> "$calls"
case "$*" in
  "auth status"*) exit 0 ;;
  "repo view"*) printf '{"defaultBranchRef": {"name": "%s"}}\n' "$FAKE_GH_DEFAULT" ;;
  *--json*) echo '[{"name": "Tests", "state": "SUCCESS", "bucket": "pass", "link": ""}]' ;;
  *--watch*) echo "Tests pass" ;;
  *)
    if [ "$FAKE_GH_NO_CHECKS" = always ] || [ "$(grep -c . "$calls")" -le 1 ]; then
      echo "no checks reported on the branch" >&2
      exit 1
    fi
    echo "Tests pending" ;;
esac
"""
URL = "https://github.com/o/r/pull/1"


@pytest.fixture
def fake_gh(repo: Path, tmp_path: Path) -> dict:
    """Point origin at a GitHub URL and put a fake gh first on PATH; returns the env."""
    git("remote", "add", "origin", "https://github.com/o/r.git", cwd=repo)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    return {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_GH_DIR": str(tmp_path),
        "FAKE_GH_DEFAULT": "trunk",
    }


def ci(repo: Path, env: dict, *extra: str) -> dict:
    return script("pr.py", "ci", "--worktree", str(repo), "--url", URL, *extra, env=env)


def test_pr_ci_waits_for_checks_to_register(repo: Path, tmp_path: Path, fake_gh: dict):
    """Right after a push GitHub reports no checks; that must not read as "none"."""
    git("switch", "-q", "-c", "fix/typo", cwd=repo)

    waited = ci(repo, fake_gh, "--settle", "5")

    assert waited == {"url": URL, "result": "passed", "checks": 1}
    assert (tmp_path / "calls").read_text(encoding="utf-8").count("pr checks") == 4


def test_pr_ci_reports_none_once_settle_runs_out(repo: Path, fake_gh: dict):
    git("switch", "-q", "-c", "fix/typo", cwd=repo)

    waited = ci(repo, {**fake_gh, "FAKE_GH_NO_CHECKS": "always"}, "--settle", "0.5")

    assert waited == {"url": URL, "result": "none"}


def test_pr_push_refuses_the_default_branch_from_github(repo: Path, fake_gh: dict):
    """Without origin/HEAD locally, push asks GitHub for the default branch."""
    git("switch", "-q", "-c", "trunk", cwd=repo)

    failed = script("pr.py", "push", "--worktree", str(repo), ok=False, env=fake_gh)

    assert "trunk is a base branch" in failed["error"]


def test_pr_open_refuses_the_default_branch_from_github(repo: Path, tmp_path: Path, fake_gh: dict):
    git("switch", "-q", "-c", "trunk", cwd=repo)
    body = tmp_path / "body.md"
    body.write_text("Why.\n", encoding="utf-8")

    failed = script(
        "pr.py",
        "open",
        "--worktree",
        str(repo),
        "--title",
        "feat: demo",
        "--body-file",
        str(body),
        ok=False,
        env=fake_gh,
    )

    assert "trunk is a base branch" in failed["error"]


def test_pr_open_names_a_base_with_no_shared_history(repo: Path, tmp_path: Path):
    add_origin(repo, tmp_path)
    git("switch", "-q", "--orphan", "fresh", cwd=repo)
    git("commit", "-q", "--allow-empty", "-m", "start", cwd=repo)

    failed = open_pr(repo, tmp_path, "--base", "main", ok=False)

    assert "fresh shares no history with origin/main" in failed["error"]
