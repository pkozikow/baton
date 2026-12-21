"""Bounded, read-only PR monitoring shared by the CLI and the dashboard."""

import argparse
import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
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


def load_projects(manager: Manager, deadline: float) -> list[str]:
    """Load an existing registry without taking a repair path, including on concurrent removal."""
    common = _git(manager.repo, deadline, "rev-parse", "--path-format=absolute", "--git-common-dir")
    directory = registry_directory(Path(common)) / "v2" / "projects"
    records = []
    warnings = []
    try:
        paths = sorted(directory.iterdir())
    except OSError:
        raise ProjectError("Project registry unavailable.") from None
    for path in paths:
        if path.suffix != ".json":
            continue
        if time.monotonic() >= deadline:
            raise ProjectError("Registry lookup deadline reached.")
        try:
            raw = read_artifact(directory, Path(path.name), RECORD_LIMIT)
            if len(raw) > RECORD_LIMIT:
                raise ValueError
            project = parse_active_project(path, raw.decode())
            if (not PROJECT_UUID.fullmatch(project["uuid"]) or not isinstance(project["name"], str)
                    or not isinstance(project["state"], str) or not isinstance(project["repos"], list)
                    or not isinstance(project.get("previous_names", []), list)
                    or not all(isinstance(alias, str) for alias in project.get("previous_names", []))
                    or not Path(project["artifacts_path"]).is_absolute()):
                raise ValueError
            for repo in project["repos"]:
                if (not isinstance(repo["id"], str) or not Path(repo["source"]).is_absolute()
                        or not Path(repo["common_dir"]).is_absolute() or not isinstance(repo["base_ref"], str)
                        or not all(isinstance(entry["branch"], str) and Path(entry["path"]).is_absolute()
                                   and isinstance(member_name(entry), (str, type(None))) for entry in entries(repo))):
                    raise ValueError
            records.append(project)
        except (OSError, ProjectError, KeyError, TypeError, ValueError, AttributeError, RecursionError):
            warnings.append(f"Unavailable project record: {path.name}")
    manager.state["projects"] = manager.assemble_projects(records)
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


def _origin(source: Path, deadline: float) -> str:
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
    try:
        remaining = deadline - time.monotonic()
        if remaining > 0 and prs._run(args, Path.home(), min(remaining, 2.0))[0] == 0:
            return None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return "Desktop notification unavailable."


