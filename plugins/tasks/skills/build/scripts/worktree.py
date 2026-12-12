#!/usr/bin/env python3
"""Create, resume, and remove the worktree for an Archie task.

Every subcommand prints one JSON object on stdout. Exit code 0 means success; on
failure the exit code is 1 and the JSON is {"error": "<message>"}.

  start  --repo PATH --task ID --slug SLUG [--base BRANCH]
      Create branch task/<id>-<slug> from the repo's HEAD (or from BRANCH, to stack on
      another branch) and check it out in a new worktree at
      <git-common-dir>/task-worktrees/T-<id> (T-<id>-<slug> when the task already has a
      worktree, for a task with several branches). ID is 42 or T-42. Records the base
      branch and commit in git config (branch.task/<id>-<slug>.taskbase), where resume
      and the raise-pr skill's pr.py read them. The user's checkout and its uncommitted
      changes are not touched; they are listed in "uncommitted". If PATH is not in a git
      repo, runs `git init` there. If the repo has no commits, commits every file not
      ignored as "chore: initial commit" and lists them in "initial_commit", so the
      worktree starts with the existing files.

  resume --repo PATH (--task ID | --branch task/<id>-<slug>)
      Make sure the task's branch has a worktree (recreating a deleted one) and print the
      same fields as start, without "uncommitted" and "initial_commit", plus
      "recreated". With --task, the branch is the one refs/heads/task/<id>-* names; a
      task with several branches needs --branch.

  remove --repo PATH --worktree PATH [--leftover REL_PATH ...]
      Remove a linked worktree without --force; the main checkout is refused. Untracked
      files named with --leftover, or inside a directory named with it, are deleted
      first; any other uncommitted file makes it refuse. The branch is kept.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

BRANCH_PREFIX = "task/"
WORKTREES_DIR = "task-worktrees"
BASE_KEY = "taskbase"
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
TASK_RE = re.compile(r"^(?:T-)?([1-9][0-9]*)$")
BRANCH_RE = re.compile(rf"^{re.escape(BRANCH_PREFIX)}([1-9][0-9]*)-(.+)$")


class ScriptError(Exception):
    pass


def git(*args: str, cwd: Path, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise ScriptError(f"git {' '.join(args)} failed: {detail}")
    return proc.stdout.rstrip("\n")


def task_id(value: str) -> int:
    match = TASK_RE.match(value.strip())
    if not match:
        raise ScriptError(f"task must be a task id such as 42 or T-42: {value}")
    return int(match.group(1))


def repo_root(path: Path) -> Path:
    if not path.is_dir():
        raise ScriptError(f"not a directory: {path}")
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=path, capture_output=True, text=True
    )
    if proc.returncode != 0:
        raise ScriptError(f"not a git repository: {path}")
    return Path(proc.stdout.strip())


def has_commits(root: Path) -> bool:
    return (
        subprocess.run(
            ["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=root, capture_output=True
        ).returncode
        == 0
    )


def ensure_repo(path: Path) -> tuple[Path, list[str]]:
    """Return the repo root, creating the repo and its first commit if needed.

    The second value lists the files committed by a created first commit, so the
    caller can report them; it is empty when the repo already had commits.
    """
    if not path.is_dir():
        raise ScriptError(f"not a directory: {path}")
    inside = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=path, capture_output=True, text=True
    )
    root = Path(inside.stdout.strip()) if inside.returncode == 0 else path
    if inside.returncode != 0:
        git("init", cwd=root)
    if has_commits(root):
        return root, []
    git("add", "-A", cwd=root)
    committed = git("diff", "--cached", "--name-only", cwd=root).splitlines()
    git("commit", "--allow-empty", "-m", "chore: initial commit", cwd=root)
    return root, committed


def common_dir(root: Path) -> Path:
    return Path(git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=root))


def branch_exists(root: Path, branch: str) -> bool:
    return bool(git("rev-parse", "--verify", "-q", f"refs/heads/{branch}", cwd=root, check=False))


def task_branches(root: Path, task: int) -> list[str]:
    """Every local branch of the task, task/<id>-<slug>, sorted."""
    out = git(
        "for-each-ref",
        "--format=%(refname:short)",
        f"refs/heads/{BRANCH_PREFIX}{task}-*",
        cwd=root,
    )
    return sorted(line for line in out.splitlines() if line)


def worktrees(root: Path) -> dict[str, Path]:
    """Map branch name to worktree path for every registered worktree."""
    out = git("worktree", "list", "--porcelain", cwd=root)
    result: dict[str, Path] = {}
    path = None
    for line in out.splitlines():
        if line.startswith("worktree "):
            path = Path(line[len("worktree ") :])
        elif line.startswith("branch refs/heads/") and path is not None:
            result[line[len("branch refs/heads/") :]] = path
    return result


def worktree_path(root: Path, branch: str) -> Path:
    """T-<id> for the task's first worktree; T-<id>-<slug> when that path is taken."""
    match = BRANCH_RE.match(branch)
    if match is None:
        raise ScriptError(f"not a task branch: {branch}")
    base = common_dir(root) / WORKTREES_DIR
    first = base / f"T-{match.group(1)}"
    registered = {p.resolve(): b for b, p in worktrees(root).items()}
    owner = registered.get(first.resolve())
    if not first.exists() or owner == branch:
        return first
    return base / f"T-{match.group(1)}-{match.group(2)}"


def read_base(root: Path, branch: str) -> tuple[str, str]:
    """Return the (base branch, base sha) that start recorded for a task branch."""
    value = git("config", "--get", f"branch.{branch}.{BASE_KEY}", cwd=root, check=False)
    base_branch, _, base_sha = value.rpartition(" ")
    if not base_branch or not base_sha:
        raise ScriptError(f"no recorded base for {branch} (git config branch.{branch}.{BASE_KEY})")
    return base_branch, base_sha


