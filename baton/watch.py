"""Bounded, read-only PR monitoring shared by the CLI and the dashboard."""

import argparse
from collections.abc import Callable
import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import cached_property
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from types import FrameType
from typing import Any

from .artifacts import read_artifact
from .errors import ProjectError
from .gitutil import common_dir
from .manager import Manager
from .manifest import entries, member_name
from .native import github_repository_for_remote
from .pr_monitor import Tracker
from .slots import PROJECT_UUID, parse_active_project
from .storage_names import registry_directory
from .web import prs
from .web.attention import branch_status

INTERVAL = 60
CALL_LIMIT = 30
RECORD_LIMIT = 2 * 1024 * 1024
Record = dict[str, Any]


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _git(source: Path, deadline: float, *args: str) -> str:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ProjectError("Lookup deadline reached.")
    try:
        code, output = prs._run(["git", *args], source, min(remaining, prs.CALL_TIMEOUT))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise ProjectError("Local Git lookup unavailable.") from None
    if code or not output.strip():
        raise ProjectError("Local Git lookup failed.")
    return output.strip()


class ObservationManager(Manager):
    """Resolve the registry once per read, including any archive and owner lookups."""

    def __init__(self, deadline: float | None = None) -> None:
        super().__init__()
        self.deadline = deadline
        self.unavailable_selectors: set[str] = set()

    @cached_property
    def state_dir(self) -> Path:  # type: ignore[override]
        if self.deadline is None:
            return super().state_dir
        common = common_dir(self.repo, read_git=lambda path, *args: _git(path, self.deadline, *args))
        return registry_directory(common)


def load_projects(manager: ObservationManager) -> list[str]:
    """Load an existing registry without taking a repair path, including on concurrent removal."""
    directory = manager.layout / "projects"
    records = []
    usable = set()
    warnings = []
    try:
        paths = []
        with os.scandir(directory) as stream:
            for item in stream:
                if manager.deadline is not None and time.monotonic() >= manager.deadline:
                    raise ProjectError("Registry lookup deadline reached.")
                if item.name.endswith(".json"):
                    paths.append(directory / item.name)
        paths.sort()
    except OSError:
        raise ProjectError("Project registry unavailable.") from None
    for path in paths:
        if manager.deadline is not None and time.monotonic() >= manager.deadline:
            raise ProjectError("Registry lookup deadline reached.")
        try:
            raw = read_artifact(directory, Path(path.name), RECORD_LIMIT)
            if len(raw) > RECORD_LIMIT:
                raise ValueError
            project = parse_active_project(path, raw.decode())
            if not PROJECT_UUID.fullmatch(project["uuid"]):
                raise ValueError
            # Even a damaged project can have a valid claim on a coordinator slot.
            records.append(project)
            if (not isinstance(project["name"], str)
                    or not isinstance(project["state"], str) or not isinstance(project["repos"], list)
                    or not isinstance(project.get("previous_names", []), list)
                    or not all(isinstance(alias, str) for alias in project.get("previous_names", []))
                    or not Path(project["artifacts_path"]).is_absolute()):
                raise ValueError
            for repo in project["repos"]:
                if (not isinstance(repo["id"], str) or not Path(repo["source"]).is_absolute()
                        or not Path(repo["common_dir"]).is_absolute() or not isinstance(repo["base_ref"], str)
                        or not isinstance(repo.get("stacks", []), list)
                        or not all(isinstance(stack.get("root"), str) for stack in repo.get("stacks", []))
                        or not all(isinstance(entry["branch"], str) and Path(entry["path"]).is_absolute()
                                   and isinstance(entry["base_ref"], str)
                                   and isinstance(member_name(entry), (str, type(None)))
                                   for entry in entries(repo, include_retired=True))):
                    raise ValueError
            usable.add(path.stem)
        except (OSError, ProjectError, KeyError, TypeError, ValueError, AttributeError, RecursionError):
            warnings.append(f"Unavailable project record: {path.name}")
    assembled = manager.assemble_projects(records)
    manager.state["projects"] = {}
    manager.unavailable_selectors.clear()
    for key, project in assembled.items():
        if manager.record_name(project) in usable:
            manager.state["projects"][key] = project
        else:
            aliases = project.get("previous_names")
            names = [project.get("name"), project.get("slot"), project["uuid"]]
            if isinstance(aliases, list):
                names.extend(aliases)
            manager.unavailable_selectors.update(name for name in names if isinstance(name, str))
    return warnings


