"""Tests for the build skill's worktree.py, run as a subprocess against a temp repo."""

import json
import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "persona/skills/build/scripts/worktree.py"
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


TODAY = date.today().strftime("%y%m%d")
BRANCH = f"archie/{TODAY}-demo"


@pytest.fixture
def brain(tmp_path: Path) -> Path:
    return tmp_path / "brain"


def run_script(*args: str, env: dict, ok: bool = True) -> dict:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env={**os.environ, **GIT_ENV, **env},
    )
    assert (proc.returncode == 0) is ok, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


@pytest.fixture
def worktree_py(brain: Path):
    def run(*args: str, ok: bool = True) -> dict:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env={**os.environ, **GIT_ENV, "ARCHIE_BRAIN_DIR": str(brain)},
        )
        assert (proc.returncode == 0) is ok, proc.stdout + proc.stderr
        return json.loads(proc.stdout)

    return run


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git("init", "-q", "-b", "main", cwd=root)
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    git("add", "README.md", cwd=root)
    git("commit", "-q", "-m", "init", cwd=root)
    return root


@pytest.fixture
def start(repo: Path, worktree_py):
    def run(slug: str = "demo") -> dict:
        return worktree_py("start", "--repo", str(repo), "--slug", slug)

    return run


def test_start_records_the_base_and_creates_the_plan_in_the_brain(repo: Path, brain: Path, start):
    (repo / "notes.txt").write_text("uncommitted\n", encoding="utf-8")
    head = git("rev-parse", "HEAD", cwd=repo)

    started = start()

    wt = Path(started["worktree"])
    plan = Path(started["plan_path"])
    assert started["branch"] == BRANCH
    assert wt == repo / ".git" / "build-worktrees" / f"{TODAY}-demo"
    assert git("symbolic-ref", "--short", "HEAD", cwd=wt) == BRANCH
    assert (started["base_branch"], started["base_sha"]) == ("main", head)
    assert git("config", "--get", f"branch.{BRANCH}.workbase", cwd=repo) == f"main {head}"
    assert plan == brain / "plans" / "repo" / f"{TODAY}-demo.md"
    assert plan.is_file() and plan.read_text(encoding="utf-8") == ""
    assert (started["plan_exists"], started["status"], started["pr"]) == (True, "planning", None)
    assert started["uncommitted"] == ["?? notes.txt"]
    assert not (wt / "notes.txt").exists()


def test_plans_are_grouped_by_repo_and_never_overwritten(
    repo: Path, tmp_path: Path, brain: Path, worktree_py, start
):
    def new_repo(path: Path) -> Path:
        path.mkdir(parents=True)
        git("init", "-q", "-b", "main", cwd=path)
        git("commit", "-q", "--allow-empty", "-m", "init", cwd=path)
        return path

    start()
    other = worktree_py("start", "--repo", str(new_repo(tmp_path / "api")), "--slug", "demo")
    clash = new_repo(tmp_path / "elsewhere" / "repo")
    failed = worktree_py("start", "--repo", str(clash), "--slug", "demo", ok=False)

    assert Path(other["plan_path"]) == brain / "plans" / "api" / f"{TODAY}-demo.md"
    assert "plan file already exists" in failed["error"]
    assert not git("branch", "--list", BRANCH, cwd=clash)


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"ARCHIE_HOME_DIR": "{tmp}/home"}, "{tmp}/home/brain/plans"),
        ({"ARCHIE_HOME_DIR": "{tmp}/home", "ARCHIE_BRAIN_DIR": "mine"}, "{tmp}/home/mine/plans"),
    ],
)
def test_the_plans_root_follows_the_brain(repo: Path, tmp_path: Path, env: dict, expected: str):
    env = {key: value.format(tmp=tmp_path) for key, value in env.items()}

    started = run_script("start", "--repo", str(repo), "--slug", "demo", env=env)

    assert Path(started["plan_path"]).parent == Path(expected.format(tmp=tmp_path)) / "repo"


def test_plans_dir_overrides_the_brain(repo: Path, tmp_path: Path, brain: Path):
    started = run_script(
        "start",
        "--repo",
        str(repo),
        "--slug",
        "demo",
        "--plans-dir",
        str(tmp_path / "p"),
        env={"ARCHIE_BRAIN_DIR": str(brain)},
    )

    assert Path(started["plan_path"]).parent == tmp_path / "p" / "repo"


def test_start_refuses_an_existing_build(start, worktree_py, repo: Path):
    start()

    failed = worktree_py("start", "--repo", str(repo), "--slug", "demo", ok=False)

    assert "use resume" in failed["error"]


def test_start_refuses_a_build_prefixed_branch_it_did_not_create(repo: Path, worktree_py):
    """Another tool's archie/ branch, with no plan entry, is not a build to resume."""
    git("branch", f"archie/{TODAY}-ci-cache", cwd=repo)

    failed = worktree_py("start", "--repo", str(repo), "--slug", "ci-cache", ok=False)

    assert f"is not a build: archie/{TODAY}-ci-cache; choose another slug" in failed["error"]


def test_resume_recreates_a_deleted_worktree_and_reports_a_lost_plan(
    repo: Path, start, worktree_py
):
    started = start()
    wt = Path(started["worktree"])
    (wt / "a.txt").write_text("work\n", encoding="utf-8")
    git("add", "a.txt", cwd=wt)
    git("commit", "-q", "-m", "feat: a", cwd=wt)
    shutil.rmtree(wt)
    Path(started["plan_path"]).unlink()

    resumed = worktree_py("resume", "--repo", str(repo), "--branch", BRANCH)

    assert resumed["recreated"] is True
    assert Path(resumed["worktree"]) == wt
    assert (wt / "a.txt").read_text(encoding="utf-8") == "work\n"
    assert resumed["base_sha"] == started["base_sha"]
    assert (resumed["plan_path"], resumed["plan_exists"]) == (started["plan_path"], False)