class Monitor:
    """One polling stream. Only publish comparisons after rechecking active membership."""

    def __init__(self, notify: bool) -> None:
        self.notify = notify
        self.trackers: dict[tuple, Tracker] = {}
        self.rows: dict[tuple, Record] = {}
        self.offset = 0
        self.active: set[str] | None = None
        self.limited_until = 0.0

    def poll(self, projects: list[Record], deadline: float) -> tuple[list[Record], list[str]]:
        targets = _targets(projects)
        keys = sorted(targets, key=str)
        start = self.offset % max(1, len(keys))
        order = (keys[start:] + keys[:start])[:CALL_LIMIT // 2]
        warnings = []
        if time.monotonic() < self.limited_until:
            order = []
            warnings.append("GitHub rate limit reached.")
        # Reserve time for the membership check even if GitHub hangs.
        work_until = deadline - min(1.0, max(0.0, deadline - time.monotonic()) / 5)
        sources: dict[tuple, tuple[str, dict] | str] = {}
        pending = {}
        attempts = {}
        staged = {}
        with ThreadPoolExecutor(max_workers=5) as pool:
            for key in order:
                if time.monotonic() >= work_until:
                    break
                target = targets[key]
                repo = target["manifest"]
                source = Path(repo["source"])
                group = key[:3]
                if group not in sources:
                    try:
                        sources[group] = (_origin(source, work_until), branch_status(repo, work_until))
                    except (OSError, KeyError, TypeError, ValueError, ProjectError, subprocess.TimeoutExpired):
                        sources[group] = "Source checkout or GitHub origin unavailable."
                metadata = sources[group]
                if isinstance(metadata, str):
                    attempts[key] = {"warning": metadata, "usable": False, "changes": {}}
                    continue
                repository, branches = metadata
                base, tip = branches.get(target["branch"], (None, None))
                tracker_key = (*key, repository)
                tracker = copy.deepcopy(self.trackers.get(tracker_key)) or Tracker()
                staged[tracker_key] = tracker
                pending[key] = pool.submit(tracker.sample, dict(target, source=source, repository=repository,
                                                                base=base, tip=tip), work_until)
            for key, future in pending.items():
                attempts[key] = future.result()
        self.offset = start + (min(len(attempts), 5) if time.monotonic() >= work_until else len(attempts))
        current = Manager()
        registry_warnings = load_projects(current, deadline)
        warnings.extend(registry_warnings)
        self.active = None if registry_warnings else {p["uuid"] for p in current.state["projects"].values()
                                                       if p["state"] == "active"}
        live = _targets(list(current.state["projects"].values()))
        live = {k: v for k, v in live.items() if k in targets}
        valid = {}
        for group, metadata in sources.items():
            if isinstance(metadata, str):
                continue
            try:
                valid[group] = _origin(Path(group[2]), deadline)
            except ProjectError:
                valid[group] = None
        now = timestamp()
        rows = {}
        changed = []
        for key, target in live.items():
            previous = self.rows.get(key, {})
            metadata = sources.get(key[:3])
            sample = attempts.get(key)
            if sample is not None and isinstance(metadata, tuple):
                if valid.get(key[:3]) != metadata[0] or targets[key]["manifest"] != target["manifest"]:
                    self.trackers.pop((*key, metadata[0]), None)
                    previous = {}
                    sample = None
                else:
                    self.trackers[(*key, metadata[0])] = staged[(*key, metadata[0])]
                if sample and sample.get("rate_limited"):
                    self.limited_until = time.monotonic() + 300
            if sample is None:
                sample = dict(warning="Lookup deferred", changes={}, usable=False)
            info = {k: v for k, v in target.items() if k != "manifest"}
            if isinstance(metadata, tuple) and previous.get("repository") != metadata[0]:
                previous = {}
            info["repository"] = metadata[0] if isinstance(metadata, tuple) else previous.get("repository")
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
                         and (k[:3] not in valid or valid[k[:3]] == k[-1])}
        if changed and self.notify:
            warning = _notify(changed, deadline)
            if warning:
                warnings.append(warning)
                self.notify = False
        return list(rows.values()), warnings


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
            _, warnings = self.monitor.poll(projects, deadline)
            rows = self.monitor.rows
        except (OSError, ProjectError, ValueError):
            rows, warnings = {}, ["PR refresh unavailable."]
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
        message = payload["message"]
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
    seen: set[tuple] = set()
    rounds = 0

    def finish(code: int, message: str) -> int:
        _print("summary", {"message": message, "exit_code": code, "rounds": rounds,
                           "partial": bool(old_warnings or any(r.get("warning") for r in monitor.rows.values()))},
               args.json)
        return code

    while not stopped.is_set() and time.monotonic() < deadline:
        started = time.monotonic()
        until = min(started + prs.TOTAL_BUDGET, deadline)
        rounds += 1
        try:
            manager = Manager()
            warnings = load_projects(manager, until)
            projects = list(manager.state["projects"].values())
            if args.selector:
                if selected is None and warnings:
                    raise ProjectError("Cannot resolve selector with an incomplete registry.")
                if selected is None:
                    try:
                        selected = manager.project(args.selector)["uuid"]
                    except ProjectError as error:
                        return finish(1, str(error))
                projects = [p for p in projects if p["uuid"] == selected and p["state"] == "active"]
                if not projects and not warnings:
                    return finish(1, "Selected project is no longer active.")
                if not projects:
                    raise ProjectError("Selected project unavailable.")
            rows, problems = monitor.poll(projects, until)
            warnings.extend(problems)
            if selected and monitor.active is not None and selected not in monitor.active:
                return finish(1, "Selected project is no longer active.")
        except (ProjectError, OSError, ValueError) as error:
            rows, warnings = [], [str(error)]
        for warning in warnings:
            if warning not in old_warnings:
                _print("warning", {"message": warning}, args.json)
        old_warnings = warnings
        changed = False
        seen.intersection_update(monitor.rows)
        for key, row in zip(monitor.rows, rows):
            if row["changes"]:
                kind = "change"
                changed = True
            elif key not in seen:
                kind = "baseline"
            elif row["degraded"] or row["recovered"]:
                kind = "degraded" if row["degraded"] else "recovered"
            else:
                continue
            _print(kind, row, args.json)
            seen.add(key)
        usable |= any(row["usable"] for row in rows)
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
