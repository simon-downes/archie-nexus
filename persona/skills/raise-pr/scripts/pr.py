#!/usr/bin/env python3
"""Push a branch and open or update its pull request, or wait for CI.

Works on any branch of any GitHub repo. Every subcommand prints one JSON object on
stdout. Exit code 0 means success; on failure the exit code is 1 and the JSON is
{"error": "<message>", ...} with whatever was already done (for example "pushed": true).

  open --worktree PATH --title TITLE --body-file FILE [--base BRANCH] [--draft]
       [--attach FILE[#alt] ...]
      Run from a checkout on the branch to propose (never a base or shared branch: the
      ones push refuses; never a detached HEAD). The base is --base, else a base recorded in git config
      (branch.<branch>.workbase, as the build skill's worktree.py writes), else the remote's
      default branch. Picks the remote (the base branch's upstream remote, then origin, then the
      only remote), pushes the branch (never force), and opens a PR against the base.
      A --base that isn't on the remote is an error; a recorded base that isn't falls
      back to the remote's default branch. --draft opens it as a draft. If the branch
      already has an open PR, updates its title and body. Prints the URL and a check of
      what GitHub recorded. Outcomes: "created", "updated", "no remote", "no change"
      ("no change" needs gh only when the base comes from the default branch).

  push --worktree PATH
      Push the current branch again (for commits made after "open"). Refuses main,
      master, develop, release/*, the recorded base and the remote's default branch (asking GitHub when
      <remote>/HEAD isn't known locally).

  ci --worktree PATH --url URL [--timeout SECONDS] [--settle SECONDS]
      Wait for the PR's checks, at most --timeout seconds in all (default 1200). Checks
      can take a little while to register after a push, so "none" is reported only if
      none appear within --settle seconds (default 90). Prints "result": one of "passed", "none",
      "timeout", "failed" and, when failed, the failing checks with their links.

  artifact --worktree PATH --url URL --file FILE[#NAME] [--file ...] [--any-commit]
      Publish each file as a pull request artifact (a Markdown or HTML document in the PR's
      Artifacts tab), named NAME or after the file. Publishing again under the same name
      replaces your earlier version. Each version is tied to the PR's head commit, so it
      drops out of the default view after a push; --any-commit publishes it unassociated,
      for documents such as a plan that describe the whole PR. Installs the gh-pr-artifact extension, pinned, when it
      is missing. Artifacts are a GitHub preview the account must enable; a refusal is
      reported as the error.

Standard library only. Needs git and an authenticated gh.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

BASE_KEY = "workbase"
PROTECTED = ("main", "master", "develop")
PROTECTED_PREFIXES = ("release/",)
GH_CALL_TIMEOUT = 60
ARTIFACT_EXTENSION = ("github/gh-pr-artifact", "v0.5.1")
# Bounds every other git and gh call, so a stalled push or prompt can't hang the caller.
CALL_TIMEOUT = 300
REMOTE_URL_RE = re.compile(r"github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$")


class ScriptError(Exception):
    def __init__(self, message: str, **done):
        super().__init__(message)
        self.done = done


def run(cmd: list[str], cwd: Path, check: bool = True, timeout: float = CALL_TIMEOUT):
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise ScriptError(f"{cmd[0]} is not installed") from None
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise ScriptError(f"{' '.join(cmd[:3])} failed: {detail}")
    return proc


def git(*args: str, cwd: Path, check: bool = True) -> str:
    return run(["git", *args], cwd, check).stdout.strip()


def current_branch(wt: Path) -> str:
    branch = git("symbolic-ref", "--short", "-q", "HEAD", cwd=wt, check=False)
    if not branch:
        raise ScriptError(f"HEAD is detached in {wt}: check out a branch for the change first")
    return branch


def recorded_base(wt: Path, branch: str) -> tuple[str, str] | None:
    """Return the (base branch, base sha) recorded in git config for the branch, if any."""
    value = git("config", "--get", f"branch.{branch}.{BASE_KEY}", cwd=wt, check=False)
    base_branch, _, base_sha = value.rpartition(" ")
    return (base_branch, base_sha) if base_branch and base_sha else None


def pick_remote(wt: Path, base_branch: str | None) -> str | None:
    remotes = git("remote", cwd=wt).splitlines()
    if not remotes:
        return None
    if base_branch and base_branch != "(detached)":
        upstream = git("config", "--get", f"branch.{base_branch}.remote", cwd=wt, check=False)
        if upstream in remotes:
            return upstream
    if "origin" in remotes:
        return "origin"
    if len(remotes) == 1:
        return remotes[0]
    raise ScriptError("ambiguous remote: several remotes and none is origin or the base's upstream")


def github_repo(wt: Path, remote: str) -> str:
    url = git("remote", "get-url", remote, cwd=wt)
    match = REMOTE_URL_RE.search(url)
    if not match:
        raise ScriptError(f"remote {remote} is not a GitHub repository: {url}")
    return f"{match.group(1)}/{match.group(2)}"


def gh_json(args: list[str], wt: Path, timeout: float = CALL_TIMEOUT):
    out = run(["gh", *args], wt, timeout=timeout).stdout
    return json.loads(out) if out.strip() else None


def default_branch(wt: Path, remote: str) -> str:
    """The remote's default branch: from <remote>/HEAD if known locally, else from GitHub."""
    head = git("symbolic-ref", "--short", "-q", f"refs/remotes/{remote}/HEAD", cwd=wt, check=False)
    if head:
        return head.partition("/")[2]
    repo = github_repo(wt, remote)
    run(["gh", "auth", "status"], wt)
    return gh_json(["repo", "view", repo, "--json", "defaultBranchRef"], wt)["defaultBranchRef"][
        "name"
    ]


