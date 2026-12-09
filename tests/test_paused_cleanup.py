import json
import os
from pathlib import Path
import unittest
from typing import Any

from baton.slots import SLOT_NAMES

import test_project_manager as fixtures
import test_project_retirement as retirement_fixtures


class PausedCleanupTest(unittest.TestCase):
    setUp = fixtures.ProjectManagerTest.setUp
    run_command = fixtures.ProjectManagerTest.run_command
    git = fixtures.ProjectManagerTest.git
    cli = fixtures.ProjectManagerTest.cli
    make_repo = fixtures.ProjectManagerTest.make_repo
    checkout = fixtures.ProjectManagerTest.checkout
    interactive = retirement_fixtures.ProjectRetirementTest.interactive
    ensure_slot = fixtures.ProjectManagerTest.ensure_slot

    def create_stable(self, name: str, slot: str) -> None:
        self.ensure_slot(slot)
        self.cli("create", name, "--repos", "alpha", "--selector", slot)

    def pause_example(self) -> dict[str, Any]:
        self.make_repo("alpha")
        self.create_stable("example", "p3")
        active = json.loads(self.cli("status", "--selector", "p3", "--json").stdout)
        self.assertEqual(Path(active["coordinator"]), self.slots / "coordinators" / active["uuid"])
        self.cli("pause", "--selector", "p3", "--confirm-stopped")
        return json.loads(self.cli("status", "example", "--json").stdout)

    def test_abandon_paused_project_with_every_slot_occupied(self) -> None:
        paused = self.pause_example()
        source = self.repos / "alpha"
        self.git(self.checkout("alpha"), "commit", "--allow-empty", "-m", "Unmerged project commit")
        tip = self.git(self.checkout("alpha"), "rev-parse", "HEAD")
        for slot in SLOT_NAMES:
            self.create_stable(f"other-{slot}", slot)
        before = fixtures.read_state(self.projects)["projects"]
        occupants = {key: record for key, record in before.items() if record["uuid"] != paused["uuid"]}
        self.assertEqual({record["slot"] for record in occupants.values()}, set(SLOT_NAMES))
        self.interactive("abandon", "--selector", paused["uuid"], reply=b"y\ny\n")
        self.assertEqual(fixtures.read_state(self.projects)["projects"], occupants)
        self.assertFalse(Path(paused["coordinator"]).exists())
        self.assertFalse(self.checkout("alpha").exists())
        archived, = fixtures.read_state(self.projects)["archive"]
        self.assertEqual(archived["uuid"], paused["uuid"])
        self.assertEqual(archived["state"], "archived")
        self.assertIsNone(archived["slot"])
        self.assertEqual(archived["last_slot"], "p3")
        self.assertNotIn("pending_abandon", archived)
        self.assertEqual(self.git(source, "rev-parse", archived["repos"][0]["backup_ref"]), tip)

    def reject_branch_deletion(self, name: str) -> str:
        hooks = self.root / "hooks"
        hooks.mkdir()
        hook = hooks / "reference-transaction"
        ref = f"refs/heads/{name}"
        hook.write_text(
            "#!/bin/sh\n"
            '[ "$1" = prepared ] || exit 0\n'
            "while read -r previous next ref; do\n"
            f'  if [ "$ref" = "{ref}" ] && [ "$next" = "{"0" * 40}" ]; then exit 1; fi\n'
            "done\n"
            "exit 0\n"
        )
        hook.chmod(0o755)
        self.env["GIT_CONFIG_VALUE_3"] = str(hooks)
        return ref

    def test_cleanup_resumes_after_the_stable_coordinator_was_removed(self) -> None:
        paused = self.pause_example()
        self.ensure_slot("p4")
        self.cli("resume", "--selector", paused["uuid"], "--slot", "p4")
        ref = self.reject_branch_deletion(paused["branch"])
        self.cli("cleanup", "--selector", paused["uuid"], ok=False)
        self.assertFalse(Path(paused["coordinator"]).exists())
        self.assertEqual(self.git(self.slots / "p4", "branch", "--show-current"), "p4")
        self.assertFalse((self.slots / "p4" / "project").is_symlink())
        record = json.loads(fixtures.state_file(self.projects, paused["uuid"]).read_text())
        self.assertTrue(record["removing_coordinator"])
        self.assertEqual(self.git(self.projects, "rev-parse", record["archive_ref"]), record["coordinator_sha"])
        self.assertEqual(self.git(self.projects, "rev-parse", ref), record["coordinator_sha"])
        self.env["GIT_CONFIG_VALUE_3"] = "/dev/null"
        self.cli("cleanup", "--selector", paused["uuid"])
        archived, = fixtures.read_state(self.projects)["archive"]
        self.assertEqual(archived["uuid"], paused["uuid"])
        self.assertNotIn("removing_coordinator", archived)
        self.assertEqual(self.git(self.projects, "for-each-ref", "--format=%(refname)", ref, "refs/heads/example"), "")

    def test_force_cleanup_releases_paused_project_after_interrupted_abandonment(self) -> None:
        paused = self.pause_example()
        identifier = paused["uuid"]
        ref = self.reject_branch_deletion(paused["branch"])
        interrupted = self.interactive("abandon", "--selector", identifier, reply=b"y\n", ok=False)
        self.assertIn("Abandonment cleanup paused", interrupted.stderr)
        record = json.loads(fixtures.state_file(self.projects, identifier).read_text())
        self.assertEqual(record["state"], "cleaning")
        self.assertIsNone(record["slot"])
        self.assertTrue(record["pending_abandon"])
        self.assertFalse(Path(paused["coordinator"]).exists())
        self.assertEqual(self.git(self.projects, "rev-parse", ref), record["coordinator_sha"])

        self.env["GIT_CONFIG_VALUE_3"] = "/dev/null"
        self.interactive("cleanup", "--selector", identifier, "--force", reply=b"y\n")
        state = fixtures.read_state(self.projects)
        self.assertEqual(state["projects"], {})
        archived, = state["archive"]
        self.assertEqual(archived["uuid"], identifier)
        self.assertNotIn("pending_abandon", archived)
        self.assertEqual(self.git(self.projects, "rev-parse", archived["archive_ref"]), record["coordinator_sha"])
        self.assertEqual(self.git(self.projects, "branch", "--list", paused["branch"]), "")

    def test_force_cleanup_paused_project_does_not_touch_reused_slots(self) -> None:
        paused = self.pause_example()
        self.ensure_slot("p4")
        self.cli("resume", "--selector", paused["uuid"], "--slot", "p4")
        self.cli("pause", "--selector", "p4", "--confirm-stopped")
        self.create_stable("other", "p4")
        other = fixtures.state_file(self.projects, "p4").read_bytes()
        coordinator = Path(paused["coordinator"])
        note = coordinator / "local-note.txt"
        note.write_text("Keep this note\n")

        preview = self.cli("cleanup", "--selector", paused["uuid"], "--force", "--dry-run")
        self.assertIn("(no slot)", preview.stdout)
        self.assertTrue(note.exists())
        self.interactive("cleanup", "--selector", paused["uuid"], "--force", reply=b"y\n")

        self.assertFalse(coordinator.exists())
        self.assertFalse(self.checkout("alpha").exists())
        self.assertEqual(other, fixtures.state_file(self.projects, "p4").read_bytes())
        self.assertEqual(self.git(self.slots / "p4", "branch", "--show-current"), "other")
        archived, = fixtures.read_state(self.projects)["archive"]
        self.assertEqual(archived["uuid"], paused["uuid"])
        self.assertIsNone(archived["slot"])
        self.assertEqual(archived["last_slot"], "p4")
        self.assertEqual((Path(archived["force_coordinator_recovery"]) / note.name).read_text(), "Keep this note\n")
        self.assertEqual(self.git(self.projects, "branch", "--list", "example"), "")

    def test_cleanup_confirms_and_stashes_ignored_stable_coordinator_files(self) -> None:
        paused = self.pause_example()
        self.cli("resume", "--selector", paused["uuid"], "--slot", "p3")
        coordinator = Path(paused["coordinator"])
        with (self.projects / ".git" / "info" / "exclude").open("a") as handle:
            handle.write("\nlocal-cache\n")
        cache = coordinator / "local-cache"
        cache.write_text("Keep this cache.\n")

        preview = self.cli("cleanup", "--selector", "p3", "--dry-run", ok=False)
        self.assertIn("!! local-cache", preview.stderr)
        self.interactive("cleanup", "--selector", "p3", reply=b"n\n", ok=False)
        self.assertEqual(cache.read_text(), "Keep this cache.\n")
        self.assertTrue(self.checkout("alpha").exists())

        result = self.interactive("cleanup", "--selector", "p3", reply=b"y\n")
        self.assertIn("Preserved coordinator changes", result.stdout)
        self.assertEqual(self.git(self.projects, "show", "stash@{0}^3:local-cache"), "Keep this cache.")
        self.assertEqual(self.git(self.projects, "ls-tree", "stash@{0}^3", "--", "repos"), "")
        self.assertFalse(coordinator.exists())

    def test_cleanup_preserves_an_ignored_foreign_repository(self) -> None:
        paused = self.pause_example()
        self.cli("resume", "--selector", paused["uuid"], "--slot", "p3")
        coordinator = Path(paused["coordinator"])
        with (self.projects / ".git" / "info" / "exclude").open("a") as handle:
            handle.write("\nforeign/\n")
        foreign = coordinator / "foreign"
        self.git(self.root, "init", str(foreign))

        result = self.interactive("cleanup", "--selector", "p3", reply=b"y\n", ok=False)
        self.assertIn("foreign repository", result.stderr)
        self.assertNotIn("Continue cleanup anyway?", result.stderr)
        self.assertTrue((foreign / ".git").exists())
        self.assertTrue(self.checkout("alpha").exists())

    def test_cleanup_refuses_git_invisible_special_files_in_the_coordinator(self) -> None:
        paused = self.pause_example()
        self.cli("resume", "--selector", paused["uuid"], "--slot", "p3")
        coordinator = Path(paused["coordinator"])
        with (self.projects / ".git" / "info" / "exclude").open("a") as handle:
            handle.write("\nlocal-pipe\n")
        pipe = coordinator / "local-pipe"
        os.mkfifo(pipe)

        result = self.interactive("cleanup", "--selector", "p3", reply=b"y\n", ok=False)
        self.assertIn("Git cannot preserve this coordinator file", result.stderr)
        self.assertTrue(pipe.is_fifo())
        self.assertTrue(self.checkout("alpha").exists())

    def test_force_cleanup_uses_display_branch_from_pending_rename(self) -> None:
        paused = self.pause_example()
        self.cli("resume", "--selector", paused["uuid"], "--slot", "p3")
        path = fixtures.state_file(self.projects)
        record = json.loads(path.read_text())
        record.update(state="renaming", pending_rename={"name": "renamed", "old_branch": "example", "branch": "renamed"})
        path.write_text(json.dumps(record))
        anchor = self.slots / "p3"
        self.git(anchor, "branch", "-m", "renamed")

        self.interactive("cleanup", "--selector", "p3", "--force", reply=b"y\n")
        self.assertEqual(self.git(anchor, "branch", "--show-current"), "p3")
        self.assertFalse((anchor / "project").is_symlink())
        self.assertFalse(Path(paused["coordinator"]).exists())
        self.assertEqual(self.git(self.projects, "branch", "--list", "renamed"), "")
        self.assertEqual(fixtures.read_state(self.projects)["archive"][0]["uuid"], paused["uuid"])
