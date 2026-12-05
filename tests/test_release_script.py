"""Tests for ``scripts/release.py``, the version bump the release workflow runs."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release.py"
_spec = importlib.util.spec_from_file_location("release_script", SCRIPT)
release_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_script)

VERSION_FILE = release_script.VERSION_FILE


@pytest.fixture(autouse=True)
def _hermetic_git(monkeypatch):
    """Keep the user's git config out, and give commits and tags an identity."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "t")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@example.com")


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def commit(repo: Path, message: str, *, name: str = "change.txt") -> None:
    """Commit a change to a file other than version.py."""
    path = repo / name
    path.write_text(path.read_text() + message if path.exists() else message)
    git(repo, "add", name)
    git(repo, "commit", "--quiet", "--message", message)


def set_version(repo: Path, version: str, message: str) -> None:
    path = repo / VERSION_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'"""Shared Archie product version."""\n\n__version__ = "{version}"\n')
    git(repo, "add", VERSION_FILE)
    git(repo, "commit", "--quiet", "--message", message)


def version_at(repo: Path, ref: str = "HEAD") -> str:
    return release_script.read_version(git(repo, "show", f"{ref}:{VERSION_FILE}"))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository at 0.1.0 with nothing merged since."""
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "--quiet", "--initial-branch", "main")
    set_version(path, "0.1.0", "feat: start")
    return path


@pytest.fixture
def origin(tmp_path: Path, repo: Path) -> Path:
    """A bare origin for ``repo``, which tracks its main branch."""
    path = tmp_path / "origin.git"
    git(tmp_path, "init", "--quiet", "--bare", "--initial-branch", "main", str(path))
    git(repo, "remote", "add", "origin", str(path))
    git(repo, "push", "--quiet", "origin", "main")
    return path


@pytest.mark.parametrize(
    ("message", "level"),
    [
        ("feat: add a thing (#12)", "minor"),
        ("feat(jira): link issues (#52)", "minor"),
        ("Feat: odd casing", "minor"),
        ("fix!: drop the old flag", "minor"),
        ("refactor(shared)!: rename events", "minor"),
        ("fix: thing\n\nBREAKING CHANGE: the flag is gone", "minor"),
        ("fix: thing\n\nBREAKING-CHANGE: the flag is gone", "minor"),
        ("fix(kiro): end questions (#72)", "patch"),
        ("docs: tidy", "patch"),
        ("ci: run ruff", "patch"),
        ("Merge pull request #1 from someone/branch", "patch"),
        ("update readme", "patch"),
        # A squash body lists the branch's commits; only the subject decides.
        ("fix: thing (#9)\n\n* feat: part one\n\n* feat!: part two", "patch"),
        ("fix: mention BREAKING CHANGE: inline, not as a footer", "patch"),
    ],
)
def test_bump_level(message, level):
    assert release_script.bump_level(message) == level


@pytest.mark.parametrize(
    ("version", "level", "bumped"),
    [
        ("0.1.0", "patch", "0.1.1"),
        ("0.1.9", "patch", "0.1.10"),
        ("0.1.3", "minor", "0.2.0"),
        ("1.9.2", "minor", "1.10.0"),
    ],
)
def test_bump_never_touches_major(version, level, bumped):
    assert release_script.bump(version, level) == bumped


def test_read_version_rejects_a_file_without_a_plain_version():
    with pytest.raises(ValueError, match="MAJOR.MINOR.PATCH"):
        release_script.read_version('__version__ = "0.1.0rc1"\n')


def test_feat_since_the_last_bump_releases_a_minor_version(repo):
    commit(repo, "fix: one")
    commit(repo, "feat: two")
    commit(repo, "docs: three")

    assert release_script.release(repo) == "v0.2.0"

    assert version_at(repo) == "0.2.0"
    assert git(repo, "log", "-1", "--format=%s") == "chore(release): v0.2.0"
    assert git(repo, "rev-list", "-1", "v0.2.0") == git(repo, "rev-parse", "HEAD")
    assert git(repo, "cat-file", "-t", "v0.2.0") == "tag"  # annotated


def test_only_non_feat_commits_release_a_patch_version(repo):
    commit(repo, "fix: one")
    commit(repo, "ci: two")

    assert release_script.release(repo) == "v0.1.1"
    assert version_at(repo) == "0.1.1"


def test_a_breaking_change_releases_a_minor_version_not_a_major(repo):
    commit(repo, "fix!: drop the old flag")

    assert release_script.release(repo) == "v0.2.0"


def test_bump_rewrites_only_the_version_line(repo):
    commit(repo, "fix: one")

    release_script.release(repo)

    expected = '"""Shared Archie product version."""\n\n__version__ = "0.1.1"\n'
    assert (repo / VERSION_FILE).read_text() == expected
    assert git(repo, "show", "--name-only", "--format=", "HEAD") == VERSION_FILE


def test_successive_releases_count_only_commits_since_the_previous_bump(repo):
    commit(repo, "feat: one")
    release_script.release(repo)
    commit(repo, "fix: two")

    assert release_script.release(repo) == "v0.2.1"


def test_a_hand_bumped_version_is_tagged_without_a_further_bump(repo):
    commit(repo, "feat: one")
    set_version(repo, "1.0.0", "feat!: 1.0 (#80)")
    head = git(repo, "rev-parse", "HEAD")

    assert release_script.release(repo) == "v1.0.0"

    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "rev-list", "-1", "v1.0.0") == head


def test_a_tagged_head_has_nothing_to_release(repo):
    commit(repo, "fix: one")
    release_script.release(repo)
    head = git(repo, "rev-parse", "HEAD")

    assert release_script.release(repo) is None
    assert git(repo, "rev-parse", "HEAD") == head


def test_push_sends_the_bump_commit_and_tag_to_origin(repo, origin):
    commit(repo, "feat: one")

    assert release_script.release(repo, push_branch="main") == "v0.2.0"

    assert version_at(origin, "main") == "0.2.0"
    assert git(origin, "rev-parse", "v0.2.0^{commit}") == git(origin, "rev-parse", "main")


def test_push_retries_from_the_new_tip_when_main_moved(tmp_path, repo, origin):
    commit(repo, "fix: one")
    git(repo, "push", "--quiet", "origin", "main")
    other = tmp_path / "other"
    git(tmp_path, "clone", "--quiet", str(origin), str(other))
    commit(other, "feat: merged while the release ran", name="other.txt")
    git(other, "push", "--quiet", "origin", "main")

    # repo is now behind origin, so its first push is rejected.
    assert release_script.release(repo, push_branch="main") == "v0.2.0"

    subjects = git(origin, "log", "--format=%s", "main").splitlines()
    assert subjects[:3] == [
        "chore(release): v0.2.0",
        "feat: merged while the release ran",
        "fix: one",
    ]
    assert git(origin, "tag", "--list") == "v0.2.0"
    assert git(repo, "tag", "--list") == "v0.2.0"


def test_push_gives_up_after_the_last_attempt(repo, monkeypatch):
    commit(repo, "fix: one")
    git(repo, "remote", "add", "origin", str(repo.parent / "missing.git"))
    monkeypatch.setattr(release_script, "PUSH_ATTEMPTS", 1)

    with pytest.raises(subprocess.CalledProcessError):
        release_script.release(repo, push_branch="main")


def test_main_reports_the_release(repo, monkeypatch, capsys):
    commit(repo, "fix: one")
    monkeypatch.chdir(repo)

    assert release_script.main([]) == 0
    assert capsys.readouterr().out == "Released v0.1.1\n"

    assert release_script.main([]) == 0
    assert "Nothing to release" in capsys.readouterr().out


def test_main_fails_cleanly_when_git_fails(repo, monkeypatch, capsys):
    commit(repo, "fix: one")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(release_script, "PUSH_ATTEMPTS", 1)

    assert release_script.main(["--push", "main"]) == 1  # no origin
    assert "git push" in capsys.readouterr().err