def push(wt: Path, remote: str, branch: str) -> None:
    run(["git", "push", "-u", remote, f"{branch}:{branch}"], wt)


def resolve(wt: Path, base: str | None = None) -> dict:
    """The branch, remote and whatever base is known without asking GitHub."""
    branch = current_branch(wt)
    recorded = recorded_base(wt, branch)
    base_branch = base or (recorded[0] if recorded else None)
    base_sha = recorded[1] if recorded and base_branch == recorded[0] else None
    return {
        "branch": branch,
        "base_branch": base_branch,
        "base_sha": base_sha,
        "remote": pick_remote(wt, base_branch),
    }


def refuse_base_branch(info: dict, *others: str | None) -> None:
    protected = {info["base_branch"], *PROTECTED, *others} - {None}
    if info["branch"] in protected or info["branch"].startswith(PROTECTED_PREFIXES):
        raise ScriptError(
            f"{info['branch']} is a base branch: create a branch for the change first", **info
        )


def cmd_open(args: argparse.Namespace) -> dict:
    wt = Path(args.worktree).resolve()
    body = Path(args.body_file)
    if not body.is_file():
        raise ScriptError(f"body file not found: {body}")
    if not args.title.strip() or len(args.title) > 100:
        raise ScriptError("title must be 1-100 characters")
    for item in args.attach:
        if not Path(item.split("#", 1)[0]).is_file():
            raise ScriptError(f"attachment not found: {item}")
    if git("status", "--porcelain", "--untracked-files=no", cwd=wt):
        raise ScriptError("worktree has uncommitted changes to tracked files; commit them first")
    info = resolve(wt, args.base)
    refuse_base_branch(info)
    if info["remote"] is None:
        return {**info, "outcome": "no remote"}
    remote = info["remote"]

    repo = None
    default = None
    if info["base_branch"] is None:
        repo = github_repo(wt, remote)
        run(["gh", "auth", "status"], wt)
        default = gh_json(["repo", "view", repo, "--json", "defaultBranchRef"], wt)[
            "defaultBranchRef"
        ]["name"]
        info["base_branch"] = default
        refuse_base_branch(info)
    if info["base_sha"] is None:
        fetched = run(
            ["git", "fetch", "--quiet", remote, info["base_branch"]], wt, check=False
        ).returncode
        if fetched != 0:
            raise ScriptError(f"base branch {info['base_branch']} is not on {remote}", **info)
        merge_base = git("merge-base", "HEAD", "FETCH_HEAD", cwd=wt, check=False)
        if not merge_base:
            raise ScriptError(
                f"{info['branch']} shares no history with {remote}/{info['base_branch']}", **info
            )
        info["base_sha"] = merge_base

    changed = git("diff", "--name-only", f"{info['base_sha']}...HEAD", cwd=wt).splitlines()
    if not changed:
        return {**info, "outcome": "no change"}

    if repo is None:
        repo = github_repo(wt, remote)
        run(["gh", "auth", "status"], wt)
        default = gh_json(["repo", "view", repo, "--json", "defaultBranchRef"], wt)[
            "defaultBranchRef"
        ]["name"]
    info["repo"] = repo
    refuse_base_branch(info, default)
    base = info["base_branch"]
    warnings = []
    on_remote = (
        base != "(detached)"
        and run(
            ["git", "ls-remote", "--exit-code", "--heads", remote, base], wt, check=False
        ).returncode
        == 0
    )
    if not on_remote:
        base = default
        git("fetch", "--quiet", remote, default, cwd=wt)
        if (
            run(
                ["git", "merge-base", "--is-ancestor", info["base_sha"], "FETCH_HEAD"],
                wt,
                check=False,
            ).returncode
            != 0
        ):
            warnings.append(
                f"base sha is not on {remote}/{default}: the PR includes commits from "
                "before this change"
            )
    info["pr_base"] = base

    try:
        push(wt, remote, info["branch"])
    except ScriptError as error:
        raise ScriptError(str(error), **info, pushed=False) from error
    info["pushed"] = True

    try:
        existing = (
            gh_json(
                [
                    "pr",
                    "list",
                    "--repo",
                    repo,
                    "--head",
                    info["branch"],
                    "--state",
                    "open",
                    "--json",
                    "url,isCrossRepository",
                ],
                wt,
            )
            or []
        )
        # --head matches the branch name in any fork; only this repo's branch is ours.
        existing = [p for p in existing if not p.get("isCrossRepository")]
        if existing:
            url = existing[0]["url"]
            run(
                [
                    "gh",
                    "pr",
                    "edit",
                    url,
                    "--repo",
                    repo,
                    "--title",
                    args.title,
                    "--body-file",
                    str(body),
                ],
                wt,
            )
            for item in args.attach:
                run(
                    [
                        "gh",
                        "pr",
                        "comment",
                        url,
                        "--repo",
                        repo,
                        "--body",
                        "Screenshots",
                        "--attach",
                        item,
                    ],
                    wt,
                )
            outcome = "updated"
        else:
            cmd = [
                "gh",
                "pr",
                "create",
                "--repo",
                repo,
                "--base",
                base,
                "--head",
                info["branch"],
                "--title",
                args.title,
                "--body-file",
                str(body),
            ]
            if args.draft:
                cmd.append("--draft")
            for item in args.attach:
                cmd += ["--attach", item]
            url = run(cmd, wt).stdout.strip().splitlines()[-1]
            outcome = "created"

        pr = gh_json(
            [
                "pr",
                "view",
                url,
                "--repo",
                repo,
                "--json",
                "headRefName,baseRefName,title,files",
            ],
            wt,
        )
    except ScriptError as error:
        raise ScriptError(str(error), **info) from error

    pr_files = {f["path"] for f in pr.get("files", [])}
    mismatches = []
    if pr["headRefName"] != info["branch"]:
        mismatches.append(f"head is {pr['headRefName']}")
    if pr["baseRefName"] != base:
        mismatches.append(f"base is {pr['baseRefName']}")
    if pr["title"] != args.title:
        mismatches.append("title differs")
    if pr_files != set(changed):
        mismatches.append(
            "file list differs from git diff "
            f"(+{sorted(pr_files - set(changed))} -{sorted(set(changed) - pr_files)})"
        )
    return {
        **info,
        "outcome": outcome,
        "url": url,
        "warnings": warnings,
        "mismatches": mismatches,
    }


