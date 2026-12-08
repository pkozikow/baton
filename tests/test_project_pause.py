"""Opt-in Claude coordinator migration and slot reuse."""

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
    ensure_slot = fixtures.ProjectManagerTest.ensure_slot

    def snapshot(self, selector: str) -> dict:
        return json.loads(self.cli("status", "--selector", selector, "--json").stdout)

    def make_owned_project(self, provider: str = "claude") -> tuple[str, str]:
        self.make_repo("alpha")
        self.create("alpha")
        session = str(uuid4())
        self.cli("session", "claim", "--selector", "p3", "--provider", provider, "--session-id", session)
        return self.snapshot("p3")["uuid"], session

    def test_pause_migrates_once_and_resumes_in_another_slot(self) -> None:
        identifier, session = self.make_owned_project()
        original = self.snapshot("p3")
        first = self.slots / "p3"
        old_tip = self.git(first, "rev-parse", "HEAD")
        code = Path(original["entries"][0]["path"])
        (code / "unfinished.txt").write_text("work in progress")
        self.cli("pause", "--selector", "p3", "--migrate", "--confirm-stopped")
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

        self.cli("pause", "--selector", "p4", "--confirm-stopped")
        self.assertFalse((second / "project").is_symlink())
        self.assertEqual(self.git(second, "branch", "--show-current"), "p4")
        self.cli("resume", "--selector", identifier, "--slot", "p4")
        self.assertEqual(Path(self.snapshot("p4")["coordinator"]), coordinator)

    def snapshot_from(self, cwd: Path) -> dict:
        return json.loads(self.cli("status", "--json", cwd=cwd).stdout)

    def test_interrupted_resume_keeps_slot_reserved_and_can_retry(self) -> None:
        identifier, _session = self.make_owned_project()
        self.cli("pause", "--selector", "p3", "--migrate", "--confirm-stopped")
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
        refused = self.cli("pause", "--selector", "p3", "--migrate", ok=False)
        self.assertIn("--confirm-stopped", refused.stderr)
        self.cli("pause", "--selector", "p3", "--migrate", "--confirm-stopped")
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

    def test_refuses_migrating_an_antigravity_owner(self) -> None:
        identifier, _session = self.make_owned_project("agy")
        error = self.cli("pause", "--selector", "p3", "--migrate", "--confirm-stopped", ok=False)
        self.assertIn("only supports Claude-owned projects", error.stderr)
        self.assertEqual(self.snapshot("p3")["uuid"], identifier)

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
                result = self.cli("pause", "--selector", "p3", "--migrate", "--confirm-stopped", ok=False)
                self.assertIn("owner session is running", result.stderr)
            finally:
                if marker.exists() and marker.read_text():
                    os.kill(int(marker.read_text()), 15)
                else:
                    running.terminate()
        self.assertEqual(self.snapshot("p3")["state"], "active")
