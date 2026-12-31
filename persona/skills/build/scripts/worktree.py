#!/usr/bin/env python3
"""Create, resume, record, list and remove the worktree for a build.

Every subcommand prints one JSON object on stdout. Exit code 0 means success; on
failure the exit code is 1 and the JSON is {"error": "<message>"}.

State lives in the repo's git config. The plan file lives outside the repo, at
<plans root>/<repo>/<YYMMDD>-<slug>.md, and is kept after the build. The plans root is
--plans-dir, else the brain's plans/ directory ($ARCHIE_BRAIN_DIR, else
$ARCHIE_HOME_DIR/brain, else ~/.nexus/brain when it exists), else /tmp/build-plans,
which is lost when the session ends.

  start  --repo PATH --slug SLUG [--plans-dir DIR]
      Create branch archie/<YYMMDD>-<slug> (today's date) from the repo's HEAD and check it
      out in a new worktree at <git-common-dir>/build-worktrees/<YYMMDD>-<slug>. Create the empty plan file (refusing one
      that exists) and record it, the base branch and commit, and status "planning" in git config
      (branch.<branch>.buildplan, .workbase, .buildstatus); raise-pr's pr.py reads
      workbase. The user's checkout and its uncommitted changes are not touched; they are
      listed in "uncommitted". If PATH is not in a git repo, runs `git init` there. If the
      repo has no commits, commits every file not ignored as "chore: initial commit" and
      lists them in "initial_commit", so the worktree starts with the existing files.

  resume --repo PATH --branch archie/<YYMMDD>-<slug>
      Make sure the build's branch has a worktree (recreating a deleted one) and print the
      same fields as start, without "uncommitted" and "initial_commit", plus "recreated".

  set --repo PATH --branch archie/<YYMMDD>-<slug> [--status STATUS] [--pr URL]
      Record the build's status (planning, building, reviewing, done) and its PR URL.

  list --repo PATH
      List every build in the repo: the archie/* branches that start created, oldest first.

  remove --repo PATH --worktree PATH [--leftover REL_PATH ...]
      Remove a linked worktree without --force; the main checkout is refused. Untracked
      files named with --leftover, or inside a directory named with it, are deleted
      first; any other uncommitted file makes it refuse. The branch is kept.

Every build has "plan_path", "plan_exists", "status" and "pr" (null until set).

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

BRANCH_PREFIX = "archie/"
WORKTREES_DIR = "build-worktrees"
BASE_KEY = "workbase"
PLAN_KEY = "buildplan"
STATUS_KEY = "buildstatus"
PR_KEY = "buildpr"
STATUSES = ("planning", "building", "reviewing", "done")
FALLBACK_PLANS_DIR = "/tmp/build-plans"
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
    """Return the (base branch, base sha) that start recorded for a build branch."""
    value = git("config", "--get", f"branch.{branch}.{BASE_KEY}", cwd=root, check=False)
    base_branch, _, base_sha = value.rpartition(" ")
    if not base_branch or not base_sha:
        raise ScriptError(f"no recorded base for {branch} (git config branch.{branch}.{BASE_KEY})")
    return base_branch, base_sha


def config_get(root: Path, branch: str, key: str) -> str | None:
    return git("config", "--get", f"branch.{branch}.{key}", cwd=root, check=False) or None


def is_build(root: Path, branch: str) -> bool:
    """True for a branch start created; an archie/* branch made another way has no plan entry."""
    return branch.startswith(BRANCH_PREFIX) and config_get(root, branch, PLAN_KEY) is not None


def describe(root: Path, branch: str, worktree: Path | None) -> dict:
    base_branch, base_sha = read_base(root, branch)
    plan_path = config_get(root, branch, PLAN_KEY)
    return {
        "repo": str(root),
        "name": branch[len(BRANCH_PREFIX) :],
        "branch": branch,
        "worktree": str(worktree) if worktree else None,
        "base_branch": base_branch,
        "base_sha": base_sha,
        "base_short_sha": base_sha[:7],
        "plan_path": plan_path,
        "plan_exists": bool(plan_path) and Path(plan_path).is_file(),
        "status": config_get(root, branch, STATUS_KEY),
        "pr": config_get(root, branch, PR_KEY),
    }


def plans_root(explicit: str | None) -> Path:
    """The --plans-dir, else the brain's plans/ (resolved as Archie resolves the brain)."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    home = Path(os.environ.get("ARCHIE_HOME_DIR") or Path.home() / ".nexus").expanduser()
    brain = os.environ.get("ARCHIE_BRAIN_DIR")
    if brain:
        path = Path(brain).expanduser()
        return (path if path.is_absolute() else home / path).resolve() / "plans"
    if os.environ.get("ARCHIE_HOME_DIR") or (home / "brain").is_dir():
        return (home / "brain").resolve() / "plans"
    return Path(FALLBACK_PLANS_DIR)  # no brain: another agent, or Archie not set up


def new_plan_file(root: Path, name: str, explicit_dir: str | None) -> Path:
    """Create <plans root>/<repo>/<name>.md, empty; refuse one that exists."""
    # The main worktree's directory: a linked worktree or a submodule still gets its repo's name.
    first = git("worktree", "list", "--porcelain", cwd=root).splitlines()[0]
    repo_name = Path(first[len("worktree ") :]).name
    plans_dir = plans_root(explicit_dir) / repo_name
    path = plans_dir / f"{name}.md"
    try:
        plans_dir.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8"):
            pass
    except FileExistsError:
        raise ScriptError(f"plan file already exists: {path}; choose another slug") from None
    except OSError as error:
        raise ScriptError(f"can't create the plan file in {plans_dir}: {error}") from None
    return path


def cmd_start(args: argparse.Namespace) -> dict:
    if not SLUG_RE.match(args.slug) or len(args.slug) > 40:
        raise ScriptError("slug must be lowercase words joined by hyphens, at most 40 characters")
    root, initial_commit = ensure_repo(Path(args.repo).resolve())
    name = f"{date.today():%y%m%d}-{args.slug}"  # sorts by date; matches the plan file
    branch = BRANCH_PREFIX + name
    if branch_exists(root, branch):
        if is_build(root, branch):
            raise ScriptError(f"branch already exists: {branch}; use resume")
        raise ScriptError(f"branch exists and is not a build: {branch}; choose another slug")
    worktree = common_dir(root) / WORKTREES_DIR / name
    if worktree.exists():
        raise ScriptError(f"worktree path already exists: {worktree}")
    base_branch = (
        git("symbolic-ref", "--short", "-q", "HEAD", cwd=root, check=False) or "(detached)"
    )
    base_sha = git("rev-parse", "HEAD", cwd=root)
    uncommitted = git("status", "--porcelain", cwd=root).splitlines()
    plan = new_plan_file(root, name, args.plans_dir)  # first: a failure leaves no branch
    try:
        git("worktree", "add", "-b", branch, str(worktree), base_sha, cwd=root)
    except ScriptError:
        plan.unlink()
        raise
    for key, value in (
        (BASE_KEY, f"{base_branch} {base_sha}"),
        (PLAN_KEY, str(plan)),
        (STATUS_KEY, "planning"),
    ):
        git("config", f"branch.{branch}.{key}", value, cwd=root)
    return {
        **describe(root, branch, worktree),
        "uncommitted": uncommitted,
        "initial_commit": initial_commit,
    }


def cmd_resume(args: argparse.Namespace) -> dict:
    root = repo_root(Path(args.repo).resolve())
    branch = args.branch
    if not branch_exists(root, branch) or not is_build(root, branch):
        raise ScriptError(f"no such build branch: {branch}")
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


def cmd_set(args: argparse.Namespace) -> dict:
    root = repo_root(Path(args.repo).resolve())
    branch = args.branch
    if not branch_exists(root, branch) or not is_build(root, branch):
        raise ScriptError(f"no such build branch: {branch}")
    if args.status is None and args.pr is None:
        raise ScriptError("nothing to set: give --status or --pr")
    if args.status is not None:
        git("config", f"branch.{branch}.{STATUS_KEY}", args.status, cwd=root)
    if args.pr is not None:
        git("config", f"branch.{branch}.{PR_KEY}", args.pr, cwd=root)
    path = worktrees(root).get(branch)
    return describe(root, branch, path if path and path.exists() else None)


def cmd_list(args: argparse.Namespace) -> dict:
    root = repo_root(Path(args.repo).resolve())
    names = git(
        "for-each-ref", "--format=%(refname:short)", f"refs/heads/{BRANCH_PREFIX}", cwd=root
    )
    checked_out = worktrees(root)
    builds = []
    for branch in names.splitlines():
        if not is_build(root, branch):
            continue
        path = checked_out.get(branch)
        try:
            builds.append(describe(root, branch, path if path and path.exists() else None))
        except ScriptError:
            continue  # no recorded base: not a usable build
    return {"repo": str(root), "builds": builds}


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
        path = worktree / rel.rstrip("/")
        # git lists a nested repository as one directory entry, even with --untracked-files=all.
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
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
    start.add_argument("--plans-dir")
    resume = sub.add_parser("resume")
    resume.add_argument("--repo", required=True)
    resume.add_argument("--branch", required=True)
    setter = sub.add_parser("set")
    setter.add_argument("--repo", required=True)
    setter.add_argument("--branch", required=True)
    setter.add_argument("--status", choices=STATUSES)
    setter.add_argument("--pr")
    lister = sub.add_parser("list")
    lister.add_argument("--repo", required=True)
    remove = sub.add_parser("remove")
    remove.add_argument("--repo", required=True)
    remove.add_argument("--worktree", required=True)
    remove.add_argument("--leftover", action="append", default=[])
    args = parser.parse_args()
    handlers = {
        "start": cmd_start,
        "resume": cmd_resume,
        "set": cmd_set,
        "list": cmd_list,
        "remove": cmd_remove,
    }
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
