"""The build skill's worktree.py and the raise-pr skill's pr.py against temp repos (plan 131 M6).

No network and no ``gh``: every pr.py path exercised here refuses or resolves before
it would ask GitHub, and the only remote is a local bare repository.
"""

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[1] / "skills"
WORKTREE = SKILLS / "build" / "scripts" / "worktree.py"
PR = SKILLS / "raise-pr" / "scripts" / "pr.py"


@pytest.fixture(autouse=True)
def isolated_git(tmp_path, monkeypatch):
    """Keep the user's git config (hooks, signing, default branch) out of the tests."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "Test")
    (root / "README.md").write_text("hello\n")
    git(root, "add", "README.md")
    git(root, "commit", "-q", "-m", "chore: first")
    return root


def run(script: Path, *args: str, cwd: Path | None = None) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(script), *args], cwd=cwd, capture_output=True, text=True
    )
    return proc.returncode, json.loads(proc.stdout)


def start(repo: Path, *extra: str) -> tuple[int, dict]:
    return run(WORKTREE, "start", "--repo", str(repo), *extra)


# ---------------------------------------------------------------------------
# worktree.py
# ---------------------------------------------------------------------------


def test_start_creates_the_task_branch_and_records_its_base(repo):
    (repo / "dirty.txt").write_text("not committed\n")
    code, out = start(repo, "--task", "7", "--slug", "x")

    assert code == 0, out
    head = git(repo, "rev-parse", "HEAD")
    worktree = Path(out["worktree"])
    assert out["branch"] == "task/7-x"
    assert out["task"] == "T-7"
    assert out["slug"] == "x"
    assert worktree == repo / ".git" / "task-worktrees" / "T-7"
    assert git(worktree, "branch", "--show-current") == "task/7-x"
    assert git(repo, "config", "--get", "branch.task/7-x.taskbase") == f"main {head}"
    assert (out["base_branch"], out["base_sha"]) == ("main", head)
    assert out["uncommitted"] == ["?? dirty.txt"]
    assert out["initial_commit"] == []
    assert not (worktree / "dirty.txt").exists()
    assert (repo / "dirty.txt").exists()


def test_start_accepts_a_t_prefixed_id_and_a_stack_base(repo):
    assert start(repo, "--task", "7", "--slug", "first")[0] == 0
    code, out = start(repo, "--task", "T-7", "--slug", "second", "--base", "task/7-first")

    assert code == 0, out
    assert out["branch"] == "task/7-second"
    assert out["base_branch"] == "task/7-first"
    assert Path(out["worktree"]).name == "T-7-second"


def test_start_refuses_an_existing_branch_and_a_bad_task(repo):
    assert start(repo, "--task", "7", "--slug", "x")[0] == 0

    code, out = start(repo, "--task", "7", "--slug", "x")
    assert code == 1
    assert "use resume" in out["error"]

    code, out = start(repo, "--task", "seven", "--slug", "y")
    assert code == 1
    assert "task id" in out["error"]


def test_resume_finds_the_branch_by_task_and_recreates_a_deleted_worktree(repo):
    _, started = start(repo, "--task", "7", "--slug", "x")

    code, out = run(WORKTREE, "resume", "--repo", str(repo), "--task", "7")
    assert code == 0, out
    assert (out["branch"], out["worktree"], out["recreated"]) == (
        "task/7-x",
        started["worktree"],
        False,
    )

    shutil.rmtree(started["worktree"])
    code, out = run(WORKTREE, "resume", "--repo", str(repo), "--task", "T-7")
    assert code == 0, out
    assert out["recreated"] is True
    assert git(Path(out["worktree"]), "branch", "--show-current") == "task/7-x"


def test_resume_by_task_needs_one_branch(repo):
    code, out = run(WORKTREE, "resume", "--repo", str(repo), "--task", "8")
    assert code == 1
    assert "no branch for T-8" in out["error"]

    start(repo, "--task", "8", "--slug", "a")
    start(repo, "--task", "8", "--slug", "b")
    code, out = run(WORKTREE, "resume", "--repo", str(repo), "--task", "8")
    assert code == 1
    assert "--branch" in out["error"]

    code, out = run(WORKTREE, "resume", "--repo", str(repo), "--branch", "task/8-b")
    assert code == 0, out
    assert out["slug"] == "b"


def test_remove_refuses_a_dirty_worktree_and_the_main_checkout(repo):
    _, started = start(repo, "--task", "7", "--slug", "x")
    worktree = Path(started["worktree"])
    (worktree / "scratch.txt").write_text("work in progress\n")

    code, out = run(WORKTREE, "remove", "--repo", str(repo), "--worktree", str(worktree))
    assert code == 1
    assert "scratch.txt" in out["error"]
    assert worktree.exists()

    code, out = run(WORKTREE, "remove", "--repo", str(repo), "--worktree", str(repo))
    assert code == 1
    assert "main checkout" in out["error"]

    code, out = run(
        WORKTREE,
        "remove",
        "--repo",
        str(repo),
        "--worktree",
        str(worktree),
        "--leftover",
        "scratch.txt",
    )
    assert code == 0, out
    assert out["deleted_leftovers"] == ["scratch.txt"]
    assert not worktree.exists()
    assert git(repo, "branch", "--list", "task/7-x")  # the branch is kept


# ---------------------------------------------------------------------------
# pr.py
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pr():
    spec = importlib.util.spec_from_file_location("tasks_raise_pr_script", PR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def remote(repo, tmp_path) -> Path:
    """A local bare origin whose default branch is ``trunk``."""
    bare = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "branch", "trunk")
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "origin", "main", "trunk")
    git(repo, "fetch", "-q", "origin")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    return bare


def test_resolve_reads_the_base_that_worktree_start_recorded(repo, pr):
    _, started = start(repo, "--task", "7", "--slug", "x")
    info = pr.resolve(Path(started["worktree"]))

    assert info["branch"] == "task/7-x"
    assert (info["base_branch"], info["base_sha"]) == ("main", started["base_sha"])
    assert info["remote"] is None


def test_resolve_prefers_an_explicit_base_without_its_recorded_sha(repo, pr):
    _, started = start(repo, "--task", "7", "--slug", "x")
    info = pr.resolve(Path(started["worktree"]), "develop")

    assert (info["base_branch"], info["base_sha"]) == ("develop", None)


def test_resolve_without_a_recorded_base_leaves_it_unknown(repo, pr):
    git(repo, "switch", "-q", "-c", "fix/plain")
    info = pr.resolve(repo)

    assert (info["branch"], info["base_branch"], info["base_sha"]) == ("fix/plain", None, None)


def test_refuse_base_branch_covers_the_base_protected_and_default_branches(pr):
    def refused(branch, base=None, *others):
        info = {"branch": branch, "base_branch": base}
        try:
            pr.refuse_base_branch(info, *others)
        except pr.ScriptError:
            return True
        return False

    assert refused("main")
    assert refused("master")
    assert refused("develop", "develop")
    assert refused("trunk", None, "trunk")
    assert not refused("task/7-x", "main", "trunk")


def test_open_refuses_the_base_branch_before_pushing(repo, remote, tmp_path):
    body = tmp_path / "body.md"
    body.write_text("Why.\n")
    code, out = run(
        PR, "open", "--worktree", str(repo), "--title", "fix: x", "--body-file", str(body)
    )

    assert code == 1
    assert "main is a base branch" in out["error"]
    assert "pushed" not in out


def test_push_refuses_the_recorded_base_and_the_default_branch(repo, remote):
    code, out = run(PR, "push", "--worktree", str(repo))
    assert code == 1
    assert "main is a base branch" in out["error"]

    git(repo, "switch", "-q", "trunk")
    code, out = run(PR, "push", "--worktree", str(repo))
    assert code == 1
    assert "trunk is a base branch" in out["error"]


def test_push_sends_a_task_branch_to_its_remote(repo, remote):
    git(repo, "switch", "-q", "trunk")
    _, started = start(repo, "--task", "7", "--slug", "x")
    worktree = Path(started["worktree"])
    assert started["base_branch"] == "trunk"
    (worktree / "change.txt").write_text("change\n")
    git(worktree, "add", "change.txt")
    git(worktree, "commit", "-q", "-m", "feat: change")

    code, out = run(PR, "push", "--worktree", str(worktree))
    assert code == 0, out
    assert out["pushed"] is True
    assert git(remote, "rev-parse", "task/7-x") == git(worktree, "rev-parse", "HEAD")
