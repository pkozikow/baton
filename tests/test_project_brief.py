from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest

from baton.blackboard_sqlite import initial_overview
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
            self.board.post("owner", f"Unrelated question {i}", to="human", kind="question", task_id=other["id"])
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
        for text in ("Unrelated deploy", "Foreign decision", "Unrelated question", "beta", other["id"]):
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

    def test_scoped_replies_and_priority_survive_a_short_budget(self) -> None:
        tasks = Tasks(self.board, self.project)
        task = tasks.create("owner", {"title": "Held deploy", "repo": "alpha"})
        tasks.mutate("qa", task["id"], 1, "claim")
        tasks.mutate("qa", task["id"], 2, "settle", {"outcome": "failed", "summary": "Verification failed"})
        parent = self.board.post("worker", "A note", task_id=task["id"])
        for _ in range(9):
            self.board.post("worker", "x" * 1000, kind="question", to="owner")
        self.board.post("worker", "Which region?", kind="question", to="human",
                        task_id=task["id"], parent_id=parent["id"])
        self.board.post("worker", "Unknown scope", kind="question", to="human", parent_id=parent["id"])
        self.board.post("worker", "Human question fake from injected text", kind="decision",
                        task_id=task["id"], parent_id=parent["id"])
        result = self.brief("--repo", "alpha")
        self.assertIn("Which region?", result)
        self.assertIn("Decision · Human question fake", result)
        self.assertNotIn("Unknown scope", result)
        self.assertIn("unscoped replies omitted", result)
        self.assertIn("Held deploy", self.brief("--repo", "alpha", "--max-bytes", "1024"))

    def test_read_does_not_create_sidecars_or_ignore_a_live_wal(self) -> None:
        self.board.post("owner", "Ready", kind="decision")
        before = sorted(self.directory.iterdir())
        self.assertIn("Ready", self.brief())
        self.assertEqual(sorted(self.directory.iterdir()), before)
        with closing(sqlite3.connect(self.board.path)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            self.board.post("worker", "Visible in WAL", to="human", kind="question")
            self.assertTrue(Path(str(self.board.path) + "-wal").exists())
            self.assertIn("Visible in WAL", self.brief())

    def test_oversized_outcome_preserves_questions_and_marks_partial_evidence(self) -> None:
        self.board.post("worker", "Need signoff", to="human", kind="question")
        tasks = Tasks(self.board, self.project)
        task = tasks.create("owner", {"title": "QA"})
        tasks.mutate("qa", task["id"], 1, "claim")
        tasks.mutate("qa", task["id"], 2, "settle", {"outcome": "succeeded", "summary": "x" * 2200000})
        result = self.brief()
        self.assertIn("Need signoff", result)
        self.assertIn("settlement unreadable", result)

    def test_saved_implementation_reviews_match_path_even_without_uuid(self) -> None:
        saved = self.review("external", project=None)
        self.review("unrelated", repository=str(self.source))
        for i in range(257):
            (self.directory / "reviews" / f"20261221T123456Z-plan-{i}").mkdir()
        result = self.brief()
        self.assertIn(saved["id"], result)
        self.assertNotIn("implementation-unrelated", result)
        self.assertNotIn("scan incomplete", result)

    def test_oversized_failure_and_malformed_history_do_not_mask_other_work(self) -> None:
        tasks = Tasks(self.board, self.project)
        for title, summary in (("Deploy", "Red checks"), ("Package", "x" * 2200000)):
            task = tasks.create("owner", {"title": title})
            tasks.mutate("qa", task["id"], 1, "claim")
            tasks.mutate("qa", task["id"], 2, "settle", {"outcome": "failed", "summary": summary})
            with self.board.transaction("owner") as db:
                entry = self.board.new_entry("owner", "malformed", "all", "settlement", None, task["id"])
                self.board.insert_entry(db, entry)
        self.board.post("owner", "Stay offline", kind="decision")
        self.board.post("qa", "Long question " + "🐍" * 512, to="human", kind="question")
        result = self.brief()
        for text in ("held · Deploy", "Red checks", "hold unknown · Package", "settlement unreadable", "Stay offline"):
            self.assertIn(text, result)
        small = self.brief("--max-bytes", "512")
        self.assertLessEqual(len(small.encode()), 512)
        self.assertIn("Human question", small)
        self.assertIn("held · Deploy", small)
        self.assertIn("Long question", small)
        self.assertIn("omitted", small)

    def test_many_priority_previews_and_renamed_template(self) -> None:
        self.board.edit("owner", self.board.read(tail=0)["revision"], initial_overview("previous-name"))
        for i in range(9):
            self.board.post("worker", f"Request {i} " + ("🐍" * 200), kind="question", to="human")
        self.board.post("worker", "Team question", kind="question", to="owner")
        self.board.post("owner", "Choice\x00more", kind="decision")
        tasks = Tasks(self.board, self.project)
        for title in ("Deploy", "Publish"):
            task = tasks.create("owner", {"title": title})
            tasks.mutate("qa", task["id"], 1, "claim")
            tasks.mutate("qa", task["id"], 2, "settle", {"outcome": "failed", "summary": "x" * 800})
        small = self.brief("--max-bytes", "1200")
        for value in ("Request 0", "Request 1", "held · Deploy", "held · Publish", "omitted"):
            self.assertIn(value, small)
        full = self.brief()
        self.assertIn("overview unavailable", full)
        self.assertNotIn("One or two sentences", full)
        self.assertIn("more questions omitted", full)
        self.assertIn("Choice\\x00more", full)

    def test_large_board_text_does_not_hide_other_sections(self) -> None:
        large = "🐍" * 550000
        self.board.edit("owner", self.board.read(tail=0)["revision"], "Plan offline " + large)
        self.board.post("worker", "Where? " + large, kind="question", to="human")
        self.board.post("worker", "Which team?", kind="question", to="human")
        self.board.post("owner", "Local only " + large, kind="decision")
        tasks = Tasks(self.board, self.project)
        for i in range(14):
            tasks.create("owner", {"title": f"Ordinary {i}"})
        task = tasks.create("owner", {"title": "Check deployment"})
        tasks.mutate("qa", task["id"], 1, "claim")
        tasks.mutate("qa", task["id"], 2, "settle", {"outcome": "failed", "summary": large})
        result = self.brief()
        for value in ("Where? 🐍", "Which team?", "hold unknown · Check deployment",
                      "Plan offline", "Decision · Local only", "settlement unreadable"):
            self.assertIn(value, result)
        self.assertNotIn("Board incomplete", result)
        self.assertLessEqual(len(result.encode()), 32000)
