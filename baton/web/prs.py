"""Pull request state for the web UI, looked up with `gh` under per-call and total time budgets."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import threading
import time
from typing import Any

from ..manifest import entries
from ..native import github_repository_for_remote

LOOKUP_WORKERS = 8
CALL_TIMEOUT = 5.0
TOTAL_BUDGET = 15.0
REAP_TIMEOUT = 5.0
STATES = ("OPEN", "CLOSED", "MERGED")

_lock = threading.Lock()
_children: set[subprocess.Popen[str]] = set()
_closing = False


def _kill(process: subprocess.Popen[str]) -> None:
    # Each lookup leads its own process group, so a wrapper's children go too.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def terminate_all() -> None:
    """Stop and reap every in-flight lookup and refuse new ones; called once when the server stops."""
    global _closing
    with _lock:
        _closing = True
        children = list(_children)
    for process in children:
        _kill(process)
    for process in children:
        # Lookup threads are daemons, so the server would otherwise exit before they reap their child; where
        # PID 1 does not reap orphans, that leaves a zombie per shutdown.
        try:
            process.wait(REAP_TIMEOUT)
        except subprocess.TimeoutExpired:
            pass


class ResponseTooLarge(ValueError):
    pass


def _limited_output(process: subprocess.Popen[str], timeout: float, limit: int, errors: str) -> str:
    assert process.stdout is not None
    deadline = time.monotonic() + timeout
    data = bytearray()
    with selectors.DefaultSelector() as ready:
        ready.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not ready.select(remaining):
                raise subprocess.TimeoutExpired(process.args, timeout)
            chunk = os.read(process.stdout.fileno(), min(65536, limit + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > limit:
                raise ResponseTooLarge("Command output exceeded the byte limit")
    process.wait(timeout=max(0.0, deadline - time.monotonic()))
    return data.decode("utf-8", errors=errors)


def _run(args: list[str], cwd: Path, timeout: float, *, output_limit: int | None = None,
         errors: str = "strict") -> tuple[int, str]:
    with _lock:
        if _closing:
            raise OSError("The web server is stopping.")
        process = subprocess.Popen(args, cwd=cwd, text=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        _children.add(process)
    try:
        try:
            if output_limit is None:
                output, _ = process.communicate(timeout=timeout)
            else:
                output = _limited_output(process, timeout, output_limit, errors)
        except (subprocess.TimeoutExpired, KeyboardInterrupt, OSError, ResponseTooLarge):
            _kill(process)
            if output_limit is None:
                process.communicate()
            else:
                process.wait(REAP_TIMEOUT)
            raise
        return process.returncode, output
    finally:
        if output_limit is not None and process.stdout is not None:
            process.stdout.close()
        with _lock:
            _children.discard(process)


@dataclass
class RepositoryPulls:
    repo: str
    unavailable: str | None = None
    branches: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


def _pull_requests(output: str) -> list[dict[str, Any]]:
    data = json.loads(output)
    if not isinstance(data, list) or any(
            not isinstance(pr, dict) or type(pr.get("number")) is not int or not isinstance(pr.get("title"), str)
            or pr.get("state") not in STATES or not isinstance(pr.get("url"), str) for pr in data):
        raise ValueError("invalid pull request response")
    return data


def _lookup_branch(source: Path, repository: str, branch: str, call_timeout: float,
                   deadline: float) -> list[dict[str, Any]] | str:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return "lookup time budget exhausted"
    try:
        code, output = _run(["gh", "pr", "list", "--repo", repository, "--head", branch, "--state", "all",
                             "--limit", "20", "--json", "number,title,state,url"],
                            source, min(call_timeout, remaining))
        if code:
            return "lookup failed"
        return _pull_requests(output)
    except FileNotFoundError:
        return "gh is not installed"
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "lookup failed"


def lookup(project: dict[str, Any], *, call_timeout: float = CALL_TIMEOUT,
           total_budget: float = TOTAL_BUDGET) -> list[RepositoryPulls]:
    """Look up branches concurrently within one request deadline, keeping manifest order and partial results."""
    deadline = time.monotonic() + total_budget
    result = []
    pending = []
    with ThreadPoolExecutor(max_workers=LOOKUP_WORKERS) as executor:
        for repo in project.get("repos", []):
            pulls = RepositoryPulls(str(repo.get("id")))
            result.append(pulls)
            branches = dict.fromkeys(entry["branch"] for entry in entries(repo, include_retired=True)
                                     if isinstance(entry.get("branch"), str))
            source = Path(str(repo.get("source", "")))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                pulls.unavailable = "lookup time budget exhausted"
                continue
            if not source.is_absolute() or not source.is_dir():
                pulls.unavailable = "source checkout is missing"
                continue
            try:
                code, remote = _run(["git", "-C", str(source), "config", "--get", "remote.origin.url"], source,
                                    min(call_timeout, remaining))
            except (OSError, subprocess.TimeoutExpired):
                pulls.unavailable = "lookup failed"
                continue
            repository = github_repository_for_remote(remote.strip()) if code == 0 else None
            if repository is None:
                pulls.unavailable = "not a GitHub repository"
                continue
            for branch in branches:
                pending.append((pulls, branch, executor.submit(_lookup_branch, source, repository, branch,
                                                              call_timeout, deadline)))
        for pulls, branch, future in pending:
            found = future.result()
            if isinstance(found, str):
                pulls.unavailable = pulls.unavailable or found
            else:
                pulls.branches[branch] = found
    return result
