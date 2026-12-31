"""Tests for the raise-pr skill's pr.py, run as a subprocess against a temp repo.

pr.py is exercised only up to the point where it would call GitHub (the outcomes it
returns before then, "no remote" and "no change", and its errors), and for ``ci`` against
a fake ``gh`` on PATH.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "persona/skills/raise-pr/scripts/pr.py"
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


def pr_py(*args: str, ok: bool = True, env: dict | None = None) -> dict:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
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


def worktree_with_recorded_base(repo: Path, tmp_path: Path) -> tuple[Path, str]:
    """Check out a new branch in a linked worktree and record its base, as build does."""
    wt = tmp_path / "wt"
    base_sha = git("rev-parse", "HEAD", cwd=repo)
    git("worktree", "add", "-q", "-b", "archie/261229-demo", str(wt), base_sha, cwd=repo)
    git("config", "branch.archie/261229-demo.workbase", f"main {base_sha}", cwd=repo)
    return wt, base_sha


def open_pr(wt: Path, tmp_path: Path, *extra: str, ok: bool = True) -> dict:
    body = tmp_path / "body.md"
    body.write_text("Why and what.\n", encoding="utf-8")
    return pr_py(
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


def test_pr_open_uses_the_base_recorded_in_git_config(repo: Path, tmp_path: Path):
    add_origin(repo, tmp_path)
    wt, base_sha = worktree_with_recorded_base(repo, tmp_path)

    opened = open_pr(wt, tmp_path)

    assert opened["outcome"] == "no change"
    assert (opened["base_branch"], opened["base_sha"]) == ("main", base_sha)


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

    failed = pr_py("push", "--worktree", str(repo), ok=False)

    assert "main is a base branch" in failed["error"]


@pytest.mark.parametrize("branch", ["develop", "release/1.2"])
def test_pr_push_refuses_a_shared_branch(repo: Path, tmp_path: Path, branch: str):
    add_origin(repo, tmp_path)
    git("switch", "-q", "-c", branch, cwd=repo)

    failed = pr_py("push", "--worktree", str(repo), ok=False)

    assert f"{branch} is a base branch" in failed["error"]


FAKE_GH = """#!/bin/sh
# A stand-in for gh. `pr checks` reports no checks on the first plain call (or on every
# call with FAKE_GH_NO_CHECKS=always), then passing checks. `pr-artifact` exists once
# `extension install` has run (which fails with FAKE_GH_INSTALL=fail).
calls="$FAKE_GH_DIR/calls"
echo "$*" >> "$calls"
case "$*" in
  "auth status"*) exit 0 ;;
  "repo view"*) printf '{"defaultBranchRef": {"name": "%s"}}\n' "$FAKE_GH_DEFAULT" ;;
  "pr-artifact --help"*)
    [ -f "$FAKE_GH_DIR/extension" ] && exit 0
    echo 'unknown command "pr-artifact" for "gh"' >&2
    exit 1 ;;
  "extension install"*)
    [ "$FAKE_GH_INSTALL" = fail ] && { echo "HTTP 403" >&2; exit 1; }
    touch "$FAKE_GH_DIR/extension" ;;
  "pr-artifact publish"*)
    [ "$FAKE_GH_PUBLISH" = fail ] && { echo "artifacts are not enabled" >&2; exit 1; }
    echo "created Plan" ;;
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
    return pr_py("ci", "--worktree", str(repo), "--url", URL, *extra, env=env)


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

    failed = pr_py("push", "--worktree", str(repo), ok=False, env=fake_gh)

    assert "trunk is a base branch" in failed["error"]


def test_pr_open_refuses_the_default_branch_from_github(repo: Path, tmp_path: Path, fake_gh: dict):
    git("switch", "-q", "-c", "trunk", cwd=repo)
    body = tmp_path / "body.md"
    body.write_text("Why.\n", encoding="utf-8")

    failed = pr_py(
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


def artifact(repo: Path, tmp_path: Path, env: dict, *extra: str, ok: bool = True) -> dict:
    plan = tmp_path / "plan.md"
    plan.write_text("# Plan\n", encoding="utf-8")
    return pr_py(
        "artifact",
        "--worktree",
        str(repo),
        "--url",
        URL,
        "--file",
        f"{plan}#Plan",
        *extra,
        ok=ok,
        env=env,
    )


def test_pr_artifact_installs_the_pinned_extension_once_and_publishes(
    repo: Path, tmp_path: Path, fake_gh: dict
):
    git("switch", "-q", "-c", "fix/typo", cwd=repo)

    first = artifact(repo, tmp_path, fake_gh)
    second = artifact(repo, tmp_path, fake_gh)

    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert (first["installed_extension"], second["installed_extension"]) == (True, False)
    assert [c for c in calls if c.startswith("extension")] == [
        "extension install github/gh-pr-artifact --pin v0.5.1"
    ]
    assert f"pr-artifact publish {URL} --repo o/r {tmp_path / 'plan.md'}#Plan" in calls
    assert first["output"] == "created Plan"


def test_pr_artifact_reports_a_failed_install(repo: Path, tmp_path: Path, fake_gh: dict):
    git("switch", "-q", "-c", "fix/typo", cwd=repo)

    failed = artifact(repo, tmp_path, {**fake_gh, "FAKE_GH_INSTALL": "fail"}, ok=False)

    assert "gh-pr-artifact extension is missing" in failed["error"]
    assert "HTTP 403" in failed["error"]


def test_pr_artifact_refuses_a_missing_file(repo: Path, fake_gh: dict):
    failed = pr_py(
        "artifact",
        "--worktree",
        str(repo),
        "--url",
        URL,
        "--file",
        "nope.md#Plan",
        ok=False,
        env=fake_gh,
    )

    assert "artifact file not found: nope.md#Plan" in failed["error"]


def test_pr_artifact_publishes_unassociated_and_reports_a_refusal(
    repo: Path, tmp_path: Path, fake_gh: dict
):
    git("switch", "-q", "-c", "fix/typo", cwd=repo)
    artifact(repo, tmp_path, fake_gh, "--any-commit")

    failed = artifact(repo, tmp_path, {**fake_gh, "FAKE_GH_PUBLISH": "fail"}, ok=False)

    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert [c for c in calls if c.startswith("pr-artifact publish")][0].endswith("#Plan --commit=")
    assert "artifacts are not enabled" in failed["error"]
    assert failed["installed_extension"] is False


def test_pr_artifact_resolves_a_relative_file_from_the_callers_directory(
    repo: Path, tmp_path: Path, fake_gh: dict
):
    git("switch", "-q", "-c", "fix/typo", cwd=repo)
    (tmp_path / "report.md").write_text("r\n", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "artifact", "--worktree", str(repo), "--url", URL]
        + ["--file", "report.md#Report"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={**os.environ, **GIT_ENV, **fake_gh},
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout)["published"] == [f"{tmp_path / 'report.md'}#Report"]
