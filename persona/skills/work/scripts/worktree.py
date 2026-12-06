#!/usr/bin/env python3
"""Create, resume, and remove the worktree for a piece of work.

Every subcommand prints one JSON object on stdout. Exit code 0 means success; on
failure the exit code is 1 and the JSON is {"error": "<message>"}.

  start  --repo PATH --slug SLUG
      Create branch work/<slug> from the repo's HEAD and check it out in a new worktree
      at <git-common-dir>/work-worktrees/<slug>. Records the base branch and commit in
      git config (branch.work/<slug>.workbase), where resume and pr.py read them. The
      user's checkout and its uncommitted changes are not touched; they are listed in
      "uncommitted". If PATH is not in a git repo, runs `git init` there. If the repo has
      no commits, commits every file not ignored as "chore: initial commit" and lists
      them in "initial_commit", so the worktree starts with the existing files.

  resume --repo PATH --branch work/<slug>
      Make sure the branch has a worktree (recreating a deleted one) and print the same
      fields as start, without "uncommitted" and "initial_commit", plus "recreated".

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

BRANCH_PREFIX = "work/"
WORKTREES_DIR = "work-worktrees"
BASE_KEY = "workbase"
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class ScriptError(Exception):
    pass


def git(*args: str, cwd: Path, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise ScriptError(f"git {' '.join(args)} failed: {detail}")
    return proc.stdout.rstrip("\n")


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


def read_base(root: Path, branch: str) -> tuple[str, str]:
    """Return the (base branch, base sha) that start recorded for a work branch."""
    value = git("config", "--get", f"branch.{branch}.{BASE_KEY}", cwd=root, check=False)
    base_branch, _, base_sha = value.rpartition(" ")
    if not base_branch or not base_sha:
        raise ScriptError(f"no recorded base for {branch} (git config branch.{branch}.{BASE_KEY})")
    return base_branch, base_sha


def describe(root: Path, branch: str, worktree: Path) -> dict:
    base_branch, base_sha = read_base(root, branch)
    return {
        "repo": str(root),
        "slug": branch[len(BRANCH_PREFIX) :],
        "branch": branch,
        "worktree": str(worktree),
        "base_branch": base_branch,
        "base_sha": base_sha,
        "base_short_sha": base_sha[:7],
    }


def cmd_start(args: argparse.Namespace) -> dict:
    if not SLUG_RE.match(args.slug) or len(args.slug) > 40:
        raise ScriptError("slug must be lowercase words joined by hyphens, at most 40 characters")
    root, initial_commit = ensure_repo(Path(args.repo).resolve())
    branch = BRANCH_PREFIX + args.slug
    if branch_exists(root, branch):
        raise ScriptError(f"branch already exists: {branch}; use resume")
    worktree = common_dir(root) / WORKTREES_DIR / args.slug
    if worktree.exists():
        raise ScriptError(f"worktree path already exists: {worktree}")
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


def cmd_resume(args: argparse.Namespace) -> dict:
    root = repo_root(Path(args.repo).resolve())
    branch = args.branch
    if not branch.startswith(BRANCH_PREFIX) or not branch_exists(root, branch):
        raise ScriptError(f"no such work branch: {branch}")
    read_base(root, branch)  # fail before recreating anything
    path = worktrees(root).get(branch)
    recreated = False
    if path is None or not path.exists():
        git("worktree", "prune", cwd=root)
        path = common_dir(root) / WORKTREES_DIR / branch[len(BRANCH_PREFIX) :]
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
    start.add_argument("--slug", required=True)
    resume = sub.add_parser("resume")
    resume.add_argument("--repo", required=True)
    resume.add_argument("--branch", required=True)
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
    os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")
    sys.exit(main())
