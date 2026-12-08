import json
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
    create = fixtures.ProjectManagerTest.create
    interactive = retirement_fixtures.ProjectRetirementTest.interactive
    ensure_slot = fixtures.ProjectManagerTest.ensure_slot

    def pause_example(self) -> dict[str, Any]:
        self.make_repo("alpha")
        self.create("alpha")
        self.cli("session", "claim", "--selector", "p3", "--provider", "claude",
                 "--session-id", "12345678-1234-1234-1234-123456789012")
        self.cli("pause", "--selector", "p3", "--migrate", "--confirm-stopped")
        return json.loads(self.cli("status", "example", "--json").stdout)

    def test_abandon_paused_project_with_every_slot_occupied(self) -> None:
        paused = self.pause_example()
        source = self.repos / "alpha"
        self.git(self.checkout("alpha"), "commit", "--allow-empty", "-m", "Unmerged project commit")
        tip = self.git(self.checkout("alpha"), "rev-parse", "HEAD")
        for slot in SLOT_NAMES:
            self.create("alpha", slot=slot, name=f"other-{slot}")
        slots = {slot: fixtures.state_file(self.projects, slot).read_bytes() for slot in SLOT_NAMES}
        self.interactive("abandon", "--selector", paused["uuid"], reply=b"y\ny\n")
        self.assertEqual(slots, {slot: fixtures.state_file(self.projects, slot).read_bytes() for slot in SLOT_NAMES})
        self.assertFalse(Path(paused["coordinator"]).exists())
        self.assertFalse(self.checkout("alpha").exists())
        archived, = fixtures.read_state(self.projects)["archive"]
        self.assertEqual(archived["uuid"], paused["uuid"])
        self.assertEqual(archived["state"], "archived")
        self.assertIsNone(archived["slot"])
        self.assertEqual(archived["last_slot"], "p3")
        self.assertNotIn("pending_abandon", archived)
        self.assertEqual(self.git(source, "rev-parse", archived["repos"][0]["backup_ref"]), tip)

    def test_cleanup_resumes_after_the_stable_coordinator_was_removed(self) -> None:
        paused = self.pause_example()
        self.ensure_slot("p4")
        self.cli("resume", "--selector", paused["uuid"], "--slot", "p4")
        hooks = self.root / "hooks"
        hooks.mkdir()
        hook = hooks / "reference-transaction"
        ref = f"refs/heads/{paused['branch']}"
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
