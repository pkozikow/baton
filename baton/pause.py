"""Resume-safe slot assignment for projects with independent coordinators."""

import contextlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .core import ManagerCore
from .errors import ProjectError
from .gitutil import branch, common_dir, file_lock, git, worktree_on_branch, write_json


class PauseMixin(ManagerCore):
    @staticmethod
    def require_unpaused(project: dict[str, Any]) -> None:
        if project.get("state") in ("pausing", "paused", "resuming"):
            raise ProjectError(f"Project {project['name']} is {project['state']}; finish slot assignment before working.")
        if project.get("stable_coordinator") and project["slot"] is None and not project.get("_archived"):
            raise ProjectError(f"Project {project['name']} has no slot; complete its pending operation.")

    @contextlib.contextmanager
    def owner_run_lock(self, project: dict[str, Any]) -> Iterator[None]:
        with file_lock(self.lock_path("owner-" + project["uuid"]), "project owner session", blocking=False) as acquired:
            if not acquired:
                raise ProjectError(f"An owner session is running for {project['name']}; exit it before retrying.")
            yield

    def owner_exit_record(self, project: dict[str, Any]) -> Path:
        return self.lock_path("owner-" + project["uuid"]).with_suffix(".exit.json")

    def pause_needs_confirmation(self, project: dict[str, Any]) -> bool:
        owner = project.get("owner")
        if owner is None:
            return False
        try:
            return json.loads(self.owner_exit_record(project).read_text()) != owner
        except (OSError, ValueError):
            return True

    def pause_project(self, selector: str | None, confirm_stopped: bool) -> None:
        project = self.project(selector)
        if project["state"] not in ("active", "pausing") or project.get("pending_abandon"):
            raise ProjectError("Only an active project can be paused; finish any pending operation first.")
        with self.owner_run_lock(project):
            if not confirm_stopped and self.pause_needs_confirmation(project):
                raise ProjectError(
                    "Baton has no verified exit for the owner session. "
                    "Once the owner and its workers have exited, retry with --confirm-stopped."
                )
            slot = project["slot"]
            stable = project.get("stable_coordinator")
            if stable:
                self.check_coordinator(project)
                self.validate_display_slot(project)
            else:
                legacy, tip, migrated = self.check_legacy_migration(project)
            if project["state"] == "active":
                project["state"] = "pausing"
                if not stable:
                    project["pending_pause"] = {"tip": tip}
                self.save()
            if stable:
                self.release_display_slot(project)
                self.remove_display_ref(project)
                project.pop("display_base", None)
                paused = project
            else:
                paused = self.migrate_coordinator(project, legacy, tip, migrated)
            paused.update(slot=None, state="paused", last_slot=slot, paused_at=datetime.now(timezone.utc).isoformat())
            paused.pop("pending_pause", None)
            with self.global_lock():
                write_json(self.project_record_path(paused), paused)
                if paused is not project:
                    self.project_record_path(project).unlink()
                del self.state["projects"][slot]
                self.state["projects"][paused["uuid"]] = paused
            print(f"Paused {paused['name']}. Slot {slot} is ready for another project.")

    def check_legacy_migration(self, project: dict[str, Any]) -> tuple[Path, str, dict[str, Any]]:
        slot, old_branch = project["slot"], project["branch"]
        legacy = self.slots / slot
        current = branch(legacy)
        pending = project.get("pending_pause")
        if (current != old_branch and not (pending and current == slot)
                or not worktree_on_branch(legacy, common_dir(self.repo), current)):
            raise ProjectError(f"Unexpected worktree or branch in slot {slot}; restore it before retrying pause.")
        self.check_coordinator(project, idle=current == slot)
        self.check_idle_display_branch(slot)
        tip = pending["tip"] if pending else git(legacy, "rev-parse", "HEAD")
        old_ref = f"refs/heads/{old_branch}"
        recorded = git(self.repo, "rev-parse", "--verify", old_ref, check=False)
        if recorded != tip and (recorded or current == old_branch):
            raise ProjectError("Legacy coordinator tip changed; restore the recorded tip before retrying pause.")
        if current == slot and f"branch {old_ref}" in git(self.repo, "worktree", "list", "--porcelain").splitlines():
            raise ProjectError(f"Legacy coordinator branch {old_branch} is checked out elsewhere.")

        links = legacy / "repos"
        self.owned_coordinator_links(project, links)
        if git(legacy, "ls-files", "--", "repos"):
            raise ProjectError(f"Tracked files in {links}; preserve them before migrating.")
        ignored = git(legacy, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--",
                      ".", ":(exclude)repos")
        if ignored:
            raise ProjectError(f"Preserve ignored files in {legacy} before migrating: "
                               + ", ".join(repr(path) for path in ignored.rstrip("\0").split("\0")))

        migrated = dict(project, stable_coordinator=True, branch="baton-coordinator/" + project["uuid"])
        coordinator = self.coordinator_path(migrated)
        self.check_stable_destination(coordinator)
        internal = migrated["branch"]
        if any(ref.casefold() == "baton-coordinator"
               for ref in git(self.repo, "for-each-ref", "--format=%(refname:strip=2)", "refs/heads").splitlines()):
            raise ProjectError("A local branch named baton-coordinator blocks migration; rename it before pausing.")
        prepared_tip = git(self.repo, "rev-parse", "--verify", f"refs/heads/{internal}", check=False)
        if prepared_tip and (not pending or prepared_tip != tip):
            raise ProjectError(f"Unexpected stable coordinator branch {internal}.")
        if coordinator.exists():
            if not pending or not prepared_tip:
                raise ProjectError(f"Stable coordinator destination already exists: {coordinator}")
            self.check_coordinator(migrated)
        return legacy, tip, migrated

    def migrate_coordinator(self, project: dict[str, Any], legacy: Path, tip: str,
                            migrated: dict[str, Any]) -> dict[str, Any]:
        coordinator = self.coordinator_path(migrated)
        self.ensure_stable_coordinator(migrated, tip)
        self.check_coordinator(migrated)
        if git(coordinator, "rev-parse", "HEAD") != tip:
            raise ProjectError("Prepared coordinator tip changed before migration.")
        self.reconcile_coordinator_links(migrated, coordinator)

        # Leave the code worktrees in place, removing only the old coordinator's links.
        links = legacy / "repos"
        for link in self.owned_coordinator_links(project, links):
            link.unlink()
        if links.is_dir():
            links.rmdir()
        if branch(legacy) != project["slot"]:
            git(legacy, "switch", "--no-overwrite-ignore", project["slot"])
        old_ref = f"refs/heads/{project['branch']}"
        if git(self.repo, "rev-parse", "--verify", old_ref, check=False):
            git(self.repo, "update-ref", "-d", old_ref, tip)
        if project.get("owner"):
            migrated["previous_owner_coordinator"] = str(legacy)
        print(f"Migrated {project['name']} to stable coordinator {coordinator}.")
        return migrated

    @staticmethod
    def check_stable_destination(coordinator: Path) -> None:
        if (coordinator.is_symlink() or coordinator.parent.is_symlink()
                or (coordinator.parent.exists() and not coordinator.parent.is_dir())):
            raise ProjectError(f"Unsafe stable coordinator destination: {coordinator}")

    def ensure_stable_coordinator(self, project: dict[str, Any], tip: str) -> None:
        coordinator = self.coordinator_path(project)
        self.check_stable_destination(coordinator)
        if not coordinator.exists():
            coordinator.parent.mkdir(exist_ok=True)
            internal = project["branch"]
            current = git(self.repo, "rev-parse", "--verify", f"refs/heads/{internal}", check=False)
            if current and current != tip:
                raise ProjectError("Stable coordinator branch has an unexpected tip.")
            args = [] if current else ["-b", internal]
            git(self.repo, "worktree", "add", *args, str(coordinator), internal if current else tip)
        self.check_coordinator(project, allow_dirty=True)

    def resume_project(self, selector: str, slot: str) -> None:
        candidate = self.project(selector)
        identifier = candidate["uuid"]
        with self.slot_lock(slot), file_lock(self.lock_path(identifier), f"project {identifier}"):
            self.load()
            project = self.project(identifier)
            assigned = self.state["projects"].get(slot)
            retry = project["state"] == "resuming" and project["slot"] == slot
            if project["state"] != "paused" and not retry:
                raise ProjectError(f"{project['name']} is not paused or resuming into {slot}.")
            if assigned is not None and not retry:
                raise ProjectError(f"Slot {slot} is occupied by {assigned['name']}; choose a free slot.")
            if not retry:
                self.check_idle_display_slot(slot)
                del self.state["projects"][identifier]
                project.update(slot=slot, state="resuming", display_base=git(self.slots / slot, "rev-parse", "HEAD"))
                self.state["projects"][slot] = project
                self.save()
            self.attach_display_slot(project)
            self.reconcile_coordinator(project)

    def check_idle_display_branch(self, slot: str) -> None:
        ref = f"refs/heads/{slot}"
        if git(self.repo, "ls-tree", "--name-only", ref, "--", "project", "project.json", "repos"):
            raise ProjectError(f"Idle branch for {slot} contains project files; refusing to reuse it.")

    def check_idle_display_slot(self, slot: str) -> None:
        self.validate_display_slot({"slot": slot, "name": slot})

    def attach_display_slot(self, project: dict[str, Any]) -> None:
        slot, display = project["slot"], project["name"]
        target = self.check_coordinator(project, allow_dirty=True)
        with self.global_lock():
            self.ensure_coordinator_excludes()
        anchor = self.validate_display_slot(project)
        assert anchor is not None
        if branch(anchor) == slot:
            if git(anchor, "rev-parse", "HEAD") != project["display_base"]:
                raise ProjectError(f"Idle branch for {slot} moved during assignment.")
            exists = git(self.repo, "rev-parse", "--verify", f"refs/heads/{display}", check=False)
            args = [] if exists else ["-c"]
            git(anchor, "switch", "--no-overwrite-ignore", *args, display)
        alias = anchor / "project"
        if not alias.is_symlink():
            alias.symlink_to(target, target_is_directory=True)

    def verify_display_ref(self, project: dict[str, Any], tip: str) -> None:
        if not project.get("display_base") or tip != project["display_base"]:
            raise ProjectError(f"Display branch for {project['name']} moved; restore its recorded tip.")

    def validate_display_slot(self, project: dict[str, Any]) -> Path | None:
        slot, display = project["slot"], project["name"]
        if slot is None:
            return None
        anchor = self.slots / slot
        current = branch(anchor)
        if current not in (slot, display) or not worktree_on_branch(anchor, common_dir(self.repo), current):
            raise ProjectError(f"Slot {slot} is not on its registered display or idle branch.")
        self.check_idle_display_branch(slot)
        if display != slot:
            tip = git(self.repo, "rev-parse", "--verify", f"refs/heads/{display}", check=False)
            if tip:
                self.verify_display_ref(project, tip)
                if current == slot and f"branch refs/heads/{display}" in git(
                        self.repo, "worktree", "list", "--porcelain").splitlines():
                    raise ProjectError(f"Display branch {display} is checked out elsewhere.")
        status = git(anchor, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all", "--ignored", "-z")
        records = list(filter(None, status.split("\0")))
        if any(not record.startswith("!! ") for record in records):
            raise ProjectError(f"Slot {slot} has uncommitted changes; preserve them before retrying.")
        alias = anchor / "project"
        if alias.exists() or alias.is_symlink():
            if current == slot or not alias.is_symlink() or alias.readlink() != self.coordinator_path(project):
                raise ProjectError(f"Unmanaged slot entry: {alias}")
        ignored = [record[3:].rstrip("/") for record in records if record != "!! project"]
        if current != slot and ignored:
            incoming = self.changed_paths(anchor, "HEAD", f"refs/heads/{slot}")
            for local in ignored:
                if any(local == name or local.startswith(name + "/") or name.startswith(local + "/") for name in incoming):
                    raise ProjectError(f"Preserve {anchor / local}; it conflicts with files on idle branch {slot}.")
        return anchor

    def release_display_slot(self, project: dict[str, Any]) -> None:
        anchor = self.validate_display_slot(project)
        if anchor is None or branch(anchor) == project["slot"]:
            return
        (anchor / "project").unlink(missing_ok=True)
        git(anchor, "switch", "--no-overwrite-ignore", project["slot"])

    def remove_display_ref(self, project: dict[str, Any]) -> None:
        if not project.get("display_base"):
            return
        ref = f"refs/heads/{project['name']}"
        tip = git(self.repo, "rev-parse", "--verify", ref, check=False)
        if tip:
            self.verify_display_ref(project, tip)
            if f"branch {ref}" in git(self.repo, "worktree", "list", "--porcelain").splitlines():
                raise ProjectError(f"Display branch {project['name']} is checked out elsewhere.")
            git(self.repo, "update-ref", "-d", ref, tip)
