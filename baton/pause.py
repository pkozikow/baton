"""Resume-safe slot assignment for projects with independent coordinators."""

import contextlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .core import ManagerCore
from .errors import ProjectError
from .gitutil import branch, common_dir, file_lock, git, worktree_on_branch, write_json
from .manifest import managed_links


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

    def pause_project(self, selector: str | None, migrate: bool, confirm_stopped: bool) -> None:
        project = self.project(selector)
        if project["state"] not in ("active", "pausing") or project.get("pending_abandon"):
            raise ProjectError("Only an active project can be paused; finish any pending operation first.")
        if not confirm_stopped:
            raise ProjectError("Exit the owner session and stop its workers, then retry with --confirm-stopped.")
        if not project.get("stable_coordinator"):
            if project["state"] != "pausing" and not migrate:
                raise ProjectError("Use --migrate to opt in to the stable coordinator before pausing this project.")
            if (project.get("owner") or {}).get("provider") != "claude":
                raise ProjectError("The coordinator migration pilot only supports Claude-owned projects.")
        elif migrate:
            raise ProjectError("This project already has a stable coordinator; omit --migrate.")
        with self.owner_run_lock(project):
            slot = project["slot"]
            project["state"] = "pausing"
            if not project.get("stable_coordinator") and "pending_pause" not in project:
                project["pending_pause"] = {"tip": git(self.check_coordinator(project), "rev-parse", "HEAD")}
            self.save()
            if project.get("stable_coordinator"):
                self.check_coordinator(project)
                self.release_display_slot(project)
                paused = project
            else:
                paused = self.migrate_coordinator(project)
            paused.update(slot=None, state="paused", last_slot=slot, paused_at=datetime.now(timezone.utc).isoformat())
            paused.pop("pending_pause", None)
            with self.global_lock():
                write_json(self.project_record_path(paused), paused)
                if paused is not project:
                    self.project_record_path(project).unlink()
                del self.state["projects"][slot]
                self.state["projects"][paused["uuid"]] = paused
            print(f"Paused {paused['name']}. Slot {slot} is ready for another project.")

    def migrate_coordinator(self, project: dict[str, Any]) -> dict[str, Any]:
        slot = project["slot"]
        legacy = self.slots / slot
        tip = project["pending_pause"]["tip"]
        old_branch = project["branch"]
        migrated = dict(project, stable_coordinator=True, branch="baton-coordinator/" + project["uuid"])
        coordinator = self.coordinator_path(migrated)
        internal = migrated["branch"]
        if coordinator.is_symlink() or coordinator.parent.is_symlink():
            raise ProjectError(f"Unsafe stable coordinator destination: {coordinator}")
        if branch(legacy) not in (old_branch, slot):
            raise ProjectError(f"Unexpected branch in slot {slot}; restore it before rerunning pause.")
        if branch(legacy) == old_branch:
            self.check_coordinator(project)
            if git(legacy, "rev-parse", "HEAD") != tip:
                raise ProjectError("Legacy coordinator tip changed; restore the recorded tip before resuming pause.")
        else:
            self.check_coordinator(project, idle=True)

        if not coordinator.exists():
            coordinator.parent.mkdir(exist_ok=True)
            current = git(self.repo, "rev-parse", "--verify", f"refs/heads/{internal}", check=False)
            if current and current != tip:
                raise ProjectError("Stable coordinator branch has an unexpected tip.")
            args = [] if current else ["-b", internal]
            git(self.repo, "worktree", "add", *args, str(coordinator), internal if current else tip)
        self.check_coordinator(migrated)
        if git(coordinator, "rev-parse", "HEAD") != tip:
            raise ProjectError("Prepared coordinator tip changed before migration.")

        self.reconcile_coordinator_links(migrated, coordinator)

        # Only the old slot's known links may be removed. The participating worktrees stay in place.
        links = legacy / "repos"
        expected = managed_links(project)
        if links.is_symlink() or (links.exists() and not links.is_dir()):
            raise ProjectError(f"Unexpected repos directory in {legacy}")
        if links.is_dir():
            actual = list(links.iterdir())
            if any(not link.is_symlink() or expected.get(link.name) != link.readlink() for link in actual):
                raise ProjectError(f"Unexpected managed link in {links}")
            for link in actual:
                link.unlink()
            links.rmdir()
        if branch(legacy) != slot:
            git(legacy, "switch", slot)
        if git(self.repo, "rev-parse", "--verify", f"refs/heads/{old_branch}", check=False):
            git(self.repo, "update-ref", "-d", f"refs/heads/{old_branch}", tip)
        return migrated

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
                idle = {"slot": slot, "branch": slot}
                self.check_coordinator(idle, idle=True)
                del self.state["projects"][identifier]
                project.update(slot=slot, state="resuming", display_base=git(self.slots / slot, "rev-parse", "HEAD"))
                self.state["projects"][slot] = project
                self.save()
            self.attach_display_slot(project)
            self.reconcile_coordinator(project)

    def attach_display_slot(self, project: dict[str, Any]) -> None:
        slot, display = project["slot"], project["name"]
        anchor = self.slots / slot
        target = self.check_coordinator(project, allow_dirty=True)
        checked_out = branch(anchor)
        if checked_out not in (slot, display):
            raise ProjectError(f"Slot {slot} changed during reassignment.")
        if not worktree_on_branch(anchor, common_dir(self.repo), checked_out):
            raise ProjectError(f"Slot {slot} is not its registered worktree.")
        display_ref = f"refs/heads/{display}"
        existing = git(anchor, "rev-parse", "--verify", display_ref, check=False)
        alias = anchor / "project"
        if checked_out == slot:
            self.check_coordinator({"slot": slot, "branch": slot}, idle=True)
            if alias.exists() or alias.is_symlink():
                raise ProjectError(f"Unmanaged slot entry: {alias}")
            if existing:
                self.verify_display_ref(project, existing)
                git(anchor, "switch", display)
            else:
                git(anchor, "switch", "-c", display)
        elif existing != project.get("display_base"):
            self.verify_display_ref(project, existing)

        status = git(anchor, "status", "--porcelain", "--untracked-files=all")
        if status not in ("", "?? project", "A  project"):
            raise ProjectError(f"Unexpected local changes in slot {slot}.")
        if alias.is_symlink():
            if alias.readlink() != target:
                raise ProjectError(f"Unmanaged slot alias: {alias}")
        elif alias.exists():
            raise ProjectError(f"Unmanaged slot entry: {alias}")
        else:
            alias.symlink_to(target, target_is_directory=True)
        if git(anchor, "status", "--porcelain", "--untracked-files=all"):
            git(anchor, "add", "--", "project")
            git(anchor, "commit", "--only", "-m", f"Display project {display}", "--", "project")
        tip = git(anchor, "rev-parse", "HEAD")
        self.verify_display_ref(project, tip)
        project["display_commit"] = tip
        self.save()

    def verify_display_ref(self, project: dict[str, Any], tip: str) -> None:
        expected = project.get("display_commit")
        if expected is not None:
            if tip != expected:
                raise ProjectError(f"Display branch for {project['name']} moved; restore its recorded tip.")
        elif not project.get("display_base") or git(self.repo, "rev-parse", f"{tip}^", check=False) != project["display_base"]:
            raise ProjectError(f"Display branch for {project['name']} has an unexpected base.")
        target = str(self.coordinator_path(project))
        tree = git(self.repo, "ls-tree", tip, "--", "project")
        if not tree.startswith("120000 blob ") or git(self.repo, "show", f"{tip}:project") != target:
            raise ProjectError(f"Unexpected display branch for {project['name']}; refusing to change it.")
        if git(self.repo, "diff-tree", "--no-commit-id", "--name-only", "-r", tip) != "project":
            raise ProjectError(f"Display branch for {project['name']} contains unexpected changes.")

    def release_display_slot(self, project: dict[str, Any]) -> None:
        slot = project["slot"]
        if slot is None:
            return
        anchor = self.slots / slot
        checked_out = branch(anchor)
        if checked_out == slot:
            self.check_coordinator({"slot": slot, "branch": slot}, idle=True)
            return
        if checked_out != project["name"] or not worktree_on_branch(anchor, common_dir(self.repo), checked_out):
            raise ProjectError(f"Slot {slot} changed while releasing {project['name']}.")
        self.verify_display_ref(project, git(anchor, "rev-parse", "HEAD"))
        if git(anchor, "status", "--porcelain", "--untracked-files=all"):
            raise ProjectError(f"Slot {slot} has uncommitted changes; preserve them before retrying.")
        git(anchor, "switch", slot)

    def remove_display_ref(self, project: dict[str, Any]) -> None:
        ref = f"refs/heads/{project['name']}"
        tip = git(self.repo, "rev-parse", "--verify", ref, check=False)
        if tip:
            self.verify_display_ref(project, tip)
            if any(line == f"branch {ref}" for line in git(self.repo, "worktree", "list", "--porcelain").splitlines()):
                raise ProjectError(f"Display branch {project['name']} is checked out elsewhere.")
            git(self.repo, "update-ref", "-d", ref, tip)
