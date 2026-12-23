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

from .doctor_freshness import require_trusted_runtime
from .errors import ProjectError
from .gitutil import file_lock, inside
from .manifest import entries, entry_stack_root, project_entries
from .pr_cursor import COOLDOWN, MAX_TARGETS, CursorBusy, CursorFile, InvalidCursor, decode_cursor, encode_cursor
from .pr_monitor import Unavailable, fingerprint
from .pr_observation import DetailedTracker, empty_evidence, recheck_dependencies, registered_predecessors, registered_tip
from .watch import (CALL_LIMIT, INTERVAL, Monitor, ObservationManager, _interrupt,
                    _origin, _targets, load_projects)
from .web import prs
from .web.attention import _base_status

WAIT_TARGETS_PER_ROUND = CALL_LIMIT // 10
LOCAL_WORKERS = 8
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

    def verify(self, projects: list[Record], warnings: list[str]) -> Record:
        project = self.current(projects)
        if project is not None and _selection_id(_keys(project, self.repo, self.member)) == self.identity:
            return project
        if project is None and warnings:
            raise ProjectError("Selected project could not be rechecked in the incomplete registry")
        raise SelectionChanged("PR selection changed. Establish a new baseline.")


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


def _blockers(detail: Record) -> list[str]:
    blockers = detail.get("blockers", ["stale_observation"])
    if detail.get("dependency_recheck_stale") and "dependency_stale" not in blockers:
        blockers = [*blockers, "dependency_stale"]
    if detail.get("coverage") == "partial":
        blockers = [*blockers, "coverage_incomplete"]
    return blockers


def _public_row(key: tuple, detail: Record, age: float | None) -> Record:
    evidence = empty_evidence()
    evidence.update({name: detail[name] for name in evidence if name in detail})
    evidence["dependencies"] = [
        dict({name: item.get(name) for name in ("branch", "url", "state", "head")},
             stale=None if detail.get("dependency_recheck_stale") else item.get("stale"))
        for item in evidence["dependencies"]
    ]
    return dict(**_label(key), **evidence, expected_base=detail.get("expected_base"), local_tip=detail.get("local_tip"),
                coverage=detail.get("coverage", "deferred"), observed_at=detail.get("observed_at"),
                age_seconds=age, blockers=_blockers(detail),
                warnings=[detail["warning"]] if detail.get("warning") else [])


def _observation_values(row: Record) -> Record:
    result = {name: row[name] for name in ("state", "head", "base", "base_sha", "number", "draft") if row.get(name) is not None}
    result.setdefault("state", None)
    if row["checks"]["state"] != "unknown":
        result["checks"] = row["checks"]["state"]
        result["required_checks"] = fingerprint([row["checks"]["required"], row["checks"]["revision"]])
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


