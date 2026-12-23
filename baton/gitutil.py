"""Git and file-lock primitives."""

import contextlib
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
from typing import Any, Callable, Iterator

from .errors import ProjectError


def git(path: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", "-C", str(path), *args], text=True, capture_output=True
    )
    if check and result.returncode:
        raise ProjectError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip() if result.returncode == 0 else ""


def common_dir(path: Path, *, read_git: Callable[..., str] = git) -> Path:
    return Path(read_git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()


def branch(path: Path) -> str:
    return git(path, "branch", "--show-current")


def write_json(path: Path, data: Any) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=f".{path.name}.",
                                         suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)



def lock_holder(fd: int) -> str:
    try:
        data = json.loads(os.pread(fd, 4096, 0) or b"null")
        pid, command = data["pid"], data["command"]
        if type(pid) is not int or not 0 < pid < 2**31 or not isinstance(command, str):
            raise TypeError
    except (ValueError, TypeError, KeyError):
        return "an unknown holder"
    try:
        os.kill(pid, 0)
        alive = ""
    except ProcessLookupError:
        alive = "; that process is gone, so the lock may be stale"
    except PermissionError:
        alive = ""
    return f"pid {pid} ({command}, slot {data.get('slot') or 'none'}, since {data.get('started', 'unknown')}){alive}"


def _open_private_lock(path: Path) -> int:
    if not path.is_absolute() or ".." in path.parts:
        raise ProjectError("Unverified PR wait lock path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(path.anchor, flags)
    try:
        for component in path.parent.parent.parts[1:]:
            child = os.open(component, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        try:
            os.mkdir(path.parent.name, 0o700, dir_fd=directory)
        except FileExistsError:
            pass
        anchor = os.open(path.parent.name, flags, dir_fd=directory)
        try:
            info = os.fstat(anchor)
            if info.st_uid != os.getuid() or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise ProjectError("PR wait lock directory is not private")
            return os.open(path.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                           0o600, dir_fd=anchor)
        finally:
            os.close(anchor)
    finally:
        os.close(directory)


@contextlib.contextmanager
def file_lock(path: Path, label: str, slot: str | None = None, blocking: bool = True, *,
              private: bool = False) -> Iterator[bool]:
    """Exclusive flock that records its holder in place; the file is never truncated on open or unlinked."""
    if private:
        fd = _open_private_lock(path)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        if private:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                raise ProjectError("PR wait lock is not a private regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not blocking:
                yield False
                return
            print(f"baton: waiting for the {label} lock held by {lock_holder(fd)}", file=sys.stderr, flush=True)
            fcntl.flock(fd, fcntl.LOCK_EX)
        holder = {"pid": os.getpid(), "command": label if private else shlex.join(["baton", *sys.argv[1:]]), "slot": slot,
                  "started": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps(holder).encode() + b"\n", 0)
        try:
            yield True
        finally:
            os.ftruncate(fd, 0)
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def worktree_on_branch(path: Path, common: Path, name: str) -> bool:
    """Whether path is the root of a worktree of that repository, checked out on that branch."""
    return (not path.is_symlink() and path.is_dir() and common_dir(path) == common
            and Path(git(path, "rev-parse", "--show-toplevel")).resolve() == path.resolve() and branch(path) == name)


def require_agent_write_path(path: Path) -> None:
    resolved = path.resolve()
    if any(part.casefold() == ".git" for candidate in (path, resolved) for part in candidate.parts):
        raise ProjectError(f"Agent write paths must be outside Git metadata: {path}")
    current = resolved
    while not current.exists():
        current = current.parent
    if current.is_file():
        current = current.parent
    if git(current, "rev-parse", "--is-inside-git-dir", check=False) == "true":
        raise ProjectError(f"Agent write paths must be outside Git metadata: {path}")
