"""Lifecycle operations on coordinators that can move between display slots."""

import json
from pathlib import Path
import unittest

import test_force_cleanup
import test_project_manager as fixtures


class StableCoordinatorLifecycleTest(unittest.TestCase):
    setUp = fixtures.ProjectManagerTest.setUp
    run_command = fixtures.ProjectManagerTest.run_command
    git = fixtures.ProjectManagerTest.git
    cli = fixtures.ProjectManagerTest.cli
    make_repo = fixtures.ProjectManagerTest.make_repo
    checkout = fixtures.ProjectManagerTest.checkout
    create = fixtures.ProjectManagerTest.create
    ensure_slot = fixtures.ProjectManagerTest.ensure_slot
    force = test_force_cleanup.ForceCleanupTest.force

    def start_project(self) -> tuple[Path, Path, dict]:
        self.make_repo("alpha")
        self.create("alpha")
        status = json.loads(self.cli("status", "p3", "--json").stdout)
        coordinator = Path(status["coordinator"])
        anchor = self.slots / "p3"
        self.assertEqual((anchor / "project").readlink(), coordinator)
        return anchor, coordinator, status

    def test_rename_changes_the_display_branch_and_keeps_the_stable_coordinator(self) -> None:
        anchor, coordinator, before = self.start_project()
        display_tip = self.git(anchor, "rev-parse", "HEAD")
        self.cli("rename", "renamed", cwd=anchor)
        after = json.loads(self.cli("status", "example", "--json").stdout)

        self.assertEqual(after["name"], "renamed")
        for field in ("uuid", "coordinator", "branch", "master_path"):
            self.assertEqual(after[field], before[field])
        self.assertEqual(self.git(coordinator, "branch", "--show-current"), before["branch"])
        self.assertEqual(self.git(anchor, "branch", "--show-current"), "renamed")
        self.assertEqual(self.git(anchor, "rev-parse", "HEAD"), display_tip)
        self.assertEqual((anchor / "project").readlink(), coordinator)
        self.assertEqual((coordinator / "repos" / "alpha").resolve(), self.checkout("alpha", "renamed"))

    def test_force_cleanup_recovers_stable_coordinator_contents_and_releases_the_display_slot(self) -> None:
        anchor, coordinator, before = self.start_project()
        coordinator_tip = self.git(coordinator, "rev-parse", "HEAD")
        (coordinator / "private-note.txt").write_text("Recover this note.\n")
        self.force()

        self.assertFalse(coordinator.exists())
        self.assertTrue(anchor.is_dir())
        self.assertFalse((anchor / "project").is_symlink())
        self.assertEqual(self.git(anchor, "branch", "--show-current"), "p3")
        self.assertNotIn("example", self.git(self.projects, "branch", "--list"))
        state = fixtures.read_state(self.projects)
        self.assertEqual(state["projects"], {})
        archive = state["archive"][-1]
        self.assertEqual(archive["uuid"], before["uuid"])
        self.assertEqual(self.git(self.projects, "rev-parse", archive["archive_ref"]), coordinator_tip)
        recovery = Path(archive["force_coordinator_recovery"])
        self.assertEqual((recovery / "private-note.txt").read_text(), "Recover this note.\n")

    def test_force_cleanup_releases_a_display_branch_from_interrupted_creation(self) -> None:
        anchor, coordinator, status = self.start_project()
        registry = fixtures.state_file(self.projects)
        project = json.loads(registry.read_text())
        project["state"] = "creating"
        registry.write_text(json.dumps(project))
        (anchor / "project").unlink()

        self.force()
        self.assertEqual(self.git(anchor, "branch", "--show-current"), "p3")
        self.assertEqual(self.git(anchor, "status", "--porcelain"), "")
        self.assertFalse((anchor / "project").is_symlink())
        self.assertFalse(coordinator.exists())
        self.assertEqual(fixtures.read_state(self.projects)["archive"][-1]["uuid"], status["uuid"])

    def test_display_branch_uses_idle_tip_and_ignores_project_link(self) -> None:
        anchor, coordinator, status = self.start_project()
        self.assertEqual(self.git(anchor, "rev-parse", "HEAD"), self.git(anchor, "rev-parse", "p3"))
        self.assertEqual(self.git(anchor, "ls-files", "--", "project"), "")
        self.assertEqual(self.git(anchor, "check-ignore", "project"), "project")

        self.cli("pause", "--selector", "p3", "--confirm-stopped")
        self.assertNotIn("example", self.git(self.projects, "branch", "--list"))
        self.ensure_slot("p4")
        other = self.slots / "p4"
        self.git(other, "commit", "--allow-empty", "-m", "Different idle tip")
        self.cli("resume", "--selector", status["uuid"], "--slot", "p4")
        self.assertEqual(self.git(other, "rev-parse", "HEAD"), self.git(other, "rev-parse", "p4"))
        self.assertEqual((other / "project").readlink(), coordinator)

    def test_create_reserves_internal_coordinator_branch_namespace(self) -> None:
        self.make_repo("alpha")
        self.ensure_slot("p3")
        result = self.cli("create", "baton-coordinator", "--repos", "alpha", "--selector", "p3", ok=False)
        self.assertIn("Coordinator branch name is reserved: baton-coordinator", result.stderr)
        self.assertEqual(fixtures.read_state(self.projects)["projects"], {})
        self.assertEqual(self.git(self.slots / "p3", "branch", "--show-current"), "p3")
        self.assertFalse((self.slots / "coordinators").exists())