def cmd_push(args: argparse.Namespace) -> dict:
    wt = Path(args.worktree).resolve()
    info = resolve(wt)
    if info["remote"] is None:
        raise ScriptError("no remote")
    refuse_base_branch(info)
    refuse_base_branch(info, default_branch(wt, info["remote"]))
    push(wt, info["remote"], info["branch"])
    return {**info, "pushed": True}


def cmd_ci(args: argparse.Namespace) -> dict:
    wt = Path(args.worktree).resolve()
    info = resolve(wt)
    if info["remote"] is None:
        raise ScriptError("no remote")
    repo = github_repo(wt, info["remote"])
    checks_cmd = ["gh", "pr", "checks", args.url, "--repo", repo]
    started = time.monotonic()
    settle_by = started + min(args.settle, args.timeout)
    try:
        while True:
            probe = run(checks_cmd, wt, check=False, timeout=GH_CALL_TIMEOUT)
            if "no checks reported" not in (probe.stdout + probe.stderr).lower():
                break
            if time.monotonic() >= settle_by:
                return {"url": args.url, "result": "none"}
            time.sleep(min(5.0, args.settle / 5))
        remaining = max(1.0, args.timeout - (time.monotonic() - started))
        proc = run([*checks_cmd, "--watch", "--fail-fast"], wt, check=False, timeout=remaining)
        checks = (
            gh_json(
                [*checks_cmd[1:], "--json", "name,state,bucket,link"], wt, timeout=GH_CALL_TIMEOUT
            )
            or []
        )
    except subprocess.TimeoutExpired:
        return {"url": args.url, "result": "timeout", "waited_seconds": args.timeout}
    failed = [c for c in checks if c.get("bucket") in ("fail", "cancel")]
    if failed:
        return {"url": args.url, "result": "failed", "failed": failed}
    if proc.returncode != 0:
        raise ScriptError(f"gh pr checks failed: {(proc.stderr or proc.stdout).strip()}")
    return {"url": args.url, "result": "passed", "checks": len(checks)}


