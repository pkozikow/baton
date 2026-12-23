"""Bounded local evidence for the dashboard and watcher."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial as bind
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import subprocess
import threading
import time
from typing import Any, Callable, Iterator

from blackboard import BlackboardError
from ..artifacts import open_artifact, read_artifact, unsafe_artifact_path
from ..blackboard_sqlite import SQLiteBlackboard, unanswered_questions
from ..errors import ProjectError
from ..manifest import entries
from ..review_records import (RECORD, RECORD_LIMIT, RUN_DIRECTORY_KINDS, RUN_ID, coverage, effective_status,
                              temporary_root, validate_record)
from ..status import comparison_bases
from ..tasks import task_observation
from . import prs

BOARD_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_BOARD_CACHE: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
_CACHE_LIMIT = 20
_BOARD_ROW_LIMIT = 200
_FILE_SCAN_LIMIT = 4096
_RUN_SCAN_LIMIT = 256
_CHILD_TIMEOUT = 0.5
LOCAL_GIT = ("env", "GIT_ALLOW_PROTOCOL=", "GIT_ATTR_NOSYSTEM=1", "GIT_NO_LAZY_FETCH=1",
             "GIT_GRAFT_FILE=", "GIT_NO_REPLACE_OBJECTS=1", "git")
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_REF_SYNTAX = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _call(args: list[str], directory: Path, deadline: float) -> tuple[int, str]:
    remaining = deadline - time.monotonic()
    if remaining > 0:
        try:
            code, output = prs._run(args, directory, min(_CHILD_TIMEOUT, remaining))
            return code, output.strip()
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
    return -1, ""


def _git(path: Path, deadline: float, *args: str) -> tuple[int, str]:
    return _call([*LOCAL_GIT, *args], path, deadline)


def read_stack_catalog(path: Path, deadline: float) -> bytes:
    if time.monotonic() >= deadline:
        raise TimeoutError("Stack comparison budget expired.")
    if unsafe_artifact_path(path.parent):
        raise ValueError("Unsafe stack catalog directory.")
    data = read_artifact(path.parent, PurePosixPath(path.name), limit=RECORD_LIMIT)
    if len(data) > RECORD_LIMIT:
        raise ValueError("Stack catalog exceeds the read limit.")
    return data


def _base_status(repo: dict[str, Any], deadline: float, *, check_ancestry: bool = True,
                 cleaning: bool = False) -> dict[str, dict[str, Any]]:
    def ancestor(path: Path, base: str, head: str) -> int:
        return _git(path, deadline, "merge-base", "--is-ancestor", base, head)[0]

    return comparison_bases(repo, allow_missing=cleaning, read=lambda path: read_stack_catalog(path, deadline),
                            ancestor=ancestor if check_ancestry else None)[0]


def _checkout(repo: dict[str, Any], entry: dict[str, Any], deadline: float, git: Callable,
              *checks: str) -> tuple[str, list[str]] | None:
    path = Path(entry["path"])

    try:
        if not path.is_absolute() or unsafe_artifact_path(path):
            return None
        code, output = git(path, deadline, "rev-parse", "--path-format=absolute", "--git-common-dir",
                            "--show-toplevel", "HEAD", *checks, "--symbolic-full-name", "HEAD")
        if code:
            return None
        common, root, sha, *evidence, ref = output.splitlines()
        if (Path(common).resolve() != Path(repo["common_dir"]) or Path(root).resolve() != path.resolve()
                or ref != f"refs/heads/{entry['branch']}"):
            return None
        return (sha, evidence) if _OID.fullmatch(sha) else None
    except (OSError, ValueError):
        return None


def _head(repo: dict[str, Any], entry: dict[str, Any], deadline: float, git: Callable = _git) -> str | None:
    checkout = _checkout(repo, entry, deadline, git)
    return checkout[0] if checkout and not checkout[1] else None


def branch_status(repo: dict[str, Any], deadline: float, only: str | set[str] | None = None) -> dict[str, tuple[str | None, str | None]]:
    """Expected PR base and verified local tip for each live branch."""
    if isinstance(only, str):
        only = {only}
    bases = _base_status(repo, deadline, check_ancestry=False)
    branches = {}
    for entry in entries(repo):
        branch = entry["branch"]
        if only is not None and branch not in only:
            continue
        base = bases[branch]
        branches[branch] = base["pr_base"] if base["base_reliable"] else None, _head(repo, entry, deadline)
    return branches


def _empty_summary(observed_at: str) -> dict[str, Any]:
    return dict(attention=[], follow_up=[], working=[], unknown=[], info=[], human=False,
                task_counts={}, observed_at=observed_at, board_observed_at=None, last_activity=None, reviews=[])


def _board_evidence(board: SQLiteBlackboard, deadline: float) -> dict[str, Any]:
    result = _empty_summary(_now())
    with board.observation(deadline) as connection:
        questions = unanswered_questions(connection, _BOARD_ROW_LIMIT + 1)
        human = next((q for q in questions if q["recipient"] == "human"), None)
        if human is None and len(questions) > _BOARD_ROW_LIMIT:
            human = next(iter(unanswered_questions(connection, 1, recipient="human")), None)
        try:
            counts, tasks, partial = task_observation(connection, _BOARD_ROW_LIMIT)
        except (sqlite3.DataError, sqlite3.OperationalError, RecursionError):
            counts, tasks, partial = None, [], True
        try:
            last = connection.execute(
                "SELECT time FROM events WHERE actor != 'framework' ORDER BY seq DESC LIMIT 1").fetchone()
        except sqlite3.OperationalError:
            last = None
    result["task_counts"] = counts
    result["human"] = human is not None
    for q in questions[:_BOARD_ROW_LIMIT]:
        result["attention"].append(f"Unanswered question from {q['author']} to {q['recipient']} · {q['created_at']}")
    if human is not None and human not in questions[:_BOARD_ROW_LIMIT]:
        result["attention"].append(f"Unanswered question from {human['author']} to human · {human['created_at']}")
    for task in tasks:
        label = f"{task['title']} · {task['updated_at']}"
        if task["held"]:
            result["attention"].append(f"Held task failure · {label}")
        if "cancelled" in task["blockers"]:
            result["attention"].append(f"Cancelled prerequisite · {label}")
        if task["state"] == "in_progress":
            result["working"].append(f"In progress · {label}")
        if task["blockers"] - {"cancelled"}:
            result["working" if task["state"] == "in_progress" else "info"].append(f"Waiting on prerequisites · {label}")
    if last is not None:
        result["last_activity"] = last[0]
    if len(questions) > _BOARD_ROW_LIMIT or partial:
        result["unknown"].append(f"Board summary incomplete · {result['observed_at']}")
    return result


def _board(manager: Any, project: dict[str, Any], deadline: float, result: dict[str, Any]) -> None:
    info = project.get("blackboard")
    if not isinstance(info, dict) or not isinstance(info.get("generation"), str):
        result["unknown"].append(f"Board unavailable · {result['observed_at']}")
        return
    uuid = project["uuid"]
    key = uuid, info["generation"]
    with _CACHE_LOCK:
        for cached in list(_BOARD_CACHE):
            if cached[0] == uuid and cached != key:
                del _BOARD_CACHE[cached]
    busy = not BOARD_LOCK.acquire(blocking=False)
    evidence = None
    if not busy:
        try:
            evidence = _board_evidence(manager.board_for(project), min(deadline, time.monotonic() + _CHILD_TIMEOUT))
        except BlockingIOError:
            busy = True
        except (BlackboardError, sqlite3.Error) as error:
            cause = error.__cause__ or error
            busy = (getattr(cause, "sqlite_errorcode", -1) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
        except (ProjectError, OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError):
            pass
        finally:
            BOARD_LOCK.release()

    stale = None
    with _CACHE_LOCK:
        if evidence is not None:
            _BOARD_CACHE.pop(key, None)
            _BOARD_CACHE[key] = (evidence["observed_at"], evidence)
            if len(_BOARD_CACHE) > _CACHE_LIMIT:
                del _BOARD_CACHE[next(iter(_BOARD_CACHE))]
        elif busy and key in _BOARD_CACHE:
            stale, evidence = _BOARD_CACHE[key]
        elif not busy:
            _BOARD_CACHE.pop(key, None)
    if evidence is None:
        state = "busy" if busy else "unavailable"
        result["unknown"].append(f"Board {state} · {result['observed_at']}")
        return
    if stale is not None:
        result["unknown"].append(f"Board busy · showing evidence from {stale}")
    result["board_observed_at"] = evidence["observed_at"]
    for field in ("attention", "working", "info", "unknown"):
        result[field].extend(evidence[field])
    for field in ("human", "task_counts", "last_activity"):
        result[field] = evidence[field]


def _read_run(directory: int, name: str, owner: int) -> dict[str, Any]:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    run = os.open(name, flags | os.O_DIRECTORY, dir_fd=directory)
    try:
        if os.fstat(run).st_uid != owner:
            raise ValueError("Review directory is owned by another user.")
        fd = os.open(RECORD, flags, dir_fd=run)
        try:
            details = os.fstat(fd)
            if not stat.S_ISREG(details.st_mode) or details.st_uid != owner or details.st_size > RECORD_LIMIT:
                raise ValueError("Review record is unavailable.")
            with open(fd, "rb", closefd=False) as stream:
                data = stream.read(RECORD_LIMIT + 1)
        finally:
            os.close(fd)
        if len(data) > RECORD_LIMIT:
            raise ValueError("Review record exceeds the read limit.")
        record = validate_record(json.loads(data), Path(name) / RECORD)
        return review_metadata(record)
    finally:
        os.close(run)


def review_metadata(record: dict[str, Any]) -> dict[str, Any]:
    details = {key: record.get(key)
               for key in ("id", "repository", "branch", "kind", "focus", "status", "started", "finished",
                           "object_policy", "base_ref", "resolved_base_ref", "base_sha", "head_sha", "merge_base", "pid_start", "plan")}
    # Older runners limited the diff to the launch directory.
    details["diff_root"] = record.get("diff_root", record.get("cwd"))
    if any(value is not None and (not isinstance(value, str) or len(value) > 4096) for value in details.values()):
        raise ValueError("Malformed review metadata.")
    return {**details, "uuid": _project_uuid(record), "pid": record.get("pid") if type(record.get("pid")) is int else None,
            "coverage": coverage(record), "successful": any(r.get("status") == "succeeded" for r in record["reviewers"])}


def _run_records(root: Path, *, saved: bool, deadline: float,
                 implementation_only: bool = False) -> tuple[list[dict[str, Any]], bool]:
    if time.monotonic() >= deadline:
        return [], True
    try:
        if saved and unsafe_artifact_path(root):
            return [], True
        fd = (open_artifact(root, PurePosixPath("reviews")) if saved else
              os.open(root.resolve(), os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY))
    except FileNotFoundError:
        return [], not saved or not root.is_dir()
    except (OSError, ValueError):
        return [], True
    found = []
    partial = False
    owner = os.getuid()
    try:
        with os.scandir(fd) as stream:
            names = []
            for entry in stream:
                if len(names) >= _FILE_SCAN_LIMIT or time.monotonic() >= deadline:
                    partial = True
                    break
                candidate = (not entry.name.startswith(".") if saved else
                             entry.name.startswith(tuple(f"{kind}." for kind in RUN_DIRECTORY_KINDS)))
                if implementation_only and (match := RUN_ID.fullmatch(entry.name)) and match[1] != "implementation":
                    continue
                if candidate:
                    try:
                        if saved and entry.is_file(follow_symlinks=False):
                            continue
                        if saved or entry.stat(follow_symlinks=False).st_uid == owner:
                            names.append(entry.name)
                    except OSError:
                        partial = True
            if len(names) > _RUN_SCAN_LIMIT:
                partial = True
            # Saved directory names include the run timestamp.
            names.sort(reverse=True)
            for name in names[:_RUN_SCAN_LIMIT]:
                if time.monotonic() >= deadline:
                    partial = True
                    break
                try:
                    record = _read_run(fd, name, owner)
                    if saved and record["id"] != name:
                        raise ValueError("Saved record ID differs from its directory.")
                    found.append(record)
                except FileNotFoundError:
                    partial |= saved
                except (OSError, ValueError, RecursionError):
                    partial = True
    except OSError:
        partial = True
    finally:
        os.close(fd)
    return found, partial


def _review_status(record: dict[str, Any], deadline: float) -> str:
    def start(pid: int) -> str | None:
        code, value = _call(["env", "LC_ALL=C", "TZ=UTC", "ps", "-o", "lstart=", "-p", str(pid)], Path("/"), deadline)
        if code or not value:
            raise TimeoutError("Review process start time unavailable.")
        return value

    try:
        return effective_status(record, start=start)
    except (TimeoutError, OverflowError):
        return "unknown"


def _run_order(run: dict[str, Any], field: str) -> tuple[float, str]:
    value = run.get(field)
    if isinstance(value, str):
        try:
            timestamp = datetime.fromisoformat(value)
            if timestamp.tzinfo is not None:
                return timestamp.timestamp(), run["id"]
        except (ValueError, OSError, OverflowError):
            pass
    try:
        date = datetime.strptime(run["id"][:16], "%Y%m%dT%H%M%SZ")
        return date.replace(tzinfo=timezone.utc).timestamp(), run["id"]
    except (ValueError, OSError, OverflowError):
        return 0.0, run["id"]


def saved_reviews(root: Path, deadline: float) -> tuple[list[dict[str, Any]], bool]:
    records, partial = _run_records(root, saved=True, deadline=deadline, implementation_only=True)
    return sorted(records, key=lambda run: _run_order(run, "finished"), reverse=True), partial


def _review_attempts(records: list[dict[str, Any]], branches: set[tuple[str, str]], deadline: float,
                     result: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    snapshots = {}
    attempts: set[tuple[str, ...]] = set()
    for run in sorted(records, key=lambda run: _run_order(run, "started"), reverse=True):
        kind = run.get("kind")
        if kind == "implementation":
            path, branch = run.get("repository"), run.get("branch")
            focus = run.get("focus")
            if not isinstance(path, str) or not isinstance(branch, str) or (path, branch) not in branches:
                continue
            if focus is not None and not isinstance(focus, str):
                result["unknown"].append(f"Malformed review focus · {result['observed_at']}")
                continue
            key = kind, path, branch, focus or "", run.get("diff_root") or ""
            label = f"{Path(path).name}/{branch}" + (f" ({focus})" if focus else "")
            if focus is None and run.get("diff_root") == path and run.get("status") == "completed" and run["successful"]:
                previous = snapshots.get((path, branch))
                if previous is None or _run_order(run, "finished") > _run_order(previous, "finished"):
                    snapshots[path, branch] = run
        elif kind == "plan" and isinstance(run.get("plan"), str):
            key = kind, run["plan"]
            label = "Plan " + Path(run["plan"]).name
        else:
            result["unknown"].append(f"Malformed review target · {result['observed_at']}")
            continue

        if key in attempts:
            continue
        attempts.add(key)
        status = _review_status(run, deadline)
        time_label = run.get("finished") or run.get("started") or result["observed_at"]
        details = f"{label} · {run['coverage']} reviewers succeeded · {time_label}"
        if status in ("failed", "interrupted"):
            result["attention"].append(f"Review {status} · {details}")
        elif status == "running":
            result["working"].append(f"Review running · {details}")
        elif status not in ("completed", "no_changes"):
            result["unknown"].append(f"Review status unavailable · {details}")
    return snapshots


def _project_uuid(run: dict[str, Any]) -> str | None:
    project = run.get("project")
    uuid = project.get("uuid") if isinstance(project, dict) else None
    return uuid if isinstance(uuid, str) else None


def history_available(path: Path, deadline: float, git: Callable = _git) -> bool:
    if not path.is_absolute() or unsafe_artifact_path(path):
        return False
    code, output = git(path, deadline, "rev-parse", "--is-shallow-repository", "--glob=refs/replace/*")
    return not code and output == "false"


def recorded_branch(run: dict[str, Any]) -> str | None:
    resolved = run.get("resolved_base_ref")
    base = resolved or run.get("base_ref")
    if not isinstance(base, str) or not base.startswith(("refs/heads/", "refs/remotes/")):
        return None
    if not resolved and base.startswith("refs/remotes/") and base.endswith("/HEAD"):
        return None
    return base


def _review_checkout(repo: dict[str, Any], entry: dict[str, Any], ref: str, run: dict[str, Any],
                     deadline: float) -> tuple[str | None, str | None]:
    prior, recorded_tip = run.get("head_sha"), run["base_sha"]
    if (not _OID.fullmatch(prior or "") or not _OID.fullmatch(recorded_tip)
            or not ref.startswith(("refs/heads/", "refs/remotes/")) or _REF_SYNTAX.search(ref)):
        return _head(repo, entry, deadline), None
    checkout = _checkout(repo, entry, deadline, _git, "--is-shallow-repository", "HEAD^{commit}",
                         ref, ref + "^{commit}", recorded_tip + "^{commit}", prior + "^{commit}",
                         "--glob=refs/replace/*")
    if checkout is None:
        return None, None
    head, evidence = checkout
    if len(evidence) != 6:
        return head, None
    shallow, head_commit, tip, base_commit, reviewed_base, reviewed_head = evidence
    if (shallow != "false" or head != head_commit or not _OID.fullmatch(tip) or tip != base_commit
            or (reviewed_base, reviewed_head) != (recorded_tip, prior)):
        return head, None
    return head, tip


def review_snapshot(repo: dict[str, Any], entry: dict[str, Any], base: dict[str, Any],
                    run: dict[str, Any] | None, head: str | None, deadline: float, partial: bool,
                    *, tip: str | None = None, dashboard: bool = False, git: Callable = _git) -> dict[str, Any]:
    current = dict(repo=repo["id"], branch=entry["branch"], status="unknown", run_id=None,
                   head=head, reviewed=None, coverage=None, time=None, merge_base=None)
    if run is not None:
        recorded_head = run.get("head_sha")
        recorded_start = run.get("finished")
        current.update(run_id=run["id"], coverage=run["coverage"],
                       reviewed=recorded_head if isinstance(recorded_head, str) and _OID.fullmatch(recorded_head) else None,
                       time=recorded_start if isinstance(recorded_start, str) else None)
    if (partial or not head or not base["base_reliable"] or base["needs_rebase"]
            or (dashboard and tip is None) or time.monotonic() >= deadline):
        return current
    path = Path(entry["path"])
    if not base["base_ref"].startswith(("refs/heads/", "refs/remotes/")):
        return current
    code, merge_base = git(path, deadline, "merge-base", "--all", tip or base["base_ref"], head)
    if code or not _OID.fullmatch(merge_base):
        return current
    current["merge_base"] = merge_base
    if run is None:
        if not partial:
            current["status"] = "no qualifying review"
        return current
    prior = run.get("head_sha")
    old_base = run.get("resolved_base_ref") or run.get("base_ref")
    old_merge = run.get("merge_base")
    if (not current["reviewed"] or not current["time"] or not isinstance(old_base, str) or not old_base
            or not isinstance(old_merge, str) or not _OID.fullmatch(old_merge)):
        return current
    recorded_tip = run.get("base_sha")
    if recorded_tip is not None:
        # Resolving an old short name today cannot prove what it named during the review.
        if not recorded_branch(run):
            return current
        if not _OID.fullmatch(recorded_tip) or len(recorded_tip) != len(head):
            return current
        if not dashboard:
            for oid in {recorded_tip, prior, tip or base["base_ref"]}:
                if git(path, deadline, "cat-file", "-t", oid) != (0, "commit"):
                    return current
        # A moved HEAD already needs follow-up. The detail view verifies the historical pair before showing a delta.
        advanced_for_follow_up = dashboard and prior != head and old_base == base["base_ref"] and old_merge == merge_base
        if (prior, recorded_tip) == (head, tip):
            if merge_base != old_merge:
                return current
        elif not advanced_for_follow_up:
            if git(path, deadline, "merge-base", "--all", recorded_tip, prior) != (0, old_merge):
                return current
    if old_base != base["base_ref"] and recorded_tip is None:
        if git(path, deadline, "check-ref-format", "refs/" + old_base)[0]:
            return current
        code, resolved = git(path, deadline, "rev-parse", "--symbolic-full-name", "--verify",
                             "--end-of-options", old_base)
        if code or not resolved:
            return current
        old_base = resolved
    if old_base != base["base_ref"] or old_merge != merge_base:
        if recorded_tip or not git(path, deadline, "merge-base", "--is-ancestor", old_merge, prior)[0]:
            current["status"] = "base or history changed"
    elif head == prior:
        if not partial:
            current["status"] = "same committed snapshot"
    else:
        code, _ = git(path, deadline, "merge-base", "--is-ancestor", prior, head)
        current["status"] = {0: "new commits", 1: "base or history changed"}.get(code, "unknown")
    return current


def _freshness(repo: dict[str, Any], entry: dict[str, Any], base: dict[str, Any],
               run: dict[str, Any] | None, deadline: float, partial: bool, live: bool) -> dict[str, Any]:
    if (run is not None and run.get("base_sha") is not None and base["base_reliable"]
            and not base["needs_rebase"] and not partial):
        head, tip = _review_checkout(repo, entry, base["base_ref"], run, deadline)
        row = review_snapshot(repo, entry, base, run, head, deadline, partial, tip=tip, dashboard=True)
        if live and row["status"] != "unknown":
            row["delta_available"] = True
            if run.get("object_policy") != "original":
                row["legacy_objects"] = True
    else:
        row = review_snapshot(repo, entry, base, run, _head(repo, entry, deadline), deadline, partial)
    row.pop("merge_base")
    for key in ("head", "reviewed"):
        if row[key]:
            row[key] = row[key][:12]
    return row


def scan(manager: Any, projects: list[dict[str, Any]], deadline: float) -> dict[str, dict[str, Any]]:
    """Read local evidence once for all projects with the same absolute deadline."""
    results = {project["uuid"]: _empty_summary(_now()) for project in projects}
    if not projects:
        return results
    temporary, temp_partial = _run_records(temporary_root(), saved=False,
                                           deadline=min(deadline, time.monotonic() + _CHILD_TIMEOUT))
    temporary_by_project: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in temporary:
        if (uuid := record["uuid"]) in results:
            temporary_by_project[uuid].append(record)
    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = []
        for project in projects:
            uuid = project["uuid"]
            result = results[uuid]
            _board(manager, project, deadline, result)
            saved, saved_partial = _run_records(manager.artifact_directory(project), saved=True,
                                                deadline=min(deadline, time.monotonic() + _CHILD_TIMEOUT))
            runs = {record["id"]: record for record in temporary_by_project[uuid]}
            for record in saved:
                if record["uuid"] in (None, uuid):
                    runs[record["id"]] = record
                else:
                    saved_partial = True
            partial = temp_partial or saved_partial
            if partial:
                result["unknown"].append(f"Review run scan incomplete · {result['observed_at']}")
            for check in _review_checks(project, result, list(runs.values()), deadline, partial):
                pending.append((result, pool.submit(check)))
        for result, future in pending:
            _record_review(result, future.result())
    return results


def add_reviews(project: dict[str, Any], result: dict[str, Any], runs: list[dict[str, Any]],
                deadline: float, partial: bool) -> None:
    for check in _review_checks(project, result, runs, deadline, partial):
        _record_review(result, check())


def _review_checks(project: dict[str, Any], result: dict[str, Any], runs: list[dict[str, Any]],
                   deadline: float, partial: bool) -> Iterator[Callable[[], dict[str, Any]]]:
    branches = {(entry["path"], entry["branch"]) for repo in project["repos"] for entry in entries(repo)}
    snapshots = {} if partial else _review_attempts(runs, branches, deadline, result)
    for repo in project["repos"]:
        try:
            bases = _base_status(repo, deadline, cleaning=project.get("state") == "cleaning")
        except (AttributeError, KeyError, TypeError, ValueError):
            result["unknown"].append(f"Invalid branch data · {repo['id']}")
            continue
        for entry in entries(repo):
            branch = entry["branch"]
            base = bases[branch]
            label = f"{repo['id']}/{branch}"
            if base["needs_rebase"]:
                result["attention"].append(f"Rebase needed · {label}")
            if not base["base_reliable"]:
                if time.monotonic() < deadline:
                    result["attention"].append(f"Base unavailable · {label}")
                result["unknown"].append(f"Base comparison unavailable · {label} · {result['observed_at']}")
            run = snapshots.get((entry["path"], branch))
            yield bind(_freshness, repo, entry, base, run, deadline, partial, project["state"] in ("active", "paused"))


def _record_review(result: dict[str, Any], row: dict[str, Any]) -> None:
    label = f"{row['repo']}/{row['branch']}"
    result["reviews"].append(row)
    if row["status"] in ("new commits", "base or history changed"):
        result["follow_up"].append(f"Review snapshot · {row['status']} · {label}")
    elif row["status"] == "unknown":
        result["unknown"].append(f"Review freshness unavailable · {label} · {result['observed_at']}")
