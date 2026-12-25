"""Project creation, repository addition and coordinator materialization."""

import json
import os
from pathlib import Path
import re
import sys
import uuid
from typing import Any

from .errors import ProjectError
from .gitutil import git, common_dir, branch, write_json, inside, worktree_on_branch
from .manifest import project_entries, entry_claims, managed_links, artifacts_final_path, artifacts_repository
from .native import github_repository
from .core import ManagerCore
from .slots import SLOT_NAMES
from .worktree_setup import after_creation


def manifest_message(name: str, previous: str, manifest: dict[str, Any]) -> str:
    """Name the branches a manifest commit adds or removes, so the coordinator history says what changed."""
    try:
        before = {entry["branch"] for entry in project_entries(json.loads(previous))} if previous else None
    except (ValueError, KeyError, TypeError):
        before = None
    if before is None:
        return f"Record project {name}"
    after = {entry["branch"] for entry in project_entries(manifest)}
    changes = [f"add {b}" for b in sorted(after - before)] + [f"remove {b}" for b in sorted(before - after)]
    return f"Record project {name}: {', '.join(changes) or 'update metadata'}"


class LifecycleMixin(ManagerCore):
    def create(self, name: str, repos: list[str] | None, *, from_uuid: str | None = None,
               selector: str | None = None) -> None:
        follow_up = None
        if from_uuid is not None:
            if name != "follow-up" or repos is not None:
                raise ProjectError("Use baton create follow-up --from FULL_UUID, or baton create NAME --repos REPOS.")
            # Matching interrupted creation must precede fresh artifact/coordinator checks.
            existing = self.state["projects"].get(self.current_slot(selector))
            if existing and existing["state"] == "creating" and existing.get("follow_up_from") == from_uuid:
                self.finish_create(existing)
                return
            follow_up = self.follow_up_source(from_uuid)
            name, repos = follow_up["name"], follow_up["sources"]
            print(f"Follow-up project: {name}")
        assert repos is not None
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name):
            raise ProjectError("Project name must be a simple letters/digits/dashes/underscores slug.")
        slot = self.current_slot(selector)
        existing = self.state["projects"].get(slot)
        if existing:
            if existing["state"] == "creating" and existing["name"] == name and existing["requested"] == repos and existing.get("follow_up_from") == from_uuid:
                self.finish_create(existing)
                return
            if existing["state"] != "active":
                raise ProjectError(f"Slot {slot} has an unfinished {existing['state']} operation; finish it before replacing the project.")
        if name in SLOT_NAMES:
            raise ProjectError("Project names p1 through p10 are reserved for coordinator slots.")
        if any(name in (p["name"], p.get("pending_rename", {}).get("name"), *p.get("previous_names", []))
               and p["slot"] != slot for p in self.state["projects"].values()):
            raise ProjectError(f"Project already active or a former name of one: {name}")
        if not existing or existing["name"] != name:
            self.check_coordinator_branch_available(name)
        identifier = uuid.uuid4().hex
        project = {"name": name, "slot": slot, "branch": "baton-coordinator/" + identifier,
                   "branch_prefix": self.branch_prefix, "state": "creating", "repos": [],
                   "requested": repos, "uuid": identifier, "owner": None, "stable_coordinator": True}
        project["artifacts_path"] = str(self.artifacts / f"{name}-{project['uuid'][:8]}")
        if self.dedicated_artifacts_branch:
            self.plan_artifacts_branch(project)
        # A dedicated project's directory appears only with its worktree, so the shared checkout is checked instead.
        final = artifacts_final_path(project)
        if follow_up is not None:
            project.update(follow_up_from=from_uuid, follow_up_root_name=follow_up["root"],
                           follow_up_number=follow_up["number"],
                           follow_up_path=str(self.artifact_directory(project) / "follow-up.md"),
                           pending_follow_up_context=follow_up["context"])
            self.preflight_follow_up(project, final)
        self.check_fresh_artifacts(final)
        record = project.get("artifacts_branch")
        claims = {("name", name), ("coordinator", name.casefold()), ("coordinator", project["branch"]),
                  ("artifacts", project["artifacts_path"]), ("artifacts", str(final))}
        if record:
            claims |= entry_claims(record["common_dir"], record["branch"], record["path"])
        self.reserve(claims | set().union(*(entry_claims(r["common_dir"], r["branch"], r["path"])
                                          for r in self.resolve_repos(repos, project, existing))))
        if existing:
            if not sys.stdin.isatty():
                raise ProjectError(f"Slot {slot} is occupied by {existing['name']}; interactive confirmation is required, or run cleanup explicitly.")
            print(f"Slot {slot} contains project {existing['name']}. Cleanup will remove its registered worktrees and local branches:", file=sys.stderr)
            for repo in project_entries(existing):
                print(f"  {repo['path']} ({repo['branch']})", file=sys.stderr)
            if existing.get("artifacts_branch"):
                previous = existing["artifacts_branch"]
                print(f"It will also publish artifacts branch {previous['branch']} through a pull request, merge that "
                      f"pull request, and remove {previous['path']}.", file=sys.stderr)
            print(f"Clean up {existing['name']} and create {name} instead? [y/N] ", end="", file=sys.stderr, flush=True)
            if sys.stdin.readline().strip().lower() not in ("y", "yes"):
                raise ProjectError("Replacement cancelled; existing project unchanged.")
        if existing is None:
            self.check_idle_display_slot(slot)
        else:
            self.check_coordinator(existing, allow_dirty=True)
        project["repos"] = self.prepare(repos, project, replacing=existing)
        if record:
            with self.repo_lock(artifacts_repository(record)):
                record["base_ref"] = self.base(Path(record["source"]), refresh=True)
            record["base_sha"] = git(Path(record["source"]), "rev-parse", record["base_ref"])
        self.check_fresh_artifacts(final)
        self.preflight_blackboard(project, final)
        if follow_up is not None:
            self.preflight_follow_up(project, final)
        if existing:
            os.chdir(self.slots / slot)
            with self.owner_run_lock(existing):
                self.cleanup(slot, dry_run=False, allow_unmerged=[])
            self.check_idle_display_slot(slot)
        project["coordinator_base"] = project["display_base"] = git(self.slots / slot, "rev-parse", "HEAD")
        self.state["projects"][slot] = project
        self.save()
        self.finish_create(project)

    def plan_artifacts_branch(self, project: dict[str, Any]) -> None:
        """Record a new project's artifacts branch and worktree; finish_create creates them."""
        final = Path(project["artifacts_path"])
        source = self.artifacts_git(final)
        if github_repository(source) is None:
            raise ProjectError(f"dedicated_artifacts_branch requires a GitHub origin for the artifacts checkout {source}; "
                               "add one or turn the setting off with baton config set --no-dedicated-artifacts-branch.")
        # The directory name keeps the suffix stable through renames and apart from the project's code branches.
        suffix = final.name
        path = self.worktrees / source.name / suffix
        project["artifacts_branch"] = {"source": str(source), "common_dir": str(common_dir(source)),
                                       "branch": f"{project['branch_prefix']}/{suffix}", "path": str(path),
                                       "final_path": str(final)}
        project["artifacts_path"] = str(path / self.artifacts.relative_to(source) / suffix)
        if path.exists() or path.is_symlink():
            raise ProjectError(f"Artifacts worktree path already exists: {path}; retry creation for a new UUID.")
        if git(source, "rev-parse", "--verify", f"refs/heads/{project['artifacts_branch']['branch']}", check=False):
            raise ProjectError(f"Artifacts branch already exists in {source}: {project['artifacts_branch']['branch']}; "
                               "retry creation for a new UUID.")

    def ensure_artifacts_worktree(self, project: dict[str, Any]) -> None:
        """Create the recorded artifacts worktree, idempotently, from whatever an interrupted creation left."""
        record = project["artifacts_branch"]
        source, path, name = Path(record["source"]), Path(record["path"]), record["branch"]
        if common_dir(source) != Path(record["common_dir"]):
            raise ProjectError(f"Artifacts repository identity changed: {source}")
        # Resolved, as for code worktrees: a symlinked parent must not move the worktree out of the managed root.
        if not inside(path.resolve(), self.worktrees):
            raise ProjectError(f"Unsafe artifacts worktree path: {path}")
        with self.repo_lock(artifacts_repository(record)):
            if path.exists() or path.is_symlink():
                if not worktree_on_branch(path, Path(record["common_dir"]), name):
                    raise ProjectError(f"Artifacts worktree path holds something other than branch {name}: {path}")
                return
            existing = git(source, "rev-parse", "--verify", f"refs/heads/{name}", check=False)
            if existing and existing != record["base_sha"]:
                raise ProjectError(f"Interrupted creation artifacts branch {name} has unexpected commits; "
                                   "it has no worktree, so inspect it in the artifacts repository.")
            path.parent.mkdir(parents=True, exist_ok=True)
            if existing:
                git(source, "worktree", "add", str(path), name)
            else:
                git(source, "worktree", "add", "--no-track", "-b", name, str(path), record["base_sha"])

    def check_fresh_artifacts(self, directory: Path) -> None:
        """A new UUID must never adopt another project's directory."""
        if directory.exists() or directory.is_symlink():
            raise ProjectError(f"Artifact destination already exists: {directory}; retry creation for a new UUID.")
        root = self.artifacts_git(directory)
        tracked = git(root, "--literal-pathspecs", "ls-files", "-z", "--", str(directory.relative_to(root)))
        if tracked:
            raise ProjectError(f"Artifact destination still has tracked files: {directory}; retry creation for a new UUID.")

    def finish_create(self, project: dict[str, Any]) -> None:
        coordinator = self.coordinator_path(project)
        if project.get("stable_coordinator"):
            self.ensure_stable_coordinator(project, project["coordinator_base"])
            self.attach_display_slot(project)
        elif branch(coordinator) == project["slot"]:
            self.check_coordinator(project, idle=True)
            git(coordinator, "switch", "-c", project["branch"])
        elif branch(coordinator) != project["branch"]:
            raise ProjectError("Coordinator branch changed during creation.")
        if project.get("artifacts_branch"):
            self.ensure_artifacts_worktree(project)
        self.initialize_blackboard(project)
        if project.get("follow_up_from"):
            self.finish_follow_up_context(project)
        self.materialize(project)
        after_creation(self, project, project["repos"])

    def reconcile_coordinator(self, project: dict[str, Any], previous_links: dict[str, Path] | None = None) -> None:
        self.materialize(project, create_worktrees=False, previous_links=previous_links)

    def materialize(self, project: dict[str, Any], *, create_worktrees: bool = True,
                    previous_links: dict[str, Path] | None = None) -> None:
        coordinator = self.coordinator_path(project)
        if common_dir(coordinator) != common_dir(self.repo) or branch(coordinator) != project["branch"]:
            raise ProjectError("Coordinator identity or branch changed during project operation.")
        links = coordinator / "repos"
        if links.is_symlink() or (links.exists() and not links.is_dir()):
            raise ProjectError("Unexpected coordinator repos directory.")
        manifest_path = coordinator / "project.json"
        if manifest_path.is_symlink():
            raise ProjectError("Unexpected symlink at project manifest.")
        if manifest_path.exists() and not project.get("pending_manifest"):
            if project["state"] == "creating" or not git(coordinator, "ls-files", "--", "project.json"):
                raise ProjectError("Refusing to overwrite an unrelated project manifest.")
        changed = set()
        for args in (("diff", "--name-only", "-z"), ("diff", "--cached", "--name-only", "-z"),
                     ("ls-files", "--others", "--exclude-standard", "-z")):
            changed.update(name for name in git(coordinator, *args).split("\0") if name)
        if changed:
            manifest_path = coordinator / "project.json"
            if changed != {"project.json"} or not project.get("pending_manifest") or not manifest_path.is_file() or manifest_path.read_text() != project["pending_manifest"]:
                raise ProjectError("Coordinator has unrelated or modified files; preserve them before resuming.")
            staged = git(coordinator, "show", ":project.json", check=False)
            staged_names = git(coordinator, "diff", "--cached", "--name-only", "-z").split("\0")
            if "project.json" in staged_names and staged != project["pending_manifest"].strip():
                raise ProjectError("Coordinator has unexpected staged manifest changes.")
        for repo in project_entries(project) if create_worktrees else []:
            if repo.get("retirement_state") == "retiring":
                continue
            path, source = Path(repo["path"]), Path(repo["source"])
            if common_dir(source) != Path(repo["common_dir"]):
                raise ProjectError(f"Source repository identity changed: {source}")
            if repo["step"] == "ready":
                self.validate_repo(repo)
                continue
            if repo["step"] == "pending":
                repo["step"] = "creating"
                self.save()
            if path.exists():
                self.validate_clean_repo(repo)
                if git(path, "rev-parse", "HEAD") != repo["base_sha"]:
                    raise ProjectError("Interrupted creation worktree has unexpected commits.")
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with self.repo_lock(repo):
                    existing = git(source, "rev-parse", "--verify", f"refs/heads/{repo['branch']}", check=False)
                    if existing:
                        if existing != repo["base_sha"]:
                            raise ProjectError("Interrupted creation branch has unexpected commits.")
                        git(source, "worktree", "add", str(path), repo["branch"])
                    else:
                        git(source, "worktree", "add", "--no-track", "-b", repo["branch"], str(path), repo["base_sha"])
            repo["step"] = "ready"
            self.save()
        self.reconcile_coordinator_links(project, coordinator, previous_links)
        manifest = {k: v for k, v in project.items() if k not in ("state", "requested", "pending_add", "pending_manifest", "pending_rename", "pending_member", "pending_retirement", "pending_abandon", "pending_follow_up_context")}
        if project.get("stable_coordinator"):
            for key in ("slot", "last_slot", "paused_at", "display_base", "coordinator_base"):
                manifest.pop(key, None)
        project["pending_manifest"] = json.dumps(manifest, indent=2) + "\n"
        self.save()
        message = manifest_message(project["name"], git(coordinator, "show", "HEAD:project.json", check=False), manifest)
        write_json(coordinator / "project.json", manifest)
        git(coordinator, "add", "project.json")
        if git(coordinator, "diff", "--cached", "--name-only"):
            git(coordinator, "commit", "--only", "project.json", "-m", message)
        project["state"] = ("renaming" if project.get("pending_rename") else "branching" if project.get("pending_member")
                            else "retiring" if project.get("pending_retirement") else "active")
        project.pop("coordinator_base", None)
        project.pop("pending_add", None)
        project.pop("pending_manifest", None)
        project.pop("pending_follow_up_context", None)
        self.save()
        print(f"Project {project['name']} ready in {coordinator}")

    def reconcile_coordinator_links(self, project: dict[str, Any], coordinator: Path,
                                    previous_links: dict[str, Path] | None = None) -> None:
        links = coordinator / "repos"
        if links.is_symlink() or (links.exists() and not links.is_dir()):
            raise ProjectError("Unexpected coordinator repos directory.")
        links.mkdir(exist_ok=True)
        expected_links = managed_links(project)
        previous_mappings = (previous_links or {},)
        for link in links.iterdir():
            targets = [mapping[link.name] for mapping in (expected_links, *previous_mappings) if link.name in mapping]
            if not link.is_symlink() or link.readlink() not in targets:
                raise ProjectError(f"Unexpected file at managed link: {link}")
        for mapping in previous_mappings:
            for name, target in mapping.items():
                link = links / name
                if link.is_symlink() and link.readlink() == target and expected_links.get(name) != target:
                    link.unlink()
        for name, target in expected_links.items():
            link = links / name
            if link.is_symlink() and link.readlink() == target:
                continue
            if link.exists() or link.is_symlink():
                raise ProjectError(f"Unexpected file at managed link: {link}")
            link.symlink_to(target, target_is_directory=True)

    def add(self, names: list[str], selector: str | None = None) -> None:
        project = self.project(selector)
        if project["state"] == "adding" and project.get("pending_add") == names:
            prepared = project["repos"][len(project["repos"]) - len(names):]
        else:
            if project["state"] != "active":
                raise ProjectError("Finish the outstanding project operation first.")
            self.check_coordinator(project)
            prepared = self.prepare(names, project)
            project["repos"].extend(prepared)
            project.update(state="adding", pending_add=names)
            self.save()
        self.materialize(project)
        after_creation(self, project, prepared)