def ensure_artifact_extension(wt: Path) -> bool:
    """Install the pinned gh-pr-artifact extension if gh doesn't have it; True if installed."""
    if run(["gh", "pr-artifact", "--help"], wt, check=False).returncode == 0:
        return False
    name, version = ARTIFACT_EXTENSION
    try:
        run(["gh", "extension", "install", name, "--pin", version], wt)
    except ScriptError as error:
        raise ScriptError(f"the gh-pr-artifact extension is missing and {error}") from None
    return True


def cmd_artifact(args: argparse.Namespace) -> dict:
    wt = Path(args.worktree).resolve()
    files = []
    for item in args.file:
        path, hash_, name = item.partition("#")
        if not Path(path).is_file():
            raise ScriptError(f"artifact file not found: {item}")
        files.append(f"{Path(path).resolve()}{hash_}{name}")  # gh runs in the worktree
    info = resolve(wt)
    if info["remote"] is None:
        raise ScriptError("no remote")
    repo = github_repo(wt, info["remote"])
    installed = ensure_artifact_extension(wt)
    try:
        cmd = ["gh", "pr-artifact", "publish", args.url, "--repo", repo, *files]
        proc = run([*cmd, "--commit="] if args.any_commit else cmd, wt)
    except ScriptError as error:
        raise ScriptError(str(error), installed_extension=installed) from error
    return {
        "url": args.url,
        "published": files,
        "installed_extension": installed,
        "output": proc.stdout.strip(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    opener = sub.add_parser("open")
    opener.add_argument("--worktree", required=True)
    opener.add_argument("--title", required=True)
    opener.add_argument("--body-file", required=True)
    opener.add_argument("--base")
    opener.add_argument("--draft", action="store_true")
    opener.add_argument("--attach", action="append", default=[])
    pusher = sub.add_parser("push")
    pusher.add_argument("--worktree", required=True)
    ci = sub.add_parser("ci")
    ci.add_argument("--worktree", required=True)
    ci.add_argument("--url", required=True)
    ci.add_argument("--timeout", type=float, default=1200)
    ci.add_argument("--settle", type=float, default=90)
    artifact = sub.add_parser("artifact")
    artifact.add_argument("--worktree", required=True)
    artifact.add_argument("--url", required=True)
    artifact.add_argument("--file", action="append", required=True)
    artifact.add_argument("--any-commit", action="store_true")
    args = parser.parse_args()
    handlers = {"open": cmd_open, "push": cmd_push, "ci": cmd_ci, "artifact": cmd_artifact}
    try:
        result = handlers[args.command](args)
    except ScriptError as error:
        print(json.dumps({"error": str(error), **error.done}, indent=2))
        return 1
    except subprocess.TimeoutExpired as error:
        command = " ".join(str(part) for part in error.cmd[:3])
        print(json.dumps({"error": f"{command} timed out after {error.timeout:.0f}s"}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")
    os.environ.setdefault("GH_PROMPT_DISABLED", "1")
    sys.exit(main())