def _bot_logins(config: dict[str, list[str]], repository: str) -> list[str]:
    return config.get(repository.removeprefix("github.com/").casefold(), [])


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
        if retained:
            self.monitor.limited_until = time.monotonic() + max(0.0, retained["cooldown"] - time.time())
            if any(time.time() - row["observed"] > INTERVAL for row in self.history.values()):
                self.warn.append("PR activity may have been missed since the cursor")

    def _tracker(self, identity: tuple) -> DetailedTracker:
        bots = _bot_logins(self.scope.manager.review_bots, identity[-1])
        return DetailedTracker(self.history.get(fingerprint(identity[:-1]), {}), bots, self.args.advisory_check)

    def _event(self, key: tuple, kind: str, before: Any, after: Any) -> None:
        self.events.append(dict(**_label(key), kind=kind, before=before, after=after))

    def _remember(self, key: tuple, row: Record) -> None:
        if not row.get("identity_verified", True):
            return
        tag = fingerprint(key)
        prior = self.history.get(tag)
        # A refreshed status can extend the baseline without consuming a transition before wait.
        if prior is not None and self.args.action == "status":
            return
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

    def cursor_state(self) -> Record:
        cooldown = max(0.0, self.monitor.limited_until - time.monotonic())
        return dict(version=1, uuid=self.scope.uuid, filters=[self.scope.repo, self.scope.member],
                    selection=self.scope.identity, time=time.time(), offset=self.offset,
                    cooldown=time.time() + cooldown if cooldown else 0, rows=self.history)

    def finish(self, reason: str, *, resume: bool = True) -> Record:
        warnings = list(dict.fromkeys(self.warn))
        cursor = None
        if resume and self.args.cursor_file is None:
            cursor = encode_cursor(self.cursor_state(), len(self.keys))
            if cursor is None:
                warnings.append("PR cursor cannot be retained inline. Use --cursor-file or narrower filters to resume.")
        now = time.monotonic()
        rows = [_public_row(key, self.rows.get(key, {}), max(0.0, now - self.rows[key]["sample_time"])
                            if key in self.rows and "sample_time" in self.rows[key] else None) for key in self.keys]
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
        order = self.keys[self.offset:] + self.keys[:self.offset]
        if self.args.action == "wait":
            return order[:min(WAIT_TARGETS_PER_ROUND, len(self.keys) - self.visited)]
        batch = []
        budget = CALL_LIMIT
        for key in order:
            repo = self.scope.targets[key]["manifest"]
            entry = next(entry for entry in entries(repo) if entry["branch"] == key[4])
            # Status starts cold, so it needs no follow-up base compare or late recheck.
            # A stack target can also make one batched predecessor lookup.
            cost = 7 + bool(entry_stack_root(repo, entry))
            if cost > budget:
                break
            budget -= cost
            batch.append(key)
        return batch

    def poll(self, project: Record, batch: list[tuple], deadline: float) -> None:
        observations, warnings = self.monitor.poll([project], deadline, batch=batch, selected=set(self.keys))
        self.warn.extend(warnings)
        self.scope.verify(self.monitor.projects, self.monitor.registry_warnings)
        cooling_down = self.monitor.limited_until > time.monotonic()
        if cooling_down:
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
            last_dependency_state = self.rows.get(key, {}).get("dependency_recheck_stale", False)
            self.rows[key] = dict(row, coverage="partial" if row.get("warning") else "complete",
                                  dependency_recheck_stale=last_dependency_state)
            self._remember(key, row)
            checks = row["checks"]
            ready_coverage = not row.get("warning") and not self.monitor.registry_warnings
            if (not cooling_down and checks["revision"] and checks["state"] in ("passed", "not_required")
                    and row.get("identity_verified") and row.get("state") == "OPEN" and not row.get("deferred")
                    and (self.args.until != "ready" or ready_coverage)):
                revision = fingerprint([row["identity"], row["head"], row["base"], row["base_sha"], checks["revision"]])
                self.passing[key] = PassingSample(row["sample_time"], revision)
        self.visited += len(batch)
        advance = len(batch)
        if self.args.action == "status" and advance == len(self.keys):
            advance = 1
        self.offset = (self.offset + advance) % len(self.keys)

    def terminal_reason(self, batch: list[tuple]) -> str | None:
        if self.args.until not in ("green", "ready"):
            return None
        states = {self.rows.get(key, {}).get("state") for key in batch
                  if self.rows.get(key, {}).get("identity_verified")
                  and "stale_observation" not in self.rows[key]["blockers"]}
        if "CLOSED" in states:
            return "closed"
        return "merged" if "MERGED" in states else None

    def _local_branches(self, branches: dict[tuple[str, str], Record], origins: dict[str, str],
                        deadline: float, *, check_bases: bool
                        ) -> tuple[dict[tuple[str, str], str | None], dict[tuple[str, str], str | None],
                                   dict[tuple[str, str], tuple[str, ...]]]:
        tips = {}
        bases = {}
        order = {}
        with ThreadPoolExecutor(max_workers=LOCAL_WORKERS) as pool:
            repositories = {repo["id"]: repo for repo in branches.values()}
            origin_checks = {identifier: pool.submit(_origin, repo, min(deadline, time.monotonic() + 0.5))
                             for identifier, repo in repositories.items()}
            base_checks = {identifier: pool.submit(_base_status, repo, deadline, check_ancestry=False)
                           for identifier, repo in repositories.items()} if check_bases else {}
            stack_checks = {identifier: pool.submit(registered_predecessors, repo,
                                                    {key[4] for key in self.keys if key[1] == identifier},
                                                    deadline)
                            for identifier, repo in repositories.items()} if check_bases else {}
            pending = {}
            for key, repo in branches.items():
                branch = key[1]
                entry = next(item for item in entries(repo, include_retired=True) if item["branch"] == branch)
                pending[key] = pool.submit(registered_tip, repo, entry, deadline)
            verified = set()
            for identifier, read in origin_checks.items():
                try:
                    if read.result() == origins.get(identifier):
                        verified.add(identifier)
                except ProjectError:
                    pass
            tips.update({key: future.result() if key[0] in verified else None for key, future in pending.items()})
            for identifier, read in base_checks.items():
                for branch, metadata in read.result().items():
                    if metadata["base_reliable"]:
                        bases[identifier, branch] = metadata["pr_base"]
            for identifier, read in stack_checks.items():
                order.update({(identifier, branch): names for branch, names in read.result().items()})
        return tips, bases, order

    def _reconcile(self, stable: set[tuple], deadline: float) -> set[tuple] | None:
        if self.args.until != "ready":
            return stable
        predecessors = [(key, dep) for key in self.passing for dep in self.rows[key]["dependencies"]]
        ready = self.args.until == "ready" and len(stable) == len(self.keys) and all(
            not self.rows[key]["blockers"] for key in self.keys
        )
        branches = {(key[1], dep["branch"]): self.scope.targets[key]["manifest"] for key, dep in predecessors}
        origins = {key[1]: dep["repository"] for key, dep in predecessors}
        if ready:
            branches.update({(key[1], key[4]): self.scope.targets[key]["manifest"] for key in self.keys})
            origins.update({key[1]: self.rows[key]["repository"] for key in self.keys})
        if not branches:
            return stable

        remaining = deadline - time.monotonic()
        registry_reserve = min(0.5, max(0.0, remaining) / 4)
        local_reads = len(branches) + len(origins) * (3 if ready else 1)
        local_budget = min(6.0, 0.5 * math.ceil(local_reads / LOCAL_WORKERS))
        if (not self.needs_recheck and remaining <
                (prs.CALL_TIMEOUT if predecessors else 0) + local_budget + registry_reserve):
            self.needs_recheck = True
            return None

        matched = set()
        if predecessors:
            try:
                source = Path(predecessors[0][0][2])
                gh_deadline = deadline - min(local_budget + registry_reserve, max(0.0, remaining) / 2)
                matched = recheck_dependencies(dict(source=source), [dep for _, dep in predecessors], gh_deadline)
            except Unavailable as error:
                self.warn.append(str(error))
                if error.rate_limited:
                    self.monitor.limited_until = time.monotonic() + COOLDOWN
                elif not self.needs_recheck:
                    self.needs_recheck = True
                    return None
        tips, bases, order = self._local_branches(branches, origins, deadline - registry_reserve, check_bases=ready)
        registry = ObservationManager(deadline)
        warnings = load_projects(registry)
        self.scope.verify(list(registry.state["projects"].values()), warnings)
        if ready and any(
            _bot_logins(registry.review_bots, self.rows[key]["repository"]) != self.rows[key]["bot"]["required"]
            for key in self.keys
        ):
            raise ProjectError("Configured review bots changed during the sweep")

        invalid = {key for key, dep in predecessors
                   if fingerprint(dep) not in matched or tips[(key[1], dep["branch"])] != dep["local_tip"]}
        for _ in range(len(predecessors)):
            invalid_members = {(key[1], key[4]) for key in invalid}
            wider = invalid | {key for key, dep in predecessors if (key[1], dep["branch"]) in invalid_members}
            if wider == invalid:
                break
            invalid = wider
        for key in self.passing:
            self.rows[key]["dependency_recheck_stale"] = key in invalid
        for key in invalid:
            self.passing.pop(key)
            self.rows[key]["coverage"] = "partial"
            self.rows[key]["warning"] = "Predecessor changed or could not be rechecked at sweep end"
        if ready:
            for key in self.keys:
                row = self.rows[key]
                tip = tips[(key[1], key[4])]
                row["local_tip"] = tip
                expected = bases.get((key[1], key[4]))
                row["expected_base"] = expected
                if expected != row["base"]:
                    row["blockers"] = [*row["blockers"], "unexpected_base" if expected else "base_unknown"]
                dependencies = tuple(dependency["branch"] for dependency in row["dependencies"])
                if order.get((key[1], key[4])) != dependencies:
                    row["blockers"] = [*row["blockers"], "dependency_order_changed"]
                if tip != row["head"]:
                    row["blockers"] = [*row["blockers"], "local_head_mismatch" if tip else "local_head_unknown"]
        return set() if invalid else stable

    def close_sweep(self, deadline: float) -> bool | None:
        stable: set[tuple] = set()
        if len(self.passing) == len(self.keys) and time.monotonic() >= self.monitor.limited_until:
            if len(self.previous) == len(self.keys):
                stable = {key for key, current in self.passing.items()
                          if current.revision == self.previous[key].revision
                          and current.time - self.previous[key].time >= INTERVAL}
            deferred = self.needs_recheck
            reconciled = self._reconcile(stable, deadline)
            if reconciled is None:
                return None
            # A delayed reconciliation can complete a baseline for the next sweep.
            stable = set() if deferred else reconciled
        for key in stable:
            remembered = self.history[fingerprint(key)]
            revision = self.passing[key].revision
            if remembered["stable_event"] != revision:
                remembered["stable_event"] = revision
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
        command.add_argument("--advisory-check", metavar="NAME", action="append", default=[],
                             help="A check to treat as advisory when the base has no required checks (repeatable)")
        cursor = command.add_mutually_exclusive_group()
        cursor.add_argument("--since", metavar="CURSOR")
        cursor.add_argument("--cursor-file", metavar="PATH")
        if action == "wait":
            command.add_argument("--until", choices=("any-change", "green", "ready"), default="any-change")
            command.add_argument("--timeout", type=float, default=600, metavar="SECONDS")
    args = parser.parse_args(argv)
    if any(field is not None and (not field.strip() or not field.isprintable() or len(field) > 255)
           for field in (args.selector, args.repo, args.member)):
        raise InvalidInput("Project selector, repo and member must be nonempty")
    if args.member is not None and args.repo is None:
        raise InvalidInput("--member requires --repo")
    if args.cursor_file == "":
        raise InvalidInput("--cursor-file requires a nonempty path")
    if any(not name.strip() or not name.isprintable() for name in args.advisory_check):
        raise InvalidInput("--advisory-check requires a nonempty check name")
    args.advisory_check = frozenset(args.advisory_check)
    if args.action == "status":
        args.timeout, args.until = prs.TOTAL_BUDGET, None
    if not math.isfinite(args.timeout) or not 0 < args.timeout <= 3600:
        raise InvalidInput("--timeout must be positive and at most 3600 seconds")
    return args


