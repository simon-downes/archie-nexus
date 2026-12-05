#!/usr/bin/env python3
"""Bump the Archie version after a merge to main, then commit, tag and push it.

The release workflow (``.github/workflows/release.yml``) runs this on every push to
main. It reads every commit since ``version.py`` last changed and bumps once:

- a ``feat`` commit, or a breaking change (``type!:`` in the subject or a
  ``BREAKING CHANGE:`` footer), bumps the minor version;
- anything else bumps the patch version.

It never bumps the major version. Change ``version.py`` by hand in a PR for that. When
the newest commit already changed ``version.py``, the script tags that version as it
is instead of bumping it.

Without ``--push`` the script only commits and tags in the local repository. With
``--push BRANCH`` it pushes the commit and tag to ``origin``. If ``origin`` moved in
the meantime, it resets the local branch to the new tip (``git reset --hard``) and
starts again, so only use ``--push`` in a disposable checkout such as CI.

The workflow runs this on the runner's system Python, so it uses the stdlib only.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

VERSION_FILE = "shared/src/archie_shared/version.py"
PUSH_ATTEMPTS = 3

_VERSION_LINE = re.compile(r'^__version__ = "(\d+)\.(\d+)\.(\d+)"$', re.MULTILINE)
_SUBJECT = re.compile(r"^(?P<type>[A-Za-z]+)(?:\([^)]*\))?(?P<breaking>!)?:")
_BREAKING_FOOTER = re.compile(r"^BREAKING[ -]CHANGE:", re.MULTILINE)


def bump_level(message: str) -> str:
    """Return the bump one commit needs.

    Args:
        message: The full commit message, subject first.

    Returns:
        ``"minor"`` for a ``feat`` commit or a breaking change, otherwise ``"patch"``.
    """
    match = _SUBJECT.match(message)
    if match and (match["type"].lower() == "feat" or match["breaking"]):
        return "minor"
    if _BREAKING_FOOTER.search(message):
        return "minor"
    return "patch"


def bump(version: str, level: str) -> str:
    """Return ``version`` with its minor or patch part bumped.

    Args:
        version: A ``MAJOR.MINOR.PATCH`` version.
        level: ``"minor"`` or ``"patch"``.

    Returns:
        The bumped version. A minor bump resets the patch part to 0.
    """
    major, minor, patch = (int(part) for part in version.split("."))
    if level == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def read_version(text: str) -> str:
    """Return the version set in the text of ``version.py``.

    Raises:
        ValueError: If no ``__version__ = "MAJOR.MINOR.PATCH"`` line is present.
    """
    match = _VERSION_LINE.search(text)
    if match is None:
        raise ValueError(f'{VERSION_FILE} has no __version__ = "MAJOR.MINOR.PATCH" line')
    return ".".join(match.groups())


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def commit_bump(repo: Path) -> tuple[str, bool]:
    """Bump ``version.py`` for the commits since it last changed, and commit it.

    Args:
        repo: The repository root, with the branch to release checked out.

    Returns:
        The version at ``HEAD`` afterwards, and whether this call bumped it.

    Raises:
        ValueError: If ``version.py`` has no version line or no git history.
    """
    path = repo / VERSION_FILE
    text = path.read_text()
    current = read_version(text)
    last_change = _git(repo, "log", "-1", "--format=%H", "--", VERSION_FILE)
    if not last_change:
        raise ValueError(f"{VERSION_FILE} has no commits")
    log = _git(repo, "log", "--format=%B%x00", f"{last_change}..HEAD")
    messages = [message.strip() for message in log.split("\0") if message.strip()]
    if not messages:
        return current, False

    levels = {bump_level(message) for message in messages}
    new = bump(current, "minor" if "minor" in levels else "patch")
    path.write_text(_VERSION_LINE.sub(f'__version__ = "{new}"', text, count=1))
    _git(repo, "commit", "--quiet", "--message", f"chore(release): v{new}", "--", VERSION_FILE)
    return new, True


def release(repo: Path, *, push_branch: str | None = None) -> str | None:
    """Bump, commit and tag the version, and push both when asked.

    Args:
        repo: The repository root, with ``push_branch`` checked out when pushing.
        push_branch: The branch on ``origin`` to push to, or ``None`` to stay local.

    Returns:
        The tag created, or ``None`` when ``HEAD`` is already tagged.

    Raises:
        subprocess.CalledProcessError: If a git command fails, or every push attempt
            is rejected.
    """
    for attempt in range(1, PUSH_ATTEMPTS + 1):
        version, bumped = commit_bump(repo)
        tag = f"v{version}"
        if not bumped and _git(repo, "tag", "--list", tag):
            return None
        _git(repo, "tag", "--annotate", tag, "--message", tag)
        if push_branch is None:
            return tag

        refs = [f"HEAD:refs/heads/{push_branch}", f"refs/tags/{tag}"]
        try:
            _git(repo, "push", "--atomic", "--quiet", "origin", *refs)
        except subprocess.CalledProcessError:
            if attempt == PUSH_ATTEMPTS:
                raise
        else:
            return tag

        # The push is rejected when another merge landed first. Start again from the
        # new tip, so the next bump also covers that merge.
        print(f"Push of {tag} rejected; retrying from the tip of {push_branch}", file=sys.stderr)
        _git(repo, "tag", "--delete", tag)
        _git(repo, "fetch", "--quiet", "--tags", "origin", push_branch)
        _git(repo, "reset", "--quiet", "--hard", "FETCH_HEAD")
    return None  # unreachable: the last attempt returns or raises


def main(argv: list[str] | None = None) -> int:
    """Run the release from the repository that contains the working directory."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--push",
        metavar="BRANCH",
        help="push the commit and tag to this branch on origin (resets the checkout on retry)",
    )
    args = parser.parse_args(argv)
    repo = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel"))
    try:
        tag = release(repo, push_branch=args.push)
    except subprocess.CalledProcessError as error:
        print(f"git {' '.join(error.cmd[1:])} failed:\n{error.stderr}", file=sys.stderr)
        return 1
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"Released {tag}" if tag else "Nothing to release: the current version is already tagged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