def _targets(projects: list[Record]) -> dict[tuple, Record]:
    result = {}
    for project in projects:
        if project["state"] != "active" or not project.get("slot"):
            continue
        for repo in project["repos"]:
            for entry in entries(repo):
                member = member_name(entry)
                key = (project["uuid"], repo["id"], repo["source"], member, entry["branch"])
                result[key] = dict(project=project["uuid"], name=project["name"], repo=repo["id"],
                                   member=member, branch=entry["branch"], manifest=repo)
    return result


def _origin(repo: Record, deadline: float) -> str:
    source = Path(repo["source"])
    common = common_dir(source, read_git=lambda path, *args: _git(path, deadline, *args))
    if common != Path(repo["common_dir"]):
        raise ProjectError("Source checkout identity changed.")
    remote = _git(source, deadline, "config", "--get", "remote.origin.url")
    repository = github_repository_for_remote(remote)
    if repository is None:
        raise ProjectError("Not a GitHub repository.")
    return repository


def _notify(changes: list[Record], deadline: float) -> str | None:
    first = changes[0]
    label = "".join(c for c in first["name"] if c.isprintable() and c not in "<>&")[:64]
    message = f"Baton · {label} #{first['number']} · {', '.join(first['changes'])}"
    if len(changes) > 1:
        message += f" and {len(changes) - 1} more PRs"
    if sys.platform == "darwin":
        args = ["osascript", "-e", "on run argv", "-e", 'display notification (item 1 of argv) with title "Baton"',
                "-e", "end run", message]
    elif sys.platform.startswith("linux"):
        args = ["notify-send", "--", "Baton", message]
    else:
        return "Desktop notifications unsupported on this system."
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    try:
        if prs._run(args, Path.home(), min(remaining, 2.0))[0] == 0:
            return None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return "Desktop notification unavailable."