def test_resume_refuses_a_branch_that_is_not_a_build(repo: Path, worktree_py):
    git("branch", "archie/251001-other", cwd=repo)

    for branch in ("archie/251001-other", "main"):
        failed = worktree_py("resume", "--repo", str(repo), "--branch", branch, ok=False)
        assert "no such build branch" in failed["error"]
    assert not (repo / ".git" / "build-worktrees" / "251001-other").exists()


def test_set_records_status_and_pr_where_list_and_resume_read_them(repo: Path, start, worktree_py):
    start()
    url = "https://github.com/o/r/pull/7"

    updated = worktree_py(
        "set", "--repo", str(repo), "--branch", BRANCH, "--status", "done", "--pr", url
    )
    resumed = worktree_py("resume", "--repo", str(repo), "--branch", BRANCH)

    assert (updated["status"], updated["pr"]) == ("done", url)
    assert (resumed["status"], resumed["pr"]) == ("done", url)


def test_set_rejects_an_unknown_status(repo: Path, start):
    start()
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "set", "--repo", str(repo), "--branch", BRANCH]
        + ["--status", "merged"],
        capture_output=True,
        text=True,
    )

    assert proc.returncode != 0


def test_list_reports_builds_only(repo: Path, start, worktree_py):
    started = start()
    worktree_py("remove", "--repo", str(repo), "--worktree", started["worktree"])
    git("branch", "archie/251001-ci-cache", cwd=repo)

    listed = worktree_py("list", "--repo", str(repo))

    assert [b["branch"] for b in listed["builds"]] == [BRANCH]
    build = listed["builds"][0]
    assert build["worktree"] is None
    assert (build["plan_path"], build["plan_exists"]) == (started["plan_path"], True)
    assert build["status"] == "planning"


def test_remove_deletes_named_leftovers_and_keeps_the_branch(repo: Path, start, worktree_py):
    wt = Path(start()["worktree"])
    cache = wt / "__pycache__"
    cache.mkdir()
    (cache / "a.pyc").write_bytes(b"\x00")
    (wt / ".env").write_text("copied\n", encoding="utf-8")

    removed = worktree_py(
        "remove",
        "--repo",
        str(repo),
        "--worktree",
        str(wt),
        "--leftover",
        ".env",
        "--leftover",
        "__pycache__/",
    )

    assert sorted(removed["deleted_leftovers"]) == [".env", "__pycache__/a.pyc"]
    assert not wt.exists()
    assert git("branch", "--list", BRANCH, cwd=repo)


def test_start_leaves_no_branch_when_the_plan_file_cannot_be_created(repo: Path, tmp_path: Path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("", encoding="utf-8")

    failed = run_script(
        "start",
        "--repo",
        str(repo),
        "--slug",
        "demo",
        "--plans-dir",
        str(blocker),
        env={},
        ok=False,
    )

    assert "can't create the plan file" in failed["error"]
    assert not git("branch", "--list", BRANCH, cwd=repo)
    assert not (repo / ".git" / "build-worktrees" / f"{TODAY}-demo").exists()


def test_remove_deletes_a_nested_repository_named_as_a_leftover(repo: Path, start, worktree_py):
    """git lists a nested repo as one directory entry, not as its files."""
    wt = Path(start()["worktree"])
    dep = wt / "dep"
    dep.mkdir()
    git("init", "-q", cwd=dep)
    (dep / "x.txt").write_text("x\n", encoding="utf-8")

    removed = worktree_py("remove", "--repo", str(repo), "--worktree", str(wt), "--leftover", "dep")

    assert removed["deleted_leftovers"] == ["dep/"]
    assert not wt.exists()


def test_remove_refuses_the_main_checkout_before_deleting_anything(repo: Path, start, worktree_py):
    start()
    (repo / "stuff").mkdir()
    (repo / "stuff" / "notes.txt").write_text("mine\n", encoding="utf-8")

    failed = worktree_py(
        "remove", "--repo", str(repo), "--worktree", str(repo), "--leftover", "stuff", ok=False
    )

    assert "main checkout" in failed["error"]
    assert (repo / "stuff" / "notes.txt").read_text(encoding="utf-8") == "mine\n"


def test_remove_keeps_a_worktree_with_other_untracked_files(repo: Path, start, worktree_py):
    wt = Path(start()["worktree"])
    (wt / "stray.txt").write_text("x\n", encoding="utf-8")

    failed = worktree_py("remove", "--repo", str(repo), "--worktree", str(wt), ok=False)

    assert "stray.txt" in failed["error"]
    assert wt.exists()


def test_a_relative_plans_dir_is_recorded_absolute(repo: Path, tmp_path: Path):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "start", "--repo", str(repo), "--slug", "demo"]
        + ["--plans-dir", "rel"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={**os.environ, **GIT_ENV},
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout)["plan_path"] == str(
        tmp_path / "rel" / "repo" / f"{TODAY}-demo.md"
    )


def test_a_build_started_from_a_linked_worktree_uses_the_repo_name(
    repo: Path, tmp_path: Path, brain: Path, worktree_py
):
    linked = tmp_path / "elsewhere"
    git("worktree", "add", "-q", "-b", "side", str(linked), cwd=repo)

    started = worktree_py("start", "--repo", str(linked), "--slug", "demo")

    assert Path(started["plan_path"]).parent == brain / "plans" / "repo"
