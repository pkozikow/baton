"""One bounded detailed PR status or wait for a registered Baton project."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass
import json
import math
from pathlib import Path
import signal
import sys
import threading
import time
from typing import Any

from .artifacts import unsafe_artifact_path
from .doctor_freshness import require_trusted_runtime
from .errors import ProjectError
from .gitutil import file_lock, inside
from .manifest import entries, entry_stack_root, project_entries
from .pr_cursor import (COOLDOWN, MAX_TARGETS, InvalidCursor, decode_cursor, encode_cursor)
from .pr_monitor import Unavailable, fingerprint
from .pr_observation import DetailedTracker, empty_evidence, recheck_dependencies
from .watch import (CALL_LIMIT, INTERVAL, Monitor, ObservationManager, _interrupt,
                    _targets, load_projects)
from .web import prs
from .web.attention import _head

TARGETS_PER_ROUND = CALL_LIMIT // 10
Record = dict[str, Any]


class InvalidInput(ValueError):
    pass


class SelectionChanged(ProjectError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise InvalidInput(message)


def _label(key: tuple) -> Record:
    uuid, repo, _source, member, branch = key
    return dict(uuid=uuid, repo=repo, member=member, branch=branch)


def _keys(project: Record, repo: str | None, member: str | None) -> dict[tuple, Record]:
    return {key: target for key, target in _targets([project]).items()
            if (repo is None or key[1] == repo) and (member is None or key[3] == member)}


def _selection_id(targets: dict[tuple, Record]) -> str:
    result = []
    for key, target in sorted(targets.items(), key=lambda item: str(item[0])):
        repo = target["manifest"]
        members = entries(repo, include_retired=True)
        entry = next(e for e in members if e["branch"] == key[4])
        stack_root = entry_stack_root(repo, entry)
        stack_members = sorted((e["branch"], e["path"], e.get("retirement_state") or "", e.get("cleanup_sha") or "")
                               for e in members if stack_root and entry_stack_root(repo, e) == stack_root)
        result.append((key, entry["path"], repo["common_dir"], repo["base_ref"], stack_root, stack_members))
    return fingerprint(result)


@dataclass
class Selection:
    uuid: str
    repo: str | None
    member: str | None
    manager: ObservationManager
    project: Record
    targets: dict[tuple, Record]
    identity: str
    warnings: list[str]

    def current(self, projects: list[Record]) -> Record | None:
        return next((project for project in projects
                     if project["uuid"] == self.uuid and project["state"] == "active" and project.get("slot")), None)

    def unchanged(self, project: Record | None) -> bool:
        return project is not None and _selection_id(_keys(project, self.repo, self.member)) == self.identity


def _select(args: argparse.Namespace, deadline: float, retained: Record | None) -> Selection:
    manager = ObservationManager(deadline)
    warnings = load_projects(manager)
    if args.selector:
        if args.selector in manager.unavailable_selectors:
            raise ProjectError("Selected project record is unavailable")
        try:
            chosen = manager.project(args.selector)
        except ProjectError:
            if not warnings and retained and args.selector == retained["uuid"]:
                raise SelectionChanged("PR selection changed. Establish a new baseline.") from None
            raise
    else:
        cwd = Path.cwd().resolve()
        matches = [project for project in manager.state["projects"].values()
                   if project["state"] == "active" and project.get("slot")
                   and (inside(cwd, manager.coordinator_path(project)) or any(
                       inside(cwd, Path(entry["path"]).resolve()) for entry in project_entries(project)))]
        if len(matches) != 1:
            raise ProjectError("Use --selector to identify exactly one active project")
        chosen = matches[0]
    repo = manager.resolve_repo(args.repo) if args.repo is not None else None
    targets = _keys(chosen, repo, args.member)
    if not targets:
        if not warnings and retained and retained["uuid"] == chosen["uuid"] and retained["filters"] == [repo, args.member]:
            raise SelectionChanged("PR selection changed. Establish a new baseline.")
        raise ProjectError("No active code branches match the selection")
    return Selection(chosen["uuid"], repo, args.member, manager, chosen, targets, _selection_id(targets), warnings)


def _envelope(reason: str, warnings: list[str] | None = None, *, partial: bool = False,
              cursor: str | None = None, changes: list[Record] | None = None,
              rows: list[Record] | None = None) -> Record:
    return dict(version=1, reason=reason, partial=partial, warnings=warnings or [], cursor=cursor,
                changes=changes or [], rows=rows or [])


def _public_row(key: tuple, detail: Record, age: float | None) -> Record:
    evidence = empty_evidence()
    evidence.update({name: detail[name] for name in evidence if name in detail})
    evidence["dependencies"] = [
        {name: item.get(name) for name in ("branch", "url", "state", "head", "stale")}
        for item in evidence["dependencies"]
    ]
    return dict(**_label(key), **evidence, expected_base=detail.get("expected_base"), local_tip=detail.get("local_tip"),
                coverage=detail.get("coverage", "deferred"), observed_at=detail.get("observed_at"),
                age_seconds=age, blockers=detail.get("blockers", ["stale_observation"]),
                warnings=[detail["warning"]] if detail.get("warning") else [])


def _observation_values(row: Record) -> Record:
    result = {name: row[name] for name in ("state", "head", "base_sha", "number", "draft") if row.get(name) is not None}
    result.setdefault("state", None)
    if row["checks"]["state"] != "unknown":
        result["checks"] = row["checks"]["state"]
        result["required_checks"] = fingerprint([row["checks"]["required"], row.get("check_revision")])
        result["optional_failures"] = fingerprint(sorted(
            fingerprint(check) for check in row["checks"]["optional_failures"]))
    if "review" in row["activity"]:
        result["review_decision"] = row["reviews"]["decision"]
    if row["bot"]["satisfied"] is not None:
        result["bot"] = fingerprint(row["bot"]["complete"])
    if row["conflicts"] is not None:
        result["conflict"] = row["conflicts"]
    if row["overlap"]["state"] != "unknown":
        result["overlap"] = row["overlap"]["state"]
    if row["dependencies"] and all(dep["stale"] is not None for dep in row["dependencies"]):
        result["dependencies"] = fingerprint(row["dependencies"])
    return result


@dataclass
class PassingSample:
    time: float
    revision: str


class Observation:
    def __init__(self, scope: Selection, retained: Record | None, args: argparse.Namespace) -> None:
        self.scope = scope
        self.args = args
        self.history: dict[str, Record] = retained["rows"] if retained else {}
        self.keys = sorted(scope.targets, key=str)
        self.offset = (retained["offset"] if retained else 0) % len(self.keys)
        self.visited = 0
        self.monitor = Monitor(False, self._tracker)
        self.rows: dict[tuple, Record] = {}
        self.events: list[Record] = []
        self.warn = list(scope.warnings)
        self.observed = False
        self.passing: dict[tuple, PassingSample] = {}
        self.previous: dict[tuple, PassingSample] = {}
        self.needs_recheck = False
        self.stale_dependencies: set[tuple] = set()
        if retained:
            self.monitor.limited_until = time.monotonic() + max(0.0, retained["cooldown"] - time.time())
            if any(time.time() - row["observed"] > INTERVAL for row in self.history.values()):
                self.warn.append("PR activity may have been missed since the cursor")

    def _tracker(self, identity: tuple) -> DetailedTracker:
        bots = self.scope.manager.review_bots.get(identity[-1].removeprefix("github.com/").casefold(), [])
        return DetailedTracker(self.history.get(fingerprint(identity[:-1]), {}), bots)

    def _event(self, key: tuple, kind: str, before: Any, after: Any) -> None:
        self.events.append(dict(**_label(key), kind=kind, before=before, after=after))

    def _remember(self, key: tuple, row: Record) -> None:
        if not row.get("identity_verified", True):
            return
        tag = fingerprint(key)
        prior = self.history.get(tag)
        same_pr = prior is not None and prior["identity"] == row["identity"]
        values = _observation_values(row)
        old_values = prior["values"] if same_pr else {}
        if prior is not None and not same_pr:
            self._event(key, "state", prior["values"].get("state"), values.get("state"))
        for name, value in values.items():
            if name == "required_checks" and old_values.get("checks") != values.get("checks"):
                continue
            if name in old_values and old_values[name] != value:
                self._event(key, name, old_values[name], value)
        activity = dict(prior["activity"]) if same_pr else {}
        for kind, records in row["activity"].items():
            previous = activity.get(kind)
            if previous is not None:
                newest = max(previous.values(), default="") if kind != "thread_resolution" else None
                for identifier, value in records.items():
                    old = previous.get(fingerprint(identifier))
                    if kind == "thread_resolution":
                        if old is not None and old != value:
                            self._event(key, kind, old, value)
                    elif old is None and value >= newest:
                        self._event(key, kind, None, identifier)
            combined = (previous or {}) | {fingerprint(identifier): value for identifier, value in records.items()}
            kept = (list(combined.items())[-100:] if kind == "thread_resolution"
                    else sorted(combined.items(), key=lambda item: item[1], reverse=True)[:100])
            activity[kind] = dict(kept)
        self.history[tag] = dict(identity=row["identity"], values=old_values | values, activity=activity,
                                 overlap_base=row.get("overlap_base"),
                                 overlap_observed_base=row.get("overlap_observed_base"),
                                 overlap_history_uncertain=row.get("overlap_history_uncertain", False),
                                 observed=time.time(),
                                 stable_event=prior.get("stable_event") if same_pr else None)

    def finish(self, reason: str, *, resume: bool = True) -> Record:
        cooldown = max(0.0, self.monitor.limited_until - time.monotonic())
        cursor = (encode_cursor(dict(version=1, uuid=self.scope.uuid, filters=[self.scope.repo, self.scope.member],
                                    selection=self.scope.identity, time=time.time(), offset=self.offset,
                                    cooldown=time.time() + cooldown if cooldown else 0, rows=self.history),
                                len(self.keys)) if resume else None)
        warnings = list(dict.fromkeys(self.warn))
        if resume and cursor is None:
            warnings.append("PR cursor cannot be retained within its limits. Use narrower filters to resume.")
        now = time.monotonic()
        rows = [_public_row(key, self.rows.get(key, {}), max(0.0, now - self.rows[key]["sample_time"])
                            if key in self.rows and "sample_time" in self.rows[key] else None) for key in self.keys]
        for key, row in zip(self.keys, rows, strict=True):
            if key in self.stale_dependencies and "dependency_stale" not in row["blockers"]:
                row["blockers"] = [*row["blockers"], "dependency_stale"]
        if self.args.until in ("green", "ready"):
            for row in rows:
                if (row["state"] == "OPEN" and row["checks"]["state"] in ("passed", "not_required")
                        and not row["checks"]["stable"]):
                    row["blockers"] = [*row["blockers"], "stability_pending"]
        return _envelope(reason, warnings, cursor=cursor, changes=self.events, rows=rows,
                         partial=bool(warnings or any(row["coverage"] != "complete" for row in rows)))

    def batch(self) -> list[tuple]:
        if self.needs_recheck:
            return []
        length = min(TARGETS_PER_ROUND, len(self.keys) - self.visited)
        order = self.keys[self.offset:] + self.keys[:self.offset]
        return order[:length]

    def poll(self, project: Record, batch: list[tuple], deadline: float) -> bool:
        observations, warnings = self.monitor.poll([project], deadline, batch=batch, selected=set(self.keys))
        self.warn.extend(warnings)
        current = self.scope.current(self.monitor.projects)
        if not self.scope.unchanged(current):
            if current is None and self.monitor.registry_warnings:
                raise ProjectError("Selected project could not be rechecked in the incomplete registry")
            return False
        if self.monitor.limited_until > time.monotonic():
            self.passing.clear()
            self.previous.clear()
        for key in batch:
            row = observations[key]
            if not row.get("usable"):
                existing = self.rows.get(key, {})
                blockers = list(dict.fromkeys([*existing.get("blockers", []), "stale_observation"]))
                old = dict(existing, coverage="partial" if existing else "unavailable", blockers=blockers,
                           warning=row.get("warning") or "PR observation deferred by the round budget")
                if "checks" in old:
                    old["checks"] = dict(old["checks"], stable=False)
                self.rows[key] = old
                continue
            self.observed = True
            self.rows[key] = dict(row, coverage="partial" if row.get("warning") else "complete")
            self._remember(key, row)
            if (row.get("check_revision") and row.get("identity_verified")
                    and row.get("state") == "OPEN" and not row.get("deferred")):
                revision = fingerprint([row["identity"], row["head"], row["base_sha"], row["check_revision"]])
                self.passing[key] = PassingSample(row["sample_time"], revision)
        self.visited += len(batch)
        self.offset = (self.offset + len(batch)) % len(self.keys)
        return True

    def terminal_reason(self, batch: list[tuple]) -> str | None:
        if self.args.until not in ("green", "ready"):
            return None
        states = {self.rows.get(key, {}).get("state") for key in batch
                  if self.rows.get(key, {}).get("identity_verified")
                  and "stale_observation" not in self.rows[key]["blockers"]}
        if "CLOSED" in states:
            return "closed"
        return "merged" if "MERGED" in states else None

    def close_sweep(self, deadline: float) -> bool | None:
        predecessors = [dep for key in self.passing for dep in self.rows[key]["dependencies"]]
        if predecessors:
            remaining = deadline - time.monotonic()
            if remaining < 0.25 and not self.needs_recheck:
                self.needs_recheck = True
                return None
            checked = next(key for key in self.passing if self.rows[key]["dependencies"])
            source = Path(checked[2])
            try:
                work_until = deadline - min(2.0, max(0.0, remaining) / 4)
                matched = recheck_dependencies(dict(source=source), predecessors, work_until)
            except Unavailable as error:
                self.warn.append(str(error))
                if error.rate_limited:
                    self.monitor.limited_until = time.monotonic() + COOLDOWN
                matched = set()
            registry = ObservationManager(deadline)
            warnings = load_projects(registry)
            current = self.scope.current(list(registry.state["projects"].values()))
            if not self.scope.unchanged(current):
                if current is None and warnings:
                    raise ProjectError("Selected project could not be rechecked in the incomplete registry")
                raise SelectionChanged("PR selection changed. Establish a new baseline.")
            invalid = set()
            for key in self.passing:
                for dep in self.rows[key]["dependencies"]:
                    repo = self.scope.targets[key]["manifest"]
                    predecessor = next(entry for entry in entries(repo, include_retired=True)
                                       if entry["branch"] == dep["branch"])
                    tip = (predecessor.get("cleanup_sha") if predecessor.get("retirement_state") == "retired"
                           else _head(repo, predecessor, deadline))
                    if fingerprint(dep) not in matched or tip != dep["local_tip"]:
                        invalid.add(key)
            # A child of a stale child cannot certify a fresh stack.
            for _ in range(len(predecessors)):
                invalid_members = {(key[1], key[4]) for key in invalid}
                wider = invalid | {key for key in self.passing if any(
                    (key[1], dep["branch"]) in invalid_members for dep in self.rows[key]["dependencies"])}
                if wider == invalid:
                    break
                invalid = wider
            self.stale_dependencies.difference_update(set(self.passing) - invalid)
            self.stale_dependencies.update(invalid)
            for key in invalid:
                self.passing.pop(key)
                self.rows[key]["coverage"] = "partial"
                for dependency in self.rows[key]["dependencies"]:
                    dependency["stale"] = None
                self.rows[key]["blockers"] = list(dict.fromkeys([*self.rows[key]["blockers"], "dependency_stale"]))
                self.rows[key]["warning"] = "Predecessor changed or could not be rechecked at sweep end"

        stable = set()
        if len(self.passing) == len(self.keys) == len(self.previous):
            for key, current in self.passing.items():
                previous = self.previous[key]
                if current.revision == previous.revision and current.time - previous.time >= INTERVAL:
                    stable.add(key)
                    remembered = self.history[fingerprint(key)]
                    if remembered["stable_event"] != current.revision:
                        remembered["stable_event"] = current.revision
                        self._event(key, "stable_completion", False, True)
        for key, row in self.rows.items():
            if "checks" in row:
                row["checks"] = dict(row["checks"], stable=key in stable)
        self.previous, self.passing = self.passing, {}
        self.visited = 0
        self.needs_recheck = False
        return len(stable) == len(self.keys)

    def next_start(self, round_start: float) -> float:
        sample_times = [self.previous[key].time + INTERVAL for key in self.batch() if key in self.previous]
        return max([round_start + INTERVAL, *sample_times])


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = Parser(prog="baton pr", description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("status", "wait"):
        command = commands.add_parser(action)
        command.add_argument("--selector", metavar="PROJECT")
        command.add_argument("--repo")
        command.add_argument("--member")
        command.add_argument("--json", action="store_true")
        if action == "wait":
            command.add_argument("--until", choices=("any-change", "green", "ready"), default="any-change")
            command.add_argument("--timeout", type=float, default=600, metavar="SECONDS")
            command.add_argument("--since", metavar="CURSOR")
    args = parser.parse_args(argv)
    if any(field is not None and (not field.strip() or not field.isprintable() or len(field) > 255)
           for field in (args.selector, args.repo, args.member)):
        raise InvalidInput("Project selector, repo and member must be nonempty")
    if args.member is not None and args.repo is None:
        raise InvalidInput("--member requires --repo")
    if args.action == "status":
        args.timeout, args.since, args.until = prs.TOTAL_BUDGET, None, None
    if not math.isfinite(args.timeout) or not 0 < args.timeout <= 3600:
        raise InvalidInput("--timeout must be positive and at most 3600 seconds")
    return args


def _run(args: argparse.Namespace, stopped: threading.Event, latest: list[Record]) -> tuple[int, Record]:
    start = time.monotonic()
    deadline = start + args.timeout
    try:
        retained = decode_cursor(args.since) if args.since is not None else None
    except InvalidCursor as error:
        return 2, _envelope("invalid_cursor", [str(error)])
    try:
        scope = _select(args, min(deadline, start + prs.TOTAL_BUDGET), retained)
    except SelectionChanged as error:
        return 1, _envelope("selection_changed", [str(error)], partial=True)
    except (ProjectError, OSError, ValueError) as error:
        return 1, _envelope("unavailable", [str(error)], partial=True)

    if retained:
        if retained["uuid"] != scope.uuid or retained["filters"] != [scope.repo, scope.member]:
            return 2, _envelope("invalid_cursor", ["PR cursor belongs to a different selection"])
        if retained["selection"] != scope.identity:
            return 1, _envelope("selection_changed", ["PR selection changed. Establish a new baseline."], partial=True)

        if not retained["rows"].keys() <= {fingerprint(key) for key in scope.targets}:
            return 2, _envelope("invalid_cursor", ["PR cursor contains rows outside the selection"])

    observation = Observation(scope, retained, args)
    waiting = args.action == "wait"
    try:
        path = scope.manager.lock_path(f"pr-wait-{scope.uuid}")
        if waiting:
            require_trusted_runtime()
            if unsafe_artifact_path(path.parent):
                raise ProjectError("PR wait lock directory is not a verified local directory")
        lock = (file_lock(path, "baton pr wait",
                          blocking=False, private=True) if waiting else contextlib.nullcontext(True))
        with lock as acquired:
            if not acquired:
                return 1, observation.finish("duplicate_waiter", resume=False)
            return _observe(args, stopped, latest, deadline, observation)
    except (OSError, ProjectError, ValueError) as error:
        observation.warn.append(str(error))
        return 1, observation.finish("unavailable")


def _observe(args: argparse.Namespace, stopped: threading.Event, latest: list[Record], deadline: float,
             observation: Observation) -> tuple[int, Record]:
    expected_start = time.monotonic()
    while not stopped.is_set() and time.monotonic() < deadline:
        start = time.monotonic()
        until = min(start + prs.TOTAL_BUDGET, deadline)
        if start - expected_start > prs.TOTAL_BUDGET:
            observation.previous.clear()
            observation.passing.clear()
            observation.warn.append("Scheduled PR observations were missed")
        try:
            manager = ObservationManager(until)
            warnings = load_projects(manager)
            observation.warn.extend(warnings)
            current = observation.scope.current(list(manager.state["projects"].values()))
            if not observation.scope.unchanged(current):
                if current is None and warnings:
                    raise ProjectError("Selected project cannot be verified in the incomplete registry")
                return 1, observation.finish("selection_changed", resume=False)
            assert current is not None
            if manager.review_bots != observation.scope.manager.review_bots:
                observation.previous.clear()
                observation.passing.clear()
                observation.monitor.trackers.clear()
                observation.scope.manager.review_bots = manager.review_bots

            batch = observation.batch()
            if not observation.poll(current, batch, until):
                return 1, observation.finish("selection_changed", resume=False)
            if stopped.is_set():
                break
            if args.action == "status":
                reason = "status" if observation.observed else "unavailable"
                return (0 if observation.observed else 1), observation.finish(reason)
            if terminal := observation.terminal_reason(batch):
                return 1, observation.finish(terminal)
            if args.until == "any-change" and observation.events:
                return 0, observation.finish("matched")
            if observation.visited == len(observation.keys):
                stable = observation.close_sweep(until)
                if stable and args.until == "green":
                    return 0, observation.finish("matched")
                if stable and args.until == "ready" and all(
                        not observation.rows[key]["blockers"] for key in observation.keys):
                    return 0, observation.finish("matched")
                if args.until == "any-change" and observation.events:
                    return 0, observation.finish("matched")
        except SelectionChanged as error:
            observation.warn.append(str(error))
            return 1, observation.finish("selection_changed", resume=False)
        except (OSError, ProjectError, ValueError, KeyError, RecursionError) as error:
            observation.warn.append(str(error))
            observation.passing.clear()
            observation.previous.clear()
            if args.action == "status":
                return 1, observation.finish("unavailable")
        latest[:] = [observation.finish("interrupted")]
        expected_start = observation.next_start(start)
        delay = max(0.0, min(deadline, expected_start) - time.monotonic())
        stopped.wait(delay)
    if stopped.is_set():
        return 130, observation.finish("interrupted")
    if not observation.observed:
        return 1, observation.finish("unavailable")
    return 3, observation.finish("timeout")


def _print(output: Record, as_json: bool) -> None:
    if as_json:
        print(json.dumps(output, ensure_ascii=True))
        return
    print(f"PR {output['reason'].replace('_', ' ')}" + (" · partial coverage" if output["partial"] else ""))
    for row in output["rows"]:
        label = " · ".join(filter(None, (row["repo"], row["member"], row["branch"])))
        flags = ", ".join(reason.replace("_", " ") for reason in row["blockers"])
        detail = " · ".join(filter(None, (label, row["url"], row["state"], row["checks"]["state"], flags)))
        print("".join(c for c in detail if c.isprintable()))
    for warning in output["warnings"]:
        print("".join(c for c in warning if c.isprintable()))
    if output["cursor"]:
        print(f"Cursor {output['cursor']}")


def main(argv: list[str]) -> int:
    try:
        args = _parse(argv)
    except InvalidInput as error:
        _print(_envelope("invalid_input", [str(error)]), "--json" in argv)
        return 2
    stopped = threading.Event()
    latest: list[Record] = []
    interrupt = signal.signal(signal.SIGINT, _interrupt)
    previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(_run, args, stopped, latest)
            try:
                code, output = result.result()
            except KeyboardInterrupt:
                stopped.set()
                prs.terminate_all()
                try:
                    _, output = result.result()
                except (OSError, ProjectError, ValueError):
                    output = latest[0] if latest else _envelope("interrupted")
                code = 130
                output["reason"] = "interrupted"
        _print(output, args.json)
        return code
    finally:
        signal.signal(signal.SIGTERM, previous)
        signal.signal(signal.SIGINT, interrupt)
