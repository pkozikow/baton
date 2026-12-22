"""Bounded, caller-retained comparison state for detailed PR observations."""

import base64
import binascii
from datetime import datetime
import json
import math
import re
import time
from typing import Any

from .slots import PROJECT_UUID
from .pr_monitor import SHA

MAX_CURSOR = 64 * 1024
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


def decode_cursor(token: str, *, now: float | None = None) -> Record:
    stamp = time.time() if now is None else now
    try:
        if not token or len(token) > MAX_CURSOR:
            raise ValueError
        raw = base64.b64decode(token, altchars=b"-_", validate=True)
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
    except (ValueError, TypeError, RecursionError, binascii.Error):
        raise InvalidCursor("Invalid or unsupported PR cursor") from None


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