class Monitor:
    """One polling stream. Only publish comparisons after rechecking active membership."""

    def __init__(self, notify: bool, tracker_factory: Callable[[tuple], Tracker] | None = None) -> None:
        self.notify = notify
        self.tracker_factory = tracker_factory
        self.projects: list[Record] = []
        self.registry_warnings: list[str] = []
        self.trackers: dict[tuple, Tracker] = {}
        self.rows: dict[tuple, Record] = {}
        self.offset = 0
        self.active: set[str] | None = None
        self.limited_until = 0.0

    def _observe(self, key: tuple, target: Record, deadline: float,
                 limited: threading.Event) -> tuple[str | None, Tracker | None, Record]:
        repo = target["manifest"]
        try:
            if limited.is_set() or time.monotonic() >= deadline:
                return None, None, {"deferred": True}
            repository = _origin(repo, deadline)
            branch = target["branch"]
            base, tip = branch_status(repo, deadline, branch)[branch]
            if tip is None:
                raise ProjectError("Cannot verify registered branch.")
            if limited.is_set():
                return None, None, {"deferred": True}
            identity = (*key, repository)
            previous = self.trackers.get(identity)
            tracker = (copy.deepcopy(previous) if previous is not None else
                       self.tracker_factory(identity) if self.tracker_factory else Tracker())
            observation = dict(target, source=Path(repo["source"]), repository=repository, base=base, tip=tip)
            if self.tracker_factory is not None:
                observation["cooldown_event"] = limited
            sample = tracker.sample(observation, deadline)
            if sample["rate_limited"]:
                limited.set()
            if sample["usable"]:
                sample["local"] = (base, tip)
            return repository, tracker, sample
        except (OSError, KeyError, TypeError, ValueError, AttributeError, ProjectError) as error:
            return None, None, {"warning": str(error) if isinstance(error, ProjectError)
                                else "Branch unavailable", "usable": False}

    def poll(self, projects: list[Record], deadline: float, *, batch: list[tuple] | None = None,
             selected: set[tuple] | None = None) -> tuple[dict[tuple, Record], list[str]]:
        targets = _targets(projects)
        if selected is not None:
            targets = {key: target for key, target in targets.items() if key in selected}
        keys = sorted(targets, key=str)
        start = self.offset % max(1, len(keys))
        order = (keys[start:] + keys[:start])[:CALL_LIMIT // 2] if batch is None else batch
        warnings = []
        if time.monotonic() < self.limited_until:
            order = []
            warnings.append("GitHub rate limit reached.")
        # Reserve time for the membership check even if GitHub hangs.
        work_until = deadline - min(2.0, max(0.0, deadline - time.monotonic()) / 4)
        limited = threading.Event()
        with ThreadPoolExecutor(max_workers=6) as pool:
            pending = {k: pool.submit(self._observe, k, targets[k], work_until, limited) for k in order}
            attempts = {k: future.result() for k, future in pending.items()}
        if limited.is_set():
            warnings.append("GitHub rate limit reached.")
            self.limited_until = time.monotonic() + 300
        if batch is None:
            self.offset = start + (min(len(order), 6) if time.monotonic() >= work_until else len(order))
        current = ObservationManager(deadline)
        registry_warnings = load_projects(current)
        warnings.extend(registry_warnings)
        registered = list(current.state["projects"].values())
        self.projects = registered
        self.registry_warnings = registry_warnings
        self.active = None if registry_warnings else {p["uuid"] for p in registered if p.get("slot")}
        live = {k: v for k, v in _targets(registered).items() if k in targets}
        valid = {}
        for key, (repository, _, _) in attempts.items():
            if repository and key in live and key[:3] not in valid:
                try:
                    valid[key[:3]] = _origin(live[key]["manifest"], deadline)
                except ProjectError:
                    valid[key[:3]] = None

        now = timestamp()
        rows = {}
        changed = []
        for key, target in live.items():
            previous = self.rows.get(key, {}).copy()
            previous.pop("deferred", None)
            repository, tracker, sample = attempts.get(key, (None, None, {"warning": "Lookup deferred"}))
            verified = valid.get(key[:3])
            if verified and previous.get("repository") != verified:
                previous = {}
            if tracker is not None:
                verified_branch = targets[key]["manifest"] == target["manifest"] and verified == repository
                if verified_branch and sample.get("usable"):
                    try:
                        branch = target["branch"]
                        current_branch = branch_status(target["manifest"], deadline, branch)[branch]
                        verified_branch = sample.pop("local") == current_branch
                    except (ProjectError, OSError, ValueError, TypeError, KeyError, AttributeError):
                        verified_branch = False
                if not verified_branch:
                    sample = {"warning": "Could not verify the current branch identity."}
                else:
                    self.trackers[(*key, repository)] = tracker
            info = {k: v for k, v in target.items() if k != "manifest"}
            info["repository"] = verified or previous.get("repository")
            if key not in attempts or sample.get("deferred"):
                rows[key] = {**previous, **info, "deferred": True, "changes": {}, "suggestion": None,
                             "degraded": False, "recovered": False, "usable": False}
                continue
            if sample.get("usable"):
                row = dict(info, **sample, observed_at=now)
                if sample.get("number") == previous.get("number"):
                    row.update(latest=previous.get("latest"), changed_at=previous.get("changed_at"))
            else:
                row = {**previous, **info, "warning": sample["warning"], "usable": False,
                       "suggestion": None, "stale": True, "changes": {}}
            if row["changes"]:
                row.update(latest=row["changes"], changed_at=now)
                changed.append(row)
            row["degraded"] = bool(row.get("warning") and not previous.get("warning"))
            row["recovered"] = bool(previous.get("warning") and not row.get("warning"))
            rows[key] = row
        self.rows = rows
        self.trackers = {k: v for k, v in self.trackers.items() if k[:-1] in live
                         and (not valid.get(k[:3]) or valid[k[:3]] == k[-1])}
        if changed and self.notify:
            try:
                warning = _notify(changed, deadline)
            except TimeoutError:
                warnings.append("Desktop notification skipped at deadline.")
            else:
                if warning:
                    warnings.append(warning)
                    self.notify = False
        return rows, warnings


class WebMonitor:
    """One on-demand poll per server, independent of page refreshes and tab count."""

    def __init__(self, notify: bool = False) -> None:
        self.monitor = Monitor(notify)
        self.lock = threading.Lock()
        self.worker: threading.Thread | None = None
        self.next_poll = 0.0
        self.rows: dict[tuple, Record] = {}
        self.warnings: list[str] = []
        self.closed = False

    def snapshot(self, projects: list[Record], start: bool = True) -> tuple[list[Record], list[str]]:
        targets = _targets(projects)
        with self.lock:
            now = time.monotonic()
            if (start and not self.closed and now >= self.next_poll
                    and not (self.worker and self.worker.is_alive())):
                self.next_poll = now + INTERVAL
                self.worker = threading.Thread(target=self._refresh, args=(projects, now + prs.TOTAL_BUDGET))
                self.worker.start()
            rows = []
            for key, target in targets.items():
                if key in self.rows:
                    rows.append(self.rows[key])
                elif self.worker and self.worker.is_alive():
                    rows.append({**{k: v for k, v in target.items() if k != "manifest"}, "checking": True})
                else:
                    rows.append({"project": target["project"], "branch": target["branch"],
                                 "repo": target["repo"], "warning": "Awaiting next PR scan"})
            return rows, list(self.warnings)

    def _refresh(self, projects: list[Record], deadline: float) -> None:
        try:
            rows, warnings = self.monitor.poll(projects, deadline)
        except (OSError, ProjectError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            warnings = ["PR refresh unavailable."]
            rows = {k: dict(row, stale=True, usable=False, suggestion=None, warning=warnings[0])
                    for k, row in self.rows.items()}
        with self.lock:
            self.rows, self.warnings = rows, warnings

    def close(self) -> None:
        with self.lock:
            self.closed = True
            worker = self.worker
        if worker:
            worker.join()


def _print(kind: str, payload: Record, as_json: bool) -> None:
    if as_json:
        print(json.dumps({"version": 1, "type": kind, "time": timestamp(), **payload}), flush=True)
        return
    if kind in ("warning", "summary"):
        message = payload["message"] + (" Partial coverage." if payload.get("partial") else "")
    else:
        label = f"{payload['name']} · {payload['repo']} · {payload['branch']}"
        if payload.get("number"):
            label += f" #{payload['number']}"
        if kind == "change":
            description = ", ".join(f"{k}: {v[1]}" if k not in ("comment", "review") else f"new {k}"
                                    for k, v in payload["changes"].items())
        elif payload.get("number"):
            description = f"{payload['state']} · required checks {payload.get('checks') or 'unknown'}"
            if payload.get("conflict"):
                description += " · conflict"
            if payload.get("check_failure"):
                description += " · failing CI"
            if payload.get("review_decision"):
                description += " · " + payload["review_decision"]
        else:
            description = "no pull request" if payload.get("usable") else "unavailable"
        message = " · ".join(str(v) for v in (label, description, payload.get("warning"),
                                               payload.get("url"), payload.get("suggestion")) if v)
    print(f"{kind}: {''.join(c for c in message if c.isprintable())}", flush=True)


def watch(args: argparse.Namespace, stopped: threading.Event) -> int:
    deadline = time.monotonic() + args.timeout
    monitor = Monitor(args.notify)
    selected = None
    usable = False
    old_warnings: list[str] = []
    seen: dict[tuple, str] = {}
    rounds = 0

    def finish(code: int, message: str) -> int:
        deferred = sum(bool(row.get("deferred")) for row in monitor.rows.values())
        partial = bool(old_warnings or deferred or any(row.get("warning") for row in monitor.rows.values()))
        _print("summary", {"message": message, "exit_code": code, "rounds": rounds,
                           "partial": partial, "deferred": deferred},
               args.json)
        return code

    while not stopped.is_set() and time.monotonic() < deadline:
        started = time.monotonic()
        until = min(started + prs.TOTAL_BUDGET, deadline)
        rounds += 1
        try:
            manager = ObservationManager(until)
            warnings = load_projects(manager)
            projects = list(manager.state["projects"].values())
            if args.selector:
                if selected is None:
                    if args.selector in manager.unavailable_selectors:
                        raise ProjectError("Selector matches an unavailable project.")
                    try:
                        selected = manager.project(args.selector)["uuid"]
                    except ProjectError as error:
                        if warnings:
                            raise ProjectError("Selected project unavailable in incomplete registry.") from error
                        return finish(1, str(error))
                projects = [p for p in projects if p["uuid"] == selected and p.get("slot")]
                if not projects and not warnings:
                    return finish(1, "Selected project is no longer active.")
                if not projects:
                    raise ProjectError("Selected project unavailable.")
            rows, problems = monitor.poll(projects, until)
            warnings.extend(problems)
            if selected and monitor.active is not None and selected not in monitor.active:
                return finish(1, "Selected project is no longer active.")
        except (ProjectError, OSError, ValueError) as error:
            rows, warnings = {}, [str(error)]
        if stopped.is_set():
            return 130
        for warning in dict.fromkeys(warnings):
            if warning not in old_warnings:
                _print("warning", {"message": warning}, args.json)
        old_warnings = warnings
        changed = False
        seen = {key: origin for key, origin in seen.items() if key in monitor.rows}
        for key, row in rows.items():
            if row.get("deferred"):
                continue
            if row["changes"]:
                kind = "change"
                changed = True
            elif row["usable"] and seen.get(key) != row["repository"]:
                kind = "baseline"
            elif row["degraded"] or row["recovered"]:
                kind = "degraded" if row["degraded"] else "recovered"
            else:
                continue
            _print(kind, row, args.json)
            if row["usable"]:
                seen[key] = row["repository"]
        usable |= any(row["usable"] for row in rows.values())
        if args.wait and changed:
            return finish(0, "PR change observed.")
        stopped.wait(max(0.0, min(deadline, started + INTERVAL) - time.monotonic()))
    if stopped.is_set():
        return 130
    if not usable:
        return finish(1, "No usable PR observations.")
    return finish(3, "Wait timed out.") if args.wait else finish(0, "Watch complete.")


def _interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="baton watch", description="Observe pull requests for active projects.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--selector", metavar="PROJECT")
    group.add_argument("--all", action="store_true", help="Monitor all active projects")
    parser.add_argument("--wait", action="store_true", help="Return on the first change after baseline")
    parser.add_argument("--timeout", type=float, default=600, metavar="SECONDS", help="Duration (default 600, max 3600)")
    parser.add_argument("--json", action="store_true", help="Emit one JSON record per line")
    parser.add_argument("--notify", action="store_true", help="Send desktop notifications for observed changes")
    args = parser.parse_args(argv)
    if args.selector is not None and not args.selector.strip():
        parser.error("Project selector must not be empty")
    if not math.isfinite(args.timeout) or not 0 < args.timeout <= 3600:
        parser.error("--timeout must be positive and at most 3600 seconds")
    stopped = threading.Event()
    interrupt = signal.signal(signal.SIGINT, _interrupt)
    previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        # Keep signals on the main thread so an interrupt cannot orphan a child mid-spawn.
        with ThreadPoolExecutor(max_workers=1) as worker:
            try:
                return worker.submit(watch, args, stopped).result()
            except KeyboardInterrupt:
                stopped.set()
                prs.terminate_all()
                return 130
    finally:
        signal.signal(signal.SIGTERM, previous)
        signal.signal(signal.SIGINT, interrupt)
