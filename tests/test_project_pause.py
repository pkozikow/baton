"""Coordinator creation, migration, and slot reuse."""

import json
import os
from pathlib import Path
import subprocess
import time
import unittest
from uuid import uuid4

import test_project_manager as fixtures


class ProjectPauseTest(unittest.TestCase):
    setUp = fixtures.ProjectManagerTest.setUp
    run_command = fixtures.ProjectManagerTest.run_command
    git = fixtures.ProjectManagerTest.git
    cli = fixtures.ProjectManagerTest.cli
    make_repo = fixtures.ProjectManagerTest.make_repo
    checkout = fixtures.ProjectManagerTest.checkout
    create = fixtures.ProjectManagerTest.create
    create_legacy = fixtures.ProjectManagerTest.create_legacy
    ensure_slot = fixtures.ProjectManagerTest.ensure_slot
    coordinator = fixtures.ProjectManagerTest.coordinator

    def snapshot(self, selector: str) -> dict:
        return json.loads(self.cli("status", "--selector", selector, "--json").stdout)

    def make_owned_project(self, provider: str = "claude", *, legacy: bool = False) -> tuple[str, str]:
        self.make_repo("alpha")
        (self.create_legacy if legacy else self.create)("alpha")
        session = str(uuid4())
        self.cli("session", "claim", "--selector", "p3", "--provider", provider, "--session-id", session,
                 cwd=self.coordinator("p3"))
        return self.snapshot("p3")["uuid"], session

    def test_pause_migrates_once_and_resumes_in_another_slot(self) -> None:
        identifier, session = self.make_owned_project(legacy=True)
        original = self.snapshot("p3")
        first = self.slots / "p3"
        old_tip = self.git(first, "rev-parse", "HEAD")
        code = Path(original["entries"][0]["path"])
        (code / "unfinished.txt").write_text("work in progress")
        self.cli("pause", "--selector", "p3", "--confirm-stopped")
        paused = self.snapshot(identifier)
        coordinator = Path(paused["coordinator"])
        self.assertEqual((paused["state"], paused["slot"], paused["last_slot"]), ("paused", None, "p3"))
        self.assertEqual(paused["owner"], original["owner"])
        self.assertEqual(paused["blackboard"], original["blackboard"])
        self.assertEqual(paused["master_path"], original["master_path"])
        self.assertEqual(self.git(coordinator, "rev-parse", "HEAD"), old_tip)
        self.assertEqual(self.git(first, "branch", "--show-current"), "p3")
        self.assertIn("p3: idle", self.cli("list").stdout)
        self.assertIn("example [paused]", self.cli("list").stdout)
        self.assertEqual(self.snapshot_from(coordinator)["uuid"], identifier)
        search = json.loads(self.cli("search", "example", "--state", "paused", "--json").stdout)
        self.assertEqual([result["uuid"] for result in search["results"]], [identifier])

        self.make_repo("beta")
        self.create("beta", slot="p3", name="another")
        self.ensure_slot("p4")
        refused = self.cli("resume", "--selector", identifier, "--slot", "p3", ok=False)
        self.assertIn("occupied by another", refused.stderr)
        self.cli("resume", "--selector", identifier, "--slot", "p4")
        resumed = self.snapshot("p4")
        second = self.slots / "p4"
        self.assertEqual((resumed["uuid"], resumed["state"], resumed["coordinator"]),
                         (identifier, "active", str(coordinator)))
        self.assertEqual((second / "project").readlink(), coordinator)
        self.assertEqual(self.git(second, "branch", "--show-current"), "example")
        self.assertEqual(self.git(first, "branch", "--show-current"), "another")
        self.assertEqual((coordinator / "repos" / "alpha").readlink(), code)
        self.assertEqual((code / "unfinished.txt").read_text(), "work in progress")

        marker = self.root / "owner-resume.txt"
        provider = self.root / "fake-claude"
        provider.write_text(f"#!/bin/sh\npwd -P > '{marker}'\nprintf '%s\\n' \"$@\" >> '{marker}'\n")
        provider.chmod(0o755)
        self.env["CLAUDE_BIN"] = str(provider)
        self.cli("session", "resume", cwd=second)
        self.assertEqual(marker.read_text().splitlines(), [str(coordinator), "--resume", session])

        self.cli("pause", "--selector", "p4")
        self.assertFalse((second / "project").is_symlink())
        self.assertEqual(self.git(second, "branch", "--show-current"), "p4")
        self.cli("resume", "--selector", identifier, "--slot", "p4")
        self.assertEqual(Path(self.snapshot("p4")["coordinator"]), coordinator)

    def snapshot_from(self, cwd: Path) -> dict:
        return json.loads(self.cli("status", "--json", cwd=cwd).stdout)

    def assert_pause_preflight_left_project_untouched(self) -> str:
        registry = fixtures.state_file(self.projects)
        original = registry.read_bytes()
        worktrees = self.git(self.projects, "worktree", "list", "--porcelain")
        branches = self.git(self.projects, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads")
        coordinator = self.coordinator("p3")
        manifest = (coordinator / "project.json").read_bytes()
        result = self.cli("pause", "--selector", "p3", "--confirm-stopped", ok=False)
        self.assertEqual(registry.read_bytes(), original)
        self.assertEqual(self.git(self.projects, "worktree", "list", "--porcelain"), worktrees)
        self.assertEqual(self.git(self.projects, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads"), branches)
        self.assertEqual((coordinator / "project.json").read_bytes(), manifest)
        self.assertEqual(self.snapshot("p3")["state"], "active")
        return result.stderr

    def test_pause_preflight_leaves_dirty_stable_coordinator_active(self) -> None:
        self.make_owned_project()
        coordinator = self.coordinator("p3")
        manifest = coordinator / "project.json"
        dirty_manifest = manifest.read_bytes() + b"\n"
        manifest.write_bytes(dirty_manifest)
        error = self.assert_pause_preflight_left_project_untouched()
        self.assertIn("uncommitted", error)
        self.assertEqual(manifest.read_bytes(), dirty_manifest)
        self.assertEqual((self.slots / "p3" / "project").readlink(), coordinator)

    def test_pause_preflight_preserves_stray_file_in_occupied_display_slot(self) -> None:
        self.make_owned_project()
        coordinator = self.coordinator("p3")
        slot = self.slots / "p3"
        stray = slot / "slot-local-note.txt"
        stray.write_text("Keep this note.\n")
        self.assert_pause_preflight_left_project_untouched()
        self.assertEqual(stray.read_text(), "Keep this note.\n")
        self.assertEqual((slot / "project").readlink(), coordinator)

    def test_pause_preflight_preserves_ignored_file_that_collides_with_idle_branch(self) -> None:
        self.make_owned_project()
        idle = self.root / "idle-checkout"
        self.git(self.projects, "worktree", "add", str(idle), "p3")
        (idle / "slot-cache.txt").write_text("Idle branch contents\n")
        self.git(idle, "add", "slot-cache.txt")
        self.git(idle, "commit", "-m", "Record idle fixture")
        self.git(self.projects, "worktree", "remove", str(idle))
        with (self.projects / ".git" / "info" / "exclude").open("a") as exclude:
            exclude.write("\n/slot-cache.txt\n")
        local = self.slots / "p3" / "slot-cache.txt"
        local.write_text("Keep local contents\n")

        self.assertIn("slot-cache.txt", self.assert_pause_preflight_left_project_untouched())
        self.assertEqual(local.read_text(), "Keep local contents\n")

    def test_pause_preflight_refuses_legacy_repos_entries_before_migration(self) -> None:
        identifier, _session = self.make_owned_project(legacy=True)
        coordinator = self.coordinator("p3")
        stray = coordinator / "repos" / "unexpected.txt"
        stray.write_text("Unmanaged coordinator data.\n")
        self.assertEqual(self.git(coordinator, "status", "--porcelain"), "")
        self.assert_pause_preflight_left_project_untouched()
        self.assertFalse((self.slots / "coordinators" / identifier).exists())
        self.assertEqual(stray.read_text(), "Unmanaged coordinator data.\n")
        self.assertTrue((coordinator / "repos" / "alpha").is_symlink())

    def test_pause_preflight_refuses_ignored_legacy_files_before_migration(self) -> None:
        identifier, _session = self.make_owned_project(legacy=True)
        coordinator = self.coordinator("p3")
        ignored = coordinator / "operator-note.txt"
        with (self.projects / ".git" / "info" / "exclude").open("a") as exclude:
            exclude.write("\n/operator-note.txt\n")
        ignored.write_text("Keep this ignored note with its project.\n")
        self.assertEqual(self.git(coordinator, "status", "--porcelain"), "")
        error = self.assert_pause_preflight_left_project_untouched()
        self.assertIn("ignored", error)
        self.assertFalse((self.slots / "coordinators" / identifier).exists())
        self.assertEqual(ignored.read_text(), "Keep this ignored note with its project.\n")

    def test_interrupted_resume_keeps_slot_reserved_and_can_retry(self) -> None:
        identifier, _session = self.make_owned_project(legacy=True)
        self.cli("pause", "--selector", "p3", "--confirm-stopped")
        self.ensure_slot("p4")
        coordinator = Path(self.snapshot(identifier)["coordinator"])
        hooks = self.root / "hooks"
        hooks.mkdir()
        hook = hooks / "pre-commit"
        hook.write_text(f"#!/bin/sh\n[ \"$(pwd -P)\" != '{coordinator}' ]\n")
        hook.chmod(0o755)
        self.env["GIT_CONFIG_VALUE_3"] = str(hooks)
        self.cli("resume", "--selector", identifier, "--slot", "p4", ok=False)
        pending = self.snapshot("p4")
        self.assertEqual((pending["uuid"], pending["state"]), (identifier, "resuming"))
        self.assertTrue(self.git(coordinator, "status", "--porcelain"))
        self.env["GIT_CONFIG_VALUE_3"] = "/dev/null"
        self.cli("resume", "--selector", identifier, "--slot", "p4")
        self.assertEqual(self.snapshot("p4")["state"], "active")
        self.assertEqual((self.slots / "p4" / "project").readlink(), coordinator)
        self.assertEqual(self.git(coordinator, "status", "--porcelain"), "")

    def test_pause_requires_attestation_and_refuses_paused_work(self) -> None:
        identifier, _session = self.make_owned_project()
        # A failed pause also takes the lease, but cannot establish a clean exit.
        for _ in range(2):
            refused = self.cli("pause", "--selector", "p3", ok=False)
            self.assertIn("Baton has no verified exit", refused.stderr)
            self.assertIn("--confirm-stopped", refused.stderr)
        self.cli("pause", "--selector", "p3", "--confirm-stopped")
        data = self.snapshot(identifier)
        generation = data["blackboard"]["generation"]
        plan = Path(data["master_path"])
        plan.write_text("# Isolated plan\n")
        for args in (
            ("session", "resume", "--selector", identifier),
            ("blackboard", "post", "--selector", identifier, "--expected-generation", generation,
             "--agent", "owner", "--text", "write while paused"),
            ("artifacts", "commit", "--selector", identifier, "-m", "Try", "--no-push", str(plan)),
        ):
            with self.subTest(command=args[:2]):
                self.assertIn("paused", self.cli(*args, ok=False).stderr)

    def test_legacy_antigravity_can_pause_and_reassign(self) -> None:
        identifier, _session = self.make_owned_project("agy", legacy=True)
        self.cli("pause", "--selector", "p3", "--confirm-stopped")
        self.assertEqual(self.snapshot(identifier)["state"], "paused")
        self.ensure_slot("p4")
        self.cli("resume", "--selector", identifier, "--slot", "p4")
        self.assertEqual(self.snapshot("p4")["uuid"], identifier)
        # The native resume command can silently reopen the old slot's workspace.
        result = self.cli("session", "resume", "--selector", identifier, ok=False)
        self.assertIn("still uses the original coordinator", result.stderr)

    def test_new_project_launches_owner_in_stable_coordinator(self) -> None:
        self.make_repo("alpha")
        self.create("alpha")
        data = self.snapshot("p3")
        identifier = data["uuid"]
        coordinator = Path(data["coordinator"])
        slot = self.slots / "p3"
        self.assertEqual(coordinator, self.slots / "coordinators" / identifier)
        self.assertEqual((slot / "project").readlink(), coordinator)
        self.assertEqual(self.git(slot, "branch", "--show-current"), "example")
        self.assertEqual(self.git(coordinator, "branch", "--show-current"), "baton-coordinator/" + identifier)

        session = str(uuid4())
        refused = self.cli("session", "claim", "--provider", "agy", "--session-id", session, cwd=slot, ok=False)
        self.assertIn("run baton session start from the slot", refused.stderr)
        marker = self.root / "provider-cwd"
        provider = self.root / "fake-agy"
        provider.write_text(
            f"#!/bin/sh\npwd -P > '{marker}'\n"
            f"if [ \"$1\" = '-i' ]; then '{fixtures.SCRIPT}' session claim "
            f"--provider agy --session-id '{session}'; fi\n"
        )
        provider.chmod(0o755)
        self.env["AGY_BIN"] = str(provider)
        self.cli("session", "start", "--provider", "agy", cwd=slot)
        self.assertEqual(marker.read_text().strip(), str(coordinator))
        self.assertEqual(self.snapshot("p3")["owner"]["session_id"], session)
        self.cli("pause", "--selector", "p3")
        self.ensure_slot("p4")
        self.cli("resume", "--selector", identifier, "--slot", "p4")
        self.cli("session", "resume", cwd=self.slots / "p4")
        self.assertEqual(marker.read_text().strip(), str(coordinator))

    def test_unowned_project_can_pause(self) -> None:
        self.make_repo("alpha")
        self.create("alpha")
        identifier = self.snapshot("p3")["uuid"]
        self.cli("pause", "--selector", "p3")
        paused = self.snapshot(identifier)
        self.assertEqual(paused["state"], "paused")
        self.assertIsNone(paused["owner"])

    def test_failed_resume_invalidates_previous_clean_exit(self) -> None:
        self.make_owned_project()
        provider = self.root / "fake-claude"
        provider.write_text("#!/bin/sh\nexit 0\n")
        provider.chmod(0o755)
        self.env["CLAUDE_BIN"] = str(provider)
        self.cli("session", "resume", "--selector", "p3")
        provider.write_text("#!/bin/sh\nexit 9\n")
        failed = self.cli("session", "resume", "--selector", "p3", ok=False)
        self.assertEqual(failed.returncode, 9)
        refused = self.cli("pause", "--selector", "p3", ok=False)
        self.assertIn("Baton has no verified exit", refused.stderr)

    def test_direct_claim_invalidates_previous_clean_exit(self) -> None:
        _identifier, session = self.make_owned_project()
        provider = self.root / "fake-claude"
        provider.write_text("#!/bin/sh\nexit 0\n")
        provider.chmod(0o755)
        self.env["CLAUDE_BIN"] = str(provider)
        self.cli("session", "resume", "--selector", "p3")
        self.cli("session", "claim", "--selector", "p3", "--provider", "claude", "--session-id", session,
                 cwd=self.coordinator("p3"))
        refused = self.cli("pause", "--selector", "p3", ok=False)
        self.assertIn("Baton has no verified exit", refused.stderr)

    def test_pause_refuses_while_baton_managed_owner_is_running(self) -> None:
        identifier, _session = self.make_owned_project()
        marker = self.root / "owner-entered"
        provider = self.root / "fake-claude"
        provider.write_text(f"#!/bin/sh\nprintf '%s' \"$$\" > '{marker}'\nexec sleep 60\n")
        provider.chmod(0o755)
        self.env["CLAUDE_BIN"] = str(provider)
        with subprocess.Popen(
            [str(fixtures.SCRIPT), "session", "resume", "--selector", identifier], env=self.env,
            cwd=self.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ) as running:
            try:
                for _ in range(100):
                    if marker.exists() or running.poll() is not None:
                        break
                    time.sleep(0.02)
                self.assertTrue(marker.exists())
                for flags in ([], ["--confirm-stopped"]):
                    with self.subTest(flags=flags):
                        result = self.cli("pause", "--selector", "p3", *flags, ok=False)
                        self.assertIn("owner session is running", result.stderr)
            finally:
                if marker.exists() and marker.read_text():
                    os.kill(int(marker.read_text()), 15)
                else:
                    running.terminate()
        self.assertEqual(self.snapshot("p3")["state"], "active")
