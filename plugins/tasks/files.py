"""Working files for a task's artefacts (plan 131 D11).

Each task the session works has a directory ``T-<id>`` under :data:`TASKS_DIR` holding
``brief.md``, ``plan.md``, ``review.md`` and ``result.md``. ``tasks.start`` writes the missing
ones from the stored record, so a new container gets them back; the skills edit them; and
``tasks.save`` and ``tasks.finish`` read them and send their text to the orchestrator. An
existing file is never replaced: in one container it is the newest copy (it may hold edits
not saved yet), and a new container starts with none.

The directories are mode 0700 and the files 0600. Every file is opened with
``O_NOFOLLOW`` and a directory that is a symlink, or isn't this user's, is refused, so
nothing else in the container can redirect a write or a read.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from pathlib import Path

from archie_agent.exec.plugin import ToolError

TASKS_DIR = Path("/tmp/archie-tasks")
"""Where the task directories live; per container, outside every repository."""

ARTEFACTS: tuple[str, ...] = ("brief", "plan", "review", "result")
ARTEFACT_MAX = 1024 * 1024
"""UTF-8 bytes the orchestrator accepts for one artefact."""


class WorkingFileError(ToolError):
    """A working file or directory can't be used safely, or is too large."""


def task_dir(task_id: int) -> Path:
    """The directory of one task's working files."""
    return TASKS_DIR / f"T-{task_id}"


def paths(task_id: int) -> dict[str, str]:
    """Every artefact's absolute path, whether or not the file exists yet."""
    folder = task_dir(task_id)
    return {name: str(folder / f"{name}.md") for name in ARTEFACTS}


def _private_dir(path: Path) -> None:
    """Make ``path`` a 0700 directory of this user's, refusing a symlink or another's."""
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise WorkingFileError(f"{path} is not a directory of this user's; remove it")
    if stat.S_IMODE(info.st_mode) != 0o700:
        path.chmod(0o700)


def write(record: Mapping[str, object]) -> dict[str, str]:
    """Write each of the record's non-empty artefacts that has no working file yet.

    A file already there is kept as it is, even when the record's text differs, so work
    not saved yet isn't lost.

    Returns:
        Every artefact's path (see :func:`paths`).

    Raises:
        WorkingFileError: A directory or file can't be used safely.
    """
    task_id = int(str(record["id"]))
    folder = task_dir(task_id)
    try:
        _private_dir(TASKS_DIR)
        _private_dir(folder)
        for name in ARTEFACTS:
            text = record.get(name)
            if isinstance(text, str) and text:
                _write_file(folder / f"{name}.md", text)
    except OSError as exc:
        raise WorkingFileError(f"cannot write the working files in {folder}: {exc}") from None
    return paths(task_id)


def _write_file(path: Path, text: str) -> None:
    """Create ``path`` with ``text``; leave an existing regular file alone.

    ``O_EXCL`` refuses any existing entry, a symlink included, so nothing is followed.

    Raises:
        OSError: ``path`` exists and isn't a regular file (a symlink, say), or can't be made.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        if stat.S_ISREG(path.lstat().st_mode):
            return
        raise OSError(f"{path} exists and is not a regular file") from None
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        os.fchmod(fd, 0o600)
        handle.write(text)


def read(task_id: int, artefact: str) -> str | None:
    """One artefact's working file, or None when it doesn't exist.

    Raises:
        WorkingFileError: The file is a symlink or not a regular file, can't be read or
            decoded, or is over 1 MiB.
    """
    path = task_dir(task_id) / f"{artefact}.md"
    try:
        folder = path.parent.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise WorkingFileError(f"cannot read {path}: {exc}") from None
    if not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.getuid():
        raise WorkingFileError(f"{path.parent} is not a directory of this user's")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise WorkingFileError(f"cannot read {path}: {exc}") from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise WorkingFileError(f"{path} is not a regular file")
        if info.st_size > ARTEFACT_MAX:
            raise WorkingFileError(f"{path} is over 1 MiB ({info.st_size} bytes)")
        data = handle.read(ARTEFACT_MAX + 1)
    if len(data) > ARTEFACT_MAX:
        raise WorkingFileError(f"{path} is over 1 MiB")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise WorkingFileError(f"{path} is not UTF-8 text") from None
