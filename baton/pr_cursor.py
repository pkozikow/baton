"""Bounded, caller-retained comparison state for detailed PR observations."""

import base64
import binascii
from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import math
import os
from pathlib import Path
import re
import stat
import time
from typing import Any, Iterator
from uuid import uuid4

from .artifacts import open_artifact
from .slots import PROJECT_UUID
from .pr_monitor import SHA

MAX_CURSOR = 64 * 1024
MAX_CURSOR_FILE = 8 * 1024 * 1024
MAX_TARGETS = 100
COOLDOWN = 300
DIGEST = re.compile(r"[0-9a-f]{64}")
EVENT_FIELDS = {
    "state", "head", "base", "base_sha", "number", "draft", "checks", "review_decision", "bot", "conflict",
    "overlap", "dependencies", "optional_failures", "required_checks",
}
ACTIVITY = {"review", "issue_comment", "inline_comment", "thread_resolution"}
Record = dict[str, Any]


class InvalidCursor(ValueError):
    pass


class CursorBusy(ValueError):
    pass


def _pattern(value: Any, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _time(value: Any, latest: float) -> bool:
    return type(value) in (float, int) and 0 <= value <= latest and math.isfinite(value)


def _activity_time(value: Any, latest: float) -> bool:
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.tzinfo is not None and _time(parsed.timestamp(), latest)
    except (ValueError, OverflowError, OSError):
        return False


def _prior(row: Any, now: float) -> bool:
    if (not isinstance(row, dict)
            or set(row) != {"identity", "values", "activity", "overlap_base", "overlap_observed_base",
                            "overlap_history_uncertain", "stable_event", "observed"}
            or not _pattern(row["identity"], DIGEST)
            or not _time(row["observed"], now + 60)
            or type(row["overlap_history_uncertain"]) is not bool
            or any(row[key] is not None and not _pattern(row[key], SHA)
                   for key in ("overlap_base", "overlap_observed_base"))
            or row["stable_event"] is not None and not _pattern(row["stable_event"], DIGEST)):
        return False
    fields = row["values"]
    if not isinstance(fields, dict) or not fields.keys() <= EVENT_FIELDS:
        return False
    for field, value in fields.items():
        if value is None:
            continue
        if field in ("head", "base_sha") and _pattern(value, SHA):
            continue
        if field == "base" and isinstance(value, str) and 0 < len(value) <= 1024 and value.isprintable():
            continue
        if field in ("dependencies", "bot", "optional_failures", "required_checks") and _pattern(value, DIGEST):
            continue
        if field in ("draft", "conflict") and type(value) is bool:
            continue
        if field == "number" and type(value) is int and 0 <= value < 2**32:
            continue
        allowed = {
            "state": ("OPEN", "CLOSED", "MERGED"),
            "checks": ("unknown", "pending", "failed", "passed", "not_required"),
            "review_decision": ("APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED"),
            "overlap": ("clear", "overlap", "unknown"),
        }
        if field not in allowed or value not in allowed[field]:
            return False
    activity = row["activity"]
    return isinstance(activity, dict) and activity.keys() <= ACTIVITY and all(
        isinstance(records, dict) and len(records) <= 100
        and all(_pattern(identifier, DIGEST) and
                (type(value) is bool if field == "thread_resolution" else _activity_time(value, now + 60))
                for identifier, value in records.items())
        for field, records in activity.items()
    )


def _decode(raw: bytes, stamp: float) -> Record:
    try:
        cursor = json.loads(raw)
        if (not isinstance(cursor, dict)
                or set(cursor) != {"version", "uuid", "filters", "selection", "time", "offset", "cooldown", "rows"}
                or type(cursor["version"]) is not int or cursor["version"] != 1
                or not _pattern(cursor["uuid"], PROJECT_UUID)
                or not _pattern(cursor["selection"], DIGEST)
                or not _time(cursor["time"], stamp + 60)
                or not _time(cursor["cooldown"], stamp + COOLDOWN + 60)
                or type(cursor["offset"]) is not int or not 0 <= cursor["offset"] < MAX_TARGETS):
            raise ValueError
        filters = cursor["filters"]
        if (not isinstance(filters, list) or len(filters) != 2
                or any(value is not None and (not isinstance(value, str) or not 0 < len(value) <= 255
                                              or not value.isprintable()) for value in filters)
                or filters[1] and not filters[0]):
            raise ValueError
        rows = cursor["rows"]
        if (not isinstance(rows, dict) or len(rows) > MAX_TARGETS
                or any(not _pattern(key, DIGEST) or not _prior(row, stamp) for key, row in rows.items())):
            raise ValueError
        return cursor
    except (ValueError, TypeError, RecursionError):
        raise InvalidCursor("Invalid or unsupported PR cursor") from None


def decode_cursor(token: str, *, now: float | None = None) -> Record:
    try:
        if not token or len(token) > MAX_CURSOR:
            raise ValueError
        raw = base64.b64decode(token, altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        raise InvalidCursor("Invalid or unsupported PR cursor") from None
    return _decode(raw, time.time() if now is None else now)


def encode_cursor(cursor: Record, target_count: int) -> str | None:
    if target_count > MAX_TARGETS:
        return None
    chunks = []
    length = 0
    for chunk in json.JSONEncoder(sort_keys=True, separators=(",", ":")).iterencode(cursor):
        length += len(chunk)
        if 4 * ((length + 2) // 3) > MAX_CURSOR:
            return None
        chunks.append(chunk)
    return base64.urlsafe_b64encode("".join(chunks).encode()).decode("ascii")


def _file_stamp(info: os.stat_result) -> tuple[int, int, int, int, int]:
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
            or info.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
        raise InvalidCursor("PR cursor file must be a private regular file owned by you")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class CursorFile:
    """Read a private cursor and publish its replacement only if the original is unchanged."""

    def __init__(self, name: str) -> None:
        if not name:
            raise InvalidCursor("PR cursor file path must not be empty")
        self.path = Path(name).absolute()
        if not self.path.name or ".." in self.path.parts:
            raise InvalidCursor("Invalid PR cursor file path")

    @contextmanager
    def locked(self) -> Iterator["CursorFile"]:
        with self._directory() as directory:
            self.parent = self._parent(directory)
            root = ".baton-pr-cursor-locks"
            try:
                os.mkdir(root, 0o700, dir_fd=directory)
            except FileExistsError:
                pass
            locks = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            try:
                self._parent(locks)
                # Use the same filename lookup as the cursor, including on case-insensitive filesystems.
                lock = os.open(self.path.name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                               0o600, dir_fd=locks)
                try:
                    if _file_stamp(os.fstat(lock))[2]:
                        raise InvalidCursor("PR cursor lock is not an empty private file")
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        raise CursorBusy("PR cursor file is in use. Retry after the other command finishes.") from None
                    self.stamp = self._stamp(directory)
                    self.retained = self._read(directory)
                    yield self
                finally:
                    os.close(lock)
            finally:
                os.close(locks)

    def _read(self, directory: int) -> Record | None:
        if self.stamp is None:
            return None
        descriptor = os.open(self.path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as stream:
            if _file_stamp(os.fstat(descriptor)) != self.stamp:
                raise InvalidCursor("PR cursor file changed while opening")
            raw = stream.read(MAX_CURSOR_FILE + 1)
            if len(raw) > MAX_CURSOR_FILE or _file_stamp(os.fstat(descriptor)) != self.stamp:
                raise InvalidCursor("PR cursor file is too large or changed while reading")
        return _decode(raw, time.time())

    @contextmanager
    def _directory(self) -> Iterator[int]:
        root = Path(self.path.anchor)
        try:
            directory = open_artifact(root, self.path.parent.relative_to(root))
        except OSError:
            parent = next((part for part in reversed(self.path.parents) if part.is_symlink()), None)
            if parent is not None:
                raise InvalidCursor(
                    f"PR cursor parent {str(parent)!r} is a symlink. Run pwd -P in the cursor directory "
                    "and pass the physical path to --cursor-file."
                ) from None
            raise
        try:
            yield directory
        finally:
            os.close(directory)

    @staticmethod
    def _parent(directory: int) -> tuple[int, int]:
        info = os.fstat(directory)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            raise InvalidCursor("PR cursor directory must be owned by you and writable only by you")
        return info.st_dev, info.st_ino

    def _stamp(self, directory: int) -> tuple[int, int, int, int, int] | None:
        try:
            return _file_stamp(os.stat(self.path.name, dir_fd=directory, follow_symlinks=False))
        except FileNotFoundError:
            return None

    def save(self, cursor: Record) -> None:
        raw = json.dumps(cursor, sort_keys=True, separators=(",", ":")).encode()
        if len(raw) > MAX_CURSOR_FILE:
            raise InvalidCursor("PR cursor file is too large. Use narrower filters to resume.")
        with self._directory() as directory:
            if self._parent(directory) != self.parent:
                raise InvalidCursor("PR cursor directory changed during observation")
            temporary = f".baton-pr-cursor-{uuid4().hex}"
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(raw)
                if self._stamp(directory) != self.stamp:
                    raise InvalidCursor("PR cursor file changed during observation")
                if self.stamp is None:
                    os.link(temporary, self.path.name, src_dir_fd=directory, dst_dir_fd=directory,
                            follow_symlinks=False)
                else:
                    os.replace(temporary, self.path.name, src_dir_fd=directory, dst_dir_fd=directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
