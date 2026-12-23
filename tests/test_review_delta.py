import json
import unittest

import test_attention as fixtures


class ReviewDeltaTest(unittest.TestCase):
    setUp = fixtures.AttentionTest.setUp
    cli = fixtures.AttentionTest.cli
    git = fixtures.AttentionTest.git
    make_repo = fixtures.AttentionTest.make_repo
    create = fixtures.AttentionTest.create
    run_command = fixtures.AttentionTest.run_command
    commit = fixtures.AttentionTest.commit

    def review(self, suffix: str, **fields: object) -> dict:
        fields.setdefault("base_sha", self.git(self.path, "rev-parse", self.repo["base_ref"]))
        return fixtures.AttentionTest.review(self, suffix, **fields)

    def delta(self, run: dict, *args: str, ok: bool = True):
        return self.cli("review", "delta", run["id"], *args, cwd=self.path, ok=ok)

    def test_committed_changes_and_independent_base_advance(self) -> None:
        self.commit(self.path, "Reviewed")
        run = self.review("general")
        initial = json.loads(self.delta(run, "--json").stdout)
        self.assertEqual((initial["status"], initial["commits"], initial["files"]), ("unchanged", 0, []))
        self.commit(self.source, "Independent change")
        self.git(self.path, "update-ref", self.repo["base_ref"], self.git(self.source, "rev-parse", "HEAD"))
        self.assertEqual(json.loads(self.delta(run, "--json").stdout)["status"], "unchanged")
        (self.path / "README.md").write_text("line one\nline two\n")
        self.git(self.path, "mv", "README.md", "new.txt")
        self.git(self.path, "add", "new.txt")
        self.git(self.path, "commit", "-m", "Replace")
        self.git(self.path, "mv", "new.txt", "final.txt")
        self.git(self.path, "commit", "-m", "Rename")
        (self.path / "final.txt").write_text("uncommitted change\n")
        result = json.loads(self.cli("review", "delta", run["id"], "--selector", "example", "--json").stdout)
        self.assertEqual(result["status"], "advanced")
        self.assertEqual((result["reviewed"], result["head"]), (run["head_sha"], self.git(self.path, "rev-parse", "HEAD")))
        self.assertEqual((result["commits"], result["additions"], result["deletions"]), (2, 2, 1))
        self.assertEqual({f["path"] for f in result["files"]}, {"README.md", "final.txt"})
        self.assertEqual(result["coverage"], "1 of 2")
        patch = self.delta(run, "--patch").stdout
        self.assertIn("+line two", patch)
        self.assertNotIn("uncommitted", patch)
        self.assertNotIn("+line two", self.delta(run).stdout)

    def test_base_or_history_changes_suppress_incremental_patch(self) -> None:
        self.commit(self.path, "First")
        first = self.git(self.path, "rev-parse", "HEAD")
        self.commit(self.path, "Reviewed")
        run = self.review("history")
        for revision in (first, run["merge_base"]):
            self.git(self.path, "update-ref", self.repo["base_ref"], revision)
            if revision == run["merge_base"]:
                self.git(self.path, "commit", "--amend", "--allow-empty", "-m", "Rewritten")
            result = json.loads(self.delta(run, "--json").stdout)
            self.assertEqual(result["status"], "diverged")
            for field in ("commits", "files", "additions", "deletions"):
                self.assertIsNone(result[field])
            self.assertFalse(self.delta(run, "--patch", ok=False).stdout)

    def test_rename_binary_and_control_characters(self) -> None:
        self.commit(self.path, "Reviewed")
        run = self.review("general", focus="security", base_ref="origin/main")
        new = "with\ttab\nand\033escape.txt"
        self.git(self.path, "mv", "README.md", new)
        (self.path / "binary").write_bytes(b"\x00\xff")
        self.git(self.path, "add", "binary")
        self.git(self.path, "commit", "-m", "Rename and add binary")
        result = json.loads(self.delta(run, "--json").stdout)
        files = {f["path"]: f for f in result["files"]}
        self.assertEqual(files[new]["old_path"], "README.md")
        self.assertIsNone(files["binary"]["additions"])
        self.assertEqual(result["focus"], "security")
        text = self.delta(run).stdout
        self.assertIn("binary", text)
        self.assertIn(r"with\ttab\nand\x1bescape.txt", text)
        self.assertNotIn("\033", text)

    def test_unusable_reviews_and_unverified_checkout_fail_closed(self) -> None:
        self.commit(self.path, "Reviewed")
        self.git(self.path, "tag", "-a", "annotated", "-m", "Tag")
        for suffix, extra in (
            ("tag", {"head_sha": self.git(self.path, "rev-parse", "annotated")}),
            ("failed", {"status": "failed"}), ("unreviewed", {"reviewers": [{"status": "failed"}]}),
            ("foreign", {"project": {"uuid": "a" * 32}}), ("limited", {"diff_root": str(self.path / "subdir")}),
            ("nobase", {"base_sha": None}), ("unrelated", {"branch": "other"}),
            ("missing", {"head_sha": "d" * 40}), ("malformed", {"head_sha": "--help"}),
            ("contradiction", {"merge_base": self.git(self.path, "rev-parse", "HEAD")}),
            ("plan", {"kind": "plan"}),
        ):
            with self.subTest(suffix=suffix):
                bad = self.review(suffix, **extra)
                error = self.delta(bad, "--patch", ok=False)
                self.assertEqual(error.stdout, "")
                self.assertNotIn("Traceback", error.stderr)
        valid = self.review("valid")
        self.assertFalse(self.delta({"id": "../" + valid["id"]}, ok=False).stdout)
        self.git(self.path, "switch", "--detach")
        self.assertFalse(self.delta(valid, ok=False).stdout)

    def test_saved_record_cannot_be_bypassed_by_temporary_copy(self) -> None:
        self.commit(self.path, "Reviewed")
        run = self.review("temporary", saved=False)
        self.assertEqual(json.loads(self.delta(run, "--json").stdout)["status"], "unchanged")
        (self.directory / "reviews" / run["id"]).mkdir(parents=True)
        self.assertIn("incomplete", self.delta(run, ok=False).stderr)
        self.review("temporary", project={"uuid": "f" * 32})
        self.assertFalse(self.delta(run, ok=False).stdout)

    def test_no_external_driver_or_partial_patch_on_overflow(self) -> None:
        self.commit(self.path, "Reviewed")
        run = self.review("general")
        trap = self.root / "trap"
        trap.write_text('#!/bin/sh\ntouch "' + str(self.root / "called") + '"\nexit 1\n')
        trap.chmod(0o755)
        self.git(self.path, "config", "diff.external", str(trap))
        self.git(self.path, "config", "diff.special.textconv", str(trap))
        (self.path / ".gitattributes").write_text("large diff=special\n")
        (self.path / "large").write_text("line\n" * 850000)
        self.git(self.path, "add", ".gitattributes", "large")
        self.git(self.path, "commit", "-m", "Oversized patch")
        self.assertEqual(json.loads(self.delta(run, "--json").stdout)["additions"], 850001)
        result = self.delta(run, "--patch", ok=False)
        self.assertEqual(result.stdout, "")
        self.assertIn("limit", result.stderr)
        self.assertFalse((self.root / "called").exists())
