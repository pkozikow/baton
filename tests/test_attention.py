import json
import os
import sqlite3
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch

from baton.manager import Manager
from baton.tasks import Tasks
from baton.web import attention
import test_project_manager as fixtures


class AttentionTest(unittest.TestCase):
    run_command = fixtures.ProjectManagerTest.run_command
    git = fixtures.ProjectManagerTest.git
    cli = fixtures.ProjectManagerTest.cli
    make_repo = fixtures.ProjectManagerTest.make_repo
    create = fixtures.ProjectManagerTest.create

    def setUp(self) -> None:
        fixtures.ProjectManagerTest.setUp(self)
        self.source = self.make_repo("alpha")
        self.create("alpha")
        self.project = fixtures.read_state(self.projects)["projects"]["p3"]
        self.repo = self.project["repos"][0]
        self.path = Path(self.repo["path"])
        self.directory = Path(self.project["artifacts_path"])
        self.tmp = self.root / "review-temp"
        self.tmp.mkdir()
        self.env["TMPDIR"] = str(self.tmp)
        patcher = patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.manager = Manager()
        self.board = self.manager.board_for(self.project)

    def sample(self, project: dict | None = None, duration: float = 5) -> dict:
        project = self.project if project is None else project
        return attention.scan(self.manager, [project], time.monotonic() + duration)[project["uuid"]]

    def review(self, suffix: str, *, saved: bool = True, **fields: object) -> dict:
        implementation = fields.get("kind", "implementation") != "plan"
        kind = "implementation" if implementation else "plan"
        record = {
            "id": f"20261220T123456Z-{kind}-{suffix}", "kind": kind, "focus": None,
            "repository": str(self.path), "cwd": str(self.path), "branch": self.repo["branch"],
            "project": {"uuid": self.project["uuid"]},
            "head_sha": self.git(self.path, "rev-parse", "HEAD"),
            "base_ref": self.repo["base_ref"], "merge_base": self.git(self.path, "merge-base", self.repo["base_ref"], "HEAD"),
            "status": "completed", "finished": "2026-12-20T12:34:57+00:00",
            "reviewers": [{"status": "succeeded"}, {"status": "failed"}], **fields,
        }
        name = "peer-review" if implementation else "plan-review"
        location = self.directory / "reviews" / record["id"] if saved else self.tmp / f"{name}.{suffix}"
        location.mkdir(parents=True, exist_ok=True)
        (location / "run.json").write_text(json.dumps(record))
        return record

    def commit(self, path: Path, label: str) -> None:
        self.git(path, "commit", "--allow-empty", "-m", label)

    def test_questions_outside_tail_and_busy_cache_are_scoped_to_generation(self) -> None:
        human = self.board.post("worker", "Review this decision", to="human", kind="question")
        self.board.post("worker", "Team question", to="all", kind="question")
        for number in range(51):
            self.board.post("worker", f"Note {number}")
        first = self.sample()
        self.assertTrue(first["human"])
        self.assertEqual(len(first["attention"]), 2)
        self.assertEqual(self.board.agents(question_limit=1)["questions"][0]["body"], "Review this decision")

        expected = self.board.read(tail=0)["sequence"]
        with attention.BOARD_LOCK:
            sample = self.sample()
            self.assertEqual(sample["board_observed_at"], first["board_observed_at"])
            self.assertIn("showing evidence", " ".join(sample["unknown"]))
            other = {**self.project, "blackboard": {**self.project["blackboard"], "generation": "different"}}
            self.assertFalse(self.sample(other)["human"])
        self.sample()
        with self.board._locked():
            sample = self.sample()
            self.assertTrue(sample["human"])
            self.assertIn("Board busy", " ".join(sample["unknown"]))
        self.assertEqual(self.board.read(tail=0)["sequence"], expected)

        self.board.post("human", "Answered", parent_id=human["id"], kind="answer")
        result = self.sample()
        self.assertFalse(result["human"])
        self.assertEqual(len(result["attention"]), 1)
        self.assertIn("to all", result["attention"][0])

    def test_held_failure_cancelled_dependencies_and_counts(self) -> None:
        tasks = Tasks(self.board, self.project)
        cancelled = tasks.create("owner", {"title": "Old prerequisite"})
        waiting = tasks.create("owner", {"title": "Blocked task"})
        tasks.dependency("owner", waiting["id"], cancelled["id"], 1)
        tasks.mutate("owner", cancelled["id"], 1, "cancel")
        failed = tasks.create("owner", {"title": "Failed task", "assignee": "worker"})
        tasks.mutate("worker", failed["id"], 1, "claim")
        tasks.mutate("worker", failed["id"], 2, "settle", {"outcome": "failed", "summary": "Tests failed"})
        live = tasks.create("owner", {"title": "Running task", "assignee": "worker"})
        tasks.mutate("worker", live["id"], 1, "claim")

        result = self.sample()
        self.assertIn("Held task failure · Failed task", " ".join(result["attention"]))
        self.assertIn("Cancelled prerequisite · Blocked task", " ".join(result["attention"]))
        self.assertIn("In progress · Running task", " ".join(result["working"]))
        self.assertEqual(result["task_counts"], {"cancelled": 1, "in_progress": 1, "open": 2})

    def test_review_attempts_and_snapshot_use_raw_coverage_and_saved_first(self) -> None:
        self.commit(self.path, "Reviewable change")
        snapshot = self.review("general")
        self.review("general", saved=False, status="failed")
        self.review("focus", focus="architecture", status="failed")
        self.review("plan", kind="plan", plan=str(self.directory / "plan.md"), status="running",
                    pid=2**30, pid_start="invalid")
        result = self.sample()
        review = result["reviews"][0]
        self.assertEqual(review["run_id"], snapshot["id"])
        self.assertEqual(review["coverage"], "1 of 2")
        self.assertEqual(review["status"], "same committed snapshot")
        self.assertEqual(len(result["attention"]), 2)
        self.assertIn("Review failed", " ".join(result["attention"]))
        self.assertIn("Review interrupted", " ".join(result["attention"]))

        self.commit(self.path, "Descendant")
        self.assertEqual(self.sample()["reviews"][0]["status"], "new commits")
        self.git(self.path, "update-ref", self.repo["base_ref"], snapshot["head_sha"])
        self.assertEqual(self.sample()["reviews"][0]["status"], "base or history changed")

    def test_reviewed_rows_batch_ordinary_git_checks(self) -> None:
        self.commit(self.path, "Reviewed")
        self.review("batched", base_sha=self.git(self.path, "rev-parse", self.repo["base_ref"]))
        for status, expected in (("same committed snapshot", 2), ("new commits", 3)):
            with self.subTest(status=status), patch.object(attention.prs, "_run", wraps=attention.prs._run) as run:
                review = self.sample()["reviews"][0]
                self.assertEqual(review["status"], status)
                self.assertTrue(review["delta_available"])
                self.assertEqual(sum("git" in call.args[0] for call in run.call_args_list), expected)
            if status == "same committed snapshot":
                self.commit(self.path, "Advanced")

    def test_reviewed_rows_reject_replacement_objects_and_shallow_history(self) -> None:
        self.commit(self.path, "Reviewed")
        record = self.review("history", base_sha=self.git(self.path, "rev-parse", self.repo["base_ref"]))
        self.git(self.path, "replace", record["head_sha"], record["base_sha"])
        review = self.sample()["reviews"][0]
        self.assertEqual(review["status"], "unknown")
        self.assertFalse(review.get("delta_available"))
        self.git(self.path, "replace", "-d", record["head_sha"])
        self.git(self.path, "fetch", "--depth=1", "origin")
        self.assertEqual(self.git(self.path, "rev-parse", "--is-shallow-repository"), "true")
        review = self.sample()["reviews"][0]
        self.assertEqual(review["status"], "unknown")
        self.assertFalse(review.get("delta_available"))

    def test_annotated_base_object_is_not_a_recorded_commit(self) -> None:
        self.git(self.path, "tag", "-a", "base", "-m", "Base")
        self.review("tagged", base_sha=self.git(self.path, "rev-parse", "refs/tags/base"))
        self.assertEqual(self.sample()["reviews"][0]["status"], "unknown")

    def test_contradictory_historical_base_is_unknown(self) -> None:
        self.commit(self.path, "Reviewed")
        self.review("badbase", base_sha=self.git(self.path, "rev-parse", "HEAD"))
        review = self.sample()["reviews"][0]
        self.assertEqual(review["status"], "unknown")
        self.assertFalse(review.get("delta_available"))

    def test_invalid_review_files_and_branch_mismatch_are_unknown(self) -> None:
        self.review("focus", focus="architecture")
        self.assertEqual(self.sample()["reviews"][0]["status"], "no qualifying review")
        bad = self.tmp / "peer-review.bad"
        bad.mkdir()
        (bad / "run.json").symlink_to(self.directory / "reviews" / "missing")
        sample = self.sample()
        self.assertIn("Review run scan incomplete", " ".join(sample["unknown"]))
        self.assertEqual(sample["reviews"][0]["status"], "unknown")
        self.git(self.path, "switch", "--detach")
        branch = self.repo["branch"]
        self.assertEqual(attention.branch_status(self.repo, time.monotonic() + 5)[branch], ("main", None))
        self.assertTrue(self.sample(duration=0)["unknown"])

    def test_observes_committed_wal_and_database_contention(self) -> None:
        with sqlite3.connect(self.board.path) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            self.board.post("worker", "Visible in WAL", to="owner", kind="question")
            self.assertTrue(Path(str(self.board.path) + "-wal").exists())
            self.assertEqual(len(self.sample()["attention"]), 1)
        writer.close()
        self.assertFalse(Path(str(self.board.path) + "-wal").exists())
        self.assertEqual(len(self.sample()["attention"]), 1)

        with sqlite3.connect(self.board.path) as writer:
            writer.execute("PRAGMA journal_mode=DELETE")
            writer.execute("BEGIN EXCLUSIVE")
            result = self.sample()
            self.assertIn("Board busy", " ".join(result["unknown"]))
            self.assertEqual(len(result["attention"]), 1)
        writer.close()

    def test_branch_check_overlaps_next_project_board_read(self) -> None:
        later = dict(self.project, uuid="later", repos=[])
        rendezvous = threading.Barrier(2)
        head = attention._head
        board = attention._board

        def read_head(repo: dict, entry: dict, deadline: float) -> str | None:
            rendezvous.wait(timeout=3)
            return head(repo, entry, deadline)

        def read_board(manager: Manager, project: dict, deadline: float, result: dict) -> None:
            if project is later:
                rendezvous.wait(timeout=3)
            else:
                board(manager, project, deadline, result)

        with patch.object(attention, "_head", read_head), patch.object(attention, "_board", read_board):
            results = attention.scan(self.manager, [self.project, later], time.monotonic() + 5)
        self.assertEqual(results[self.project["uuid"]]["reviews"][0]["status"], "no qualifying review")

    def test_parallel_branch_checks_preserve_order_and_deadline(self) -> None:
        self.repo["members"] = [dict(self.repo, branch=f"other-{i}") for i in range(3)]
        barrier = threading.Barrier(4)
        head = attention._head
        deadlines = set()

        def together(repo: dict, entry: dict, deadline: float) -> str | None:
            deadlines.add(deadline)
            barrier.wait(timeout=3)
            return head(repo, entry, deadline)

        with patch.object(attention, "_head", together):
            rows = self.sample()["reviews"]
        self.assertEqual(len(deadlines), 1)
        self.assertEqual([row["branch"] for row in rows], [self.repo["branch"], "other-0", "other-1", "other-2"])
        self.assertEqual([row["status"] for row in rows], ["no qualifying review", "unknown", "unknown", "unknown"])

    def test_native_child_needs_rebase_and_expected_base_stays_visible(self) -> None:
        root = self.repo["branch"]
        child = root + "--child"
        child_path = self.root / "child"
        self.commit(self.path, "Parent")
        self.git(self.source, "worktree", "add", "-b", child, str(child_path), root)
        self.commit(child_path, "Child")
        self.repo.update(stack_root=root, stacks=[{"root": root}], members=[
            {**self.repo, "path": str(child_path), "branch": child, "stack_root": root},
        ])
        catalog = Path(self.repo["common_dir"]) / "gh-stack"
        catalog.write_text(json.dumps({"stacks": [{
            "trunk": {"branch": "main"}, "branches": [{"branch": root}, {"branch": child}],
        }]}))
        self.assertEqual(attention.branch_status(self.repo, time.monotonic() + 5)[child],
                         (root, self.git(child_path, "rev-parse", "HEAD")))
        self.commit(self.path, "Parent advances")
        result = self.sample()
        self.assertIn(f"Rebase needed · alpha/{child}", result["attention"])
        self.assertEqual(result["reviews"][-1]["status"], "unknown")

    def test_partial_history_never_reports_superseded_failure_or_drift(self):
        self.review("older", status="failed")
        self.review("recent", project=None)
        with patch.object(attention, "_RUN_SCAN_LIMIT", 1):
            for _ in range(2):
                sample = self.sample()
                self.assertFalse(sample["attention"])
                self.assertEqual(sample["reviews"][0]["status"], "unknown")
        self.assertEqual(self.sample()["reviews"][0]["status"], "same committed snapshot")
        self.assertTrue(self.sample({**self.project, "blackboard": {"generation": []}})["unknown"])

    def test_alias_of_review_base_and_missing_board_directory(self):
        self.review("shortref", base_ref=self.repo["base_ref"].removeprefix("refs/remotes/"))
        project = {**self.project, "blackboard": {**self.project["blackboard"]}}
        del project["blackboard"]["directory"]
        sample = self.sample(project)
        self.assertIn("Board unavailable", " ".join(sample["unknown"]))
        self.assertEqual(sample["reviews"][0]["status"], "same committed snapshot")

    def test_legacy_symbolic_base_uses_its_target_for_freshness(self) -> None:
        self.git(self.path, "symbolic-ref", "refs/remotes/origin/HEAD", self.repo["base_ref"])
        self.review("symbolic", base_ref="refs/remotes/origin/HEAD")
        self.assertEqual(self.sample()["reviews"][0]["status"], "same committed snapshot")

    def test_board_prioritizes_human_questions_within_body_limit(self):
        self.board.post("worker", "Earlier", to="owner", kind="question")
        self.board.post("worker", "Decision", to="human", kind="question")
        result = self.board.agents(question_limit=1)
        self.assertEqual([q["body"] for q in result["questions"]], ["Decision"])
        self.assertTrue(result["more_questions"])

    def test_subdirectory_review_uses_recorded_diff_root(self):
        self.review("partial", cwd=str(self.path / "subdirectory"))
        self.assertEqual(self.sample()["reviews"][0]["status"], "no qualifying review")

        self.review("whole", cwd=str(self.path / "subdirectory"), diff_root=str(self.path))
        self.assertEqual(self.sample()["reviews"][0]["status"], "same committed snapshot")

    def test_review_readme_and_cleanup_of_removed_stack(self):
        self.review("general")
        (self.directory / "reviews" / "README.md").write_text("Review history")
        self.assertEqual(self.sample()["reviews"][0]["status"], "same committed snapshot")
        root = self.repo["branch"]
        self.repo.update(stacks=[{"root": root}], stack_root=root)
        self.assertIn("Base unavailable", " ".join(self.sample()["attention"]))
        self.assertFalse(self.sample({**self.project, "state": "cleaning"})["attention"])
        self.repo["stacks"] = None
        self.assertIn("Invalid branch data", " ".join(self.sample()["unknown"]))
