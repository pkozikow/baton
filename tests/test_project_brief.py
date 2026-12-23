import json
from pathlib import Path
import unittest

from baton.tasks import Tasks
import test_attention as fixtures
from test_project_manager import read_state, state_file


class ProjectBriefTest(unittest.TestCase):
    setUp = fixtures.AttentionTest.setUp
    cli = fixtures.AttentionTest.cli
    git = fixtures.AttentionTest.git
    make_repo = fixtures.AttentionTest.make_repo
    create = fixtures.AttentionTest.create
    run_command = fixtures.AttentionTest.run_command
    review = fixtures.AttentionTest.review

    def brief(self, *args: str) -> str:
        return self.cli("brief", "--selector", self.project["uuid"], *args).stdout

    def test_local_context_and_evidence_without_authority(self) -> None:
        self.board.edit("owner", self.board.read(tail=0)["revision"], "## Goal\nShip offline\n## Phase\nTesting")
        self.board.post("owner", "Use SQLite for atomicity", kind="decision")
        answered = self.board.post("worker", "Resolved question", to="human", kind="question")
        self.board.post("human", "Yes", kind="answer", parent_id=answered["id"])
        pending = self.board.post("worker", "Release now?", to="human", kind="question")
        tasks = Tasks(self.board, self.project)
        task = tasks.create("owner", {"title": "QA", "assignee": "qa"})
        tasks.mutate("qa", task["id"], 1, "claim")
        tasks.mutate("qa", task["id"], 2, "settle", {"outcome": "succeeded", "summary": "Checked offline",
                                                     "report": "validation/qa/report.md"})
        saved = self.review("current")
        self.review("foreign", project={"uuid": "e" * 32})
        self.review("temporary", saved=False)
        self.cli("session", "claim", "--provider", "codex", "--session-id", "63e3cea5-6be7-492f-90a6-9028649543d9",
                 "--selector", "example", cwd=self.manager.coordinator_path(self.project))
        before = self.board.read(tail=20)
        result = self.brief()
        for value in (self.project["uuid"], "Ship offline", "Testing", "Use SQLite for atomicity",
                      pending["id"], "Release now?", "Checked offline", "validation/qa/report.md",
                      self.repo["branch"], str(self.path), saved["id"], saved["head_sha"], "1 of 2",
                      str(self.directory / "plan.md"), "ownership"):
            self.assertIn(value, result)
        for value in ("Resolved question", "63e3cea5-6be7-492f-90a6-9028649543d9", "implementation-foreign", "implementation-temporary"):
            self.assertNotIn(value, result)
        self.assertEqual(self.cli("brief", cwd=self.path).stdout, result)
        self.assertEqual(self.board.read(tail=20), before)
        self.assertIn("63e3cea5-6be7-492f-90a6-9028649543d9", self.cli("status", "example", "--json").stdout)

    def test_repo_filter_before_caps_and_cross_repo_blockers(self) -> None:
        self.make_repo("beta")
        self.cli("add", "beta", "--selector", "example")
        tasks = Tasks(self.board, read_state(self.projects)["projects"]["p3"])
        other = tasks.create("owner", {"title": "Unrelated deploy", "repo": "beta"})
        self.board.post("owner", "Shared decision", kind="decision")
        self.board.post("owner", "Foreign decision", kind="decision", task_id=other["id"])
        for i in range(15):
            tasks.create("owner", {"title": f"Ordinary {i}"})
            self.board.post("owner", f"Other question {i}", to="human", kind="question", task_id=other["id"])
        self.board.post("worker", "Shared question", to="human", kind="question")
        blocked = tasks.create("owner", {"title": "Ship alpha", "repo": "alpha"})
        tasks.dependency("owner", blocked["id"], other["id"], 1)
        failed = tasks.create("owner", {"title": "Check alpha", "repo": "alpha"})
        tasks.mutate("qa", failed["id"], 1, "claim")
        tasks.mutate("qa", failed["id"], 2, "settle", {"outcome": "failed", "summary": "Missing fixture"})
        result = self.brief("--repo", "alpha")
        for text in ("Shared question", "Shared decision", "blocked by open prerequisite", "Ship alpha",
                     "held", "Check alpha", "Missing fixture", "more omitted"):
            self.assertIn(text, result)
        for text in ("Unrelated deploy", "Foreign decision", "Other question", "beta", other["id"]):
            self.assertNotIn(text, result)
        tasks.mutate("owner", failed["id"], 3, "assign", {"assignee": "next"})
        self.assertNotIn("Missing fixture", self.brief())
        self.assertIn("not registered", self.cli("brief", "--selector", "example", "--repo", "missing", ok=False).stderr)

    def test_byte_budget_includes_newline_and_escapes_recorded_text(self) -> None:
        self.board.edit("owner", self.board.read(tail=0)["revision"], "💬" * 10000)
        for i in range(12):
            self.board.post("worker", f"Urgent {i}?\n\x1b[31m" + "🐍" * 500, kind="question", to="human")
            self.board.post("owner", "界" * 1000, kind="decision")
        for limit in (512, 513, 769, 4096, 32000):
            text = self.brief("--max-bytes", str(limit))
            self.assertLessEqual(len(text.encode()), limit)
            self.assertTrue(text.endswith("\n"))
            self.assertIn("baton status --selector " + self.project["uuid"], text)
            self.assertIn("Human question", text)
            self.assertIn("omitted", text)
            self.assertNotIn("\x1b", text)
        self.assertEqual(self.brief(), text)
        self.assertIn("at least 512", self.cli("brief", "--selector", "example", "--max-bytes", "511", ok=False).stderr)

    def test_busy_board_missing_worktree_and_paused_project(self) -> None:
        self.assertIn("overview unavailable", self.brief())
        with self.board._locked():
            self.assertIn("Board unavailable", self.brief())
        self.cli("pause", "--selector", "example")
        self.assertIn("paused", self.brief())
        self.path.rename(self.root / "moved")
        self.assertIn("HEAD unavailable", self.brief())

    def test_retired_member_keeps_commit_without_checkout(self) -> None:
        self.cli("branch", "init", "alpha", "api", "--selector", "example")
        self.cli("branch", "add", "alpha", "docs", "--selector", "example")
        path = Path(self.cli("path", "example", "alpha", "--member", "api").stdout.strip())
        tip = self.git(path, "rev-parse", "HEAD")
        self.cli("branch", "cleanup", "alpha", "api", "--selector", "example")
        self.assertFalse(path.exists())
        result = self.brief()
        self.assertIn("retired at " + tip, result)
        self.assertIn("alpha/docs", result)
        self.assertNotIn(str(path), result)

    def test_missing_board_does_not_create_state_or_run_providers(self) -> None:
        path = state_file(self.projects)
        record = json.loads(path.read_text())
        record["blackboard"]["directory"] = str(self.root / "absent")
        record["blackboard"]["initialized"] = False
        path.write_text(json.dumps(record))
        before = path.read_bytes()
        bindir = self.root / "traps"
        bindir.mkdir()
        for name in ("gh", "claude", "codex", "gws", "ssh"):
            trap = bindir / name
            trap.write_text(f'#!/bin/sh\ntouch "{bindir}/called"\nexit 1\n')
            trap.chmod(0o755)
        self.env["PATH"] = str(bindir) + ":" + self.env["PATH"]
        self.assertIn("Board unavailable", self.brief())
        self.assertFalse((self.root / "absent").exists())
        self.assertFalse((bindir / "called").exists())
        self.assertEqual(before, path.read_bytes())