def _run(args: argparse.Namespace, stopped: threading.Event, latest: list[Observation]) -> tuple[int, Record]:
    start = time.monotonic()
    deadline = start + args.timeout
    try:
        cursor = CursorFile(args.cursor_file).locked() if args.cursor_file is not None else contextlib.nullcontext()
        with cursor as cursor_file:
            retained = cursor_file.retained if cursor_file else None
            if args.since is not None:
                retained = decode_cursor(args.since)
            return _run_observation(args, stopped, latest, start, deadline, cursor_file, retained)
    except CursorBusy as error:
        return 1, _envelope("cursor_busy", [str(error)], partial=True)
    except InvalidCursor as error:
        return 2, _envelope("invalid_cursor", [str(error)])
    except OSError:
        return 2, _envelope("invalid_cursor", ["Cannot open the PR cursor file safely"])


def _run_observation(args: argparse.Namespace, stopped: threading.Event, latest: list[Observation],
                     start: float, deadline: float, cursor_file: CursorFile | None, retained: Record | None
                     ) -> tuple[int, Record]:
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

    if cursor_file and len(scope.targets) > MAX_TARGETS:
        return 1, _envelope("unavailable", ["PR cursor has too many targets. Use narrower filters to resume."],
                            partial=True)

    observation = Observation(scope, retained, args)
    latest.append(observation)
    waiting = args.action == "wait"
    try:
        path = scope.manager.state_dir / "pr-wait-locks" / f"pr-wait-{scope.uuid}.lock"
        if waiting:
            require_trusted_runtime()
        lock = (file_lock(path, "baton pr wait",
                          blocking=False, private=True) if waiting else contextlib.nullcontext(True))
        with lock as acquired:
            if not acquired:
                return 1, observation.finish("duplicate_waiter", resume=False)
            code, output = _observe(args, stopped, deadline, observation)
            if cursor_file and output["reason"] != "selection_changed":
                try:
                    cursor_file.save(observation.cursor_state())
                except (OSError, InvalidCursor) as error:
                    warning = str(error) if isinstance(error, InvalidCursor) else "Cannot save the PR cursor file safely"
                    output["warnings"].append(warning)
                    output["partial"] = True
                    if code in (0, 3):
                        output["reason"] = "unavailable"
                        code = 1
            return code, output
    except (OSError, ProjectError, ValueError) as error:
        observation.warn.append(str(error))
        return 1, observation.finish("unavailable")


def _observe(args: argparse.Namespace, stopped: threading.Event, deadline: float,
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
            current = observation.scope.verify(list(manager.state["projects"].values()), warnings)
            if manager.review_bots != observation.scope.manager.review_bots:
                observation.scope.manager.review_bots = manager.review_bots
                for identity, tracker in observation.monitor.trackers.items():
                    if isinstance(tracker, DetailedTracker):
                        tracker.bots = _bot_logins(manager.review_bots, identity[-1])

            batch = observation.batch()
            observation.poll(current, batch, until)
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
                        not _blockers(observation.rows[key]) for key in observation.keys):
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


def main(argv: list[str]) -> int:
    try:
        args = _parse(argv)
    except InvalidInput as error:
        _print(_envelope("invalid_input", [str(error)]), "--json" in argv)
        return 2
    stopped = threading.Event()
    latest: list[Observation] = []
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
                    output = latest[0].finish("interrupted") if latest else _envelope("interrupted")
                code = 130
                output["reason"] = "interrupted"
        _print(output, args.json)
        return code
    finally:
        signal.signal(signal.SIGTERM, previous)
        signal.signal(signal.SIGINT, interrupt)