def describe(root: Path, branch: str, worktree: Path) -> dict:
    base_branch, base_sha = read_base(root, branch)
    match = BRANCH_RE.match(branch)
    assert match is not None  # callers only pass task branches
    return {
        "repo": str(root),
        "task": f"T-{match.group(1)}",
        "slug": match.group(2),
        "branch": branch,
        "worktree": str(worktree),
        "base_branch": base_branch,
        "base_sha": base_sha,
        "base_short_sha": base_sha[:7],
    }


def cmd_start(args: argparse.Namespace) -> dict:
    task = task_id(args.task)
    if not SLUG_RE.match(args.slug) or len(args.slug) > 40:
        raise ScriptError("slug must be lowercase words joined by hyphens, at most 40 characters")
    root, initial_commit = ensure_repo(Path(args.repo).resolve())
    branch = f"{BRANCH_PREFIX}{task}-{args.slug}"
    if branch_exists(root, branch):
        raise ScriptError(f"branch already exists: {branch}; use resume")
    worktree = worktree_path(root, branch)
    if worktree.exists():
        raise ScriptError(f"worktree path already exists: {worktree}")
    if args.base:
        if not branch_exists(root, args.base):
            raise ScriptError(f"no such base branch: {args.base}")
        base_branch = args.base
        base_sha = git("rev-parse", f"refs/heads/{args.base}", cwd=root)
    else:
        base_branch = (
            git("symbolic-ref", "--short", "-q", "HEAD", cwd=root, check=False) or "(detached)"
        )
        base_sha = git("rev-parse", "HEAD", cwd=root)
    uncommitted = git("status", "--porcelain", cwd=root).splitlines()
    git("worktree", "add", "-b", branch, str(worktree), base_sha, cwd=root)
    git("config", f"branch.{branch}.{BASE_KEY}", f"{base_branch} {base_sha}", cwd=root)
    return {
        **describe(root, branch, worktree),
        "uncommitted": uncommitted,
        "initial_commit": initial_commit,
    }


def resume_branch(root: Path, args: argparse.Namespace) -> str:
    if args.branch:
        branch = args.branch
        if BRANCH_RE.match(branch) is None or not branch_exists(root, branch):
            raise ScriptError(f"no such task branch: {branch}")
        return branch
    task = task_id(args.task)
    branches = task_branches(root, task)
    if not branches:
        raise ScriptError(f"no branch for T-{task} (refs/heads/{BRANCH_PREFIX}{task}-*)")
    if len(branches) > 1:
        raise ScriptError(f"T-{task} has several branches; pass --branch: {', '.join(branches)}")
    return branches[0]


def cmd_resume(args: argparse.Namespace) -> dict:
    root = repo_root(Path(args.repo).resolve())
    branch = resume_branch(root, args)
    read_base(root, branch)  # fail before recreating anything
    path = worktrees(root).get(branch)
    recreated = False
    if path is None or not path.exists():
        git("worktree", "prune", cwd=root)
        path = worktree_path(root, branch)
        if path.exists():
            raise ScriptError(f"worktree path exists but is not registered: {path}")
        git("worktree", "add", str(path), branch, cwd=root)
        recreated = True
    return {**describe(root, branch, path), "recreated": recreated}


def cmd_remove(args: argparse.Namespace) -> dict:
    root = repo_root(Path(args.repo).resolve())
    worktree = Path(args.worktree).resolve()
    if worktree == root.resolve():
        raise ScriptError(f"refusing to remove the main checkout: {worktree}")
    if worktree not in {p.resolve() for p in worktrees(root).values()}:
        raise ScriptError(f"not a registered worktree of {root}: {worktree}")
    status = git("status", "--porcelain", "--untracked-files=all", cwd=worktree).splitlines()
    leftovers = [Path(p).as_posix().rstrip("/") for p in args.leftover]
    entries = [(line[:2], line[3:]) for line in status]

    def is_leftover(rel: str) -> bool:
        return any(rel == p or rel.startswith(p + "/") for p in leftovers)

    blocking = [f"{code} {rel}" for code, rel in entries if not (code == "??" and is_leftover(rel))]
    if blocking:
        raise ScriptError("worktree has uncommitted files; kept it: " + "; ".join(blocking))
    deleted = []
    for _, rel in entries:
        (worktree / rel).unlink()
        deleted.append(rel)
    git("worktree", "remove", str(worktree), cwd=root)
    return {"removed": str(worktree), "deleted_leftovers": deleted}


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start")
    start.add_argument("--repo", required=True)
    start.add_argument("--task", required=True)
    start.add_argument("--slug", required=True)
    start.add_argument("--base")
    resume = sub.add_parser("resume")
    resume.add_argument("--repo", required=True)
    which = resume.add_mutually_exclusive_group(required=True)
    which.add_argument("--task")
    which.add_argument("--branch")
    remove = sub.add_parser("remove")
    remove.add_argument("--repo", required=True)
    remove.add_argument("--worktree", required=True)
    remove.add_argument("--leftover", action="append", default=[])
    args = parser.parse_args()
    handlers = {"start": cmd_start, "resume": cmd_resume, "remove": cmd_remove}
    try:
        result = handlers[args.command](args)
    except ScriptError as error:
        print(json.dumps({"error": str(error)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    # Never wait on a credential prompt. putenv reaches the git children without
    # reading the environment, which the tasks plugin's code must not do.
    os.putenv("GIT_TERMINAL_PROMPT", "0")
    sys.exit(main())
