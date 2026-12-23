import json
from pathlib import Path
import subprocess
import unittest

from baton import review_delta
from baton.errors import ProjectError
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
        run = self.review("general", focus="security", base_ref="origin/main", resolved_base_ref=self.repo["base_ref"])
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
        (self.tmp / "peer-review.ignored.temporary").mkdir()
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

    def test_legacy_comparison_marks_object_policy_unverified(self) -> None:
        self.commit(self.path, "Reviewed")
        run = self.review("legacy")
        legacy = json.loads(self.delta(run, "--json").stdout)
        self.assertFalse(legacy["original_objects_verified"])
        self.assertIn("recorded IDs only", legacy["reason"])
        self.assertIn("recorded IDs only", self.delta(run, "--patch").stderr)
        new = self.review("new", object_policy="original")
        self.assertTrue(json.loads(self.delta(new, "--json").stdout)["original_objects_verified"])

    def test_local_binary_override_cannot_hide_text(self) -> None:
        self.commit(self.path, "Reviewed")
        run = self.review("driver")
        (self.path / ".gitattributes").write_text("file diff=example\n")
        (self.path / "file").write_text("text\n")
        self.git(self.path, "add", "file", ".gitattributes")
        self.git(self.path, "commit", "-m", "Driver")
        self.assertIn("+text", self.delta(run, "--patch").stdout)
        self.git(self.path, "config", "core.bigFileThreshold", "1")
        self.git(self.path, "config", "diff.example.binary", "true")
        self.assertIn("+text", self.delta(run, "--patch").stdout)
        self.assertEqual(json.loads(self.delta(run, "--json").stdout)["additions"], 2)
        (self.path / "file").write_bytes(b"\x00binary")
        self.git(self.path, "commit", "-am", "Binary")
        self.git(self.path, "config", "diff.example.binary", "false")
        files = json.loads(self.delta(run, "--json").stdout)["files"]
        self.assertIsNone(next(f for f in files if f["path"] == "file")["additions"])

        self.git(self.path, "config", "diff.x=y.binary", "true")
        self.assertIn("local diff drivers", self.delta(run, "--patch", ok=False).stderr)

    def test_tag_object_as_current_base_fails_closed(self) -> None:
        self.commit(self.path, "Reviewed")
        run = self.review("tip")
        self.git(self.path, "tag", "-a", "tagged", "-m", "Tag", run["base_sha"])
        self.git(self.path, "update-ref", self.repo["base_ref"], "refs/tags/tagged")
        result = self.delta(run, "--json", ok=False)
        self.assertEqual(json.loads(result.stdout)["status"], "unknown")
        self.assertEqual(self.delta(run, "--patch", ok=False).stdout, "")

    def test_attributes_come_from_the_compared_commit(self) -> None:
        self.commit(self.path, "Reviewed")
        run = self.review("attrs")
        (self.path / "file").write_text("new line\n")
        self.git(self.path, "add", "file")
        self.git(self.path, "commit", "-m", "Text")
        (self.path / ".gitattributes").write_text("file -diff\n")
        self.git(self.path, "config", "core.attributesFile", str(self.path / ".gitattributes"))
        for staged in (False, True):
            if staged:
                self.git(self.path, "add", ".gitattributes")
            self.assertEqual(json.loads(self.delta(run, "--json").stdout)["additions"], 1)
            self.assertIn("+new line", self.delta(run, "--patch").stdout)
        info = Path(self.repo["common_dir"]) / "info" / "attributes"
        info.write_text("file -diff\n")
        self.assertIn("attributes", self.delta(run, "--patch", ok=False).stderr)
        identical = self.review("same")
        self.assertEqual(self.delta(identical, "--patch").stdout, "")
        self.assertEqual(json.loads(self.delta(identical, "--json").stdout)["commits"], 0)

    def test_ambiguous_history_or_unresolved_alias_never_gets_a_match(self) -> None:
        self.commit(self.path, "Reviewed")
        old = self.review("old", base_ref="origin/main")
        self.assertEqual(json.loads(self.delta(old, "--json", ok=False).stdout)["status"], "unknown")
        run = self.review("alias", base_ref="refs/remotes/origin/HEAD", resolved_base_ref=self.repo["base_ref"])
        self.assertEqual(json.loads(self.delta(run, "--json").stdout)["status"], "unchanged")
        missing = self.review("missingalias", base_ref="origin/unresolvable")
        self.assertEqual(json.loads(self.delta(missing, "--json", ok=False).stdout)["status"], "unknown")
        self.git(self.path, "replace", run["head_sha"], run["base_sha"])
        self.assertIn("replacement", self.delta(run, ok=False).stderr)

    def test_grafts_cannot_fabricate_descendants(self) -> None:
        self.commit(self.path, "Reviewed")
        run = self.review("graft")
        self.git(self.path, "commit", "--amend", "--allow-empty", "-m", "Rewritten")
        head = self.git(self.path, "rev-parse", "HEAD")
        grafts = Path(self.repo["common_dir"]) / "info" / "grafts"
        grafts.write_text(f"{head} {run['head_sha']}\n")
        self.assertEqual(self.git(self.path, "merge-base", head, run["head_sha"]), run["head_sha"])
        self.assertEqual(json.loads(self.delta(run, "--json").stdout)["status"], "diverged")
        self.assertFalse(self.delta(run, "--patch", ok=False).stdout)

    def test_stack_child_must_contain_the_pinned_parent(self) -> None:
        root = self.repo["branch"]
        child = root + "--child"
        path = self.root / "child"
        self.commit(self.path, "Parent")
        tip = self.git(self.path, "rev-parse", "HEAD")
        self.git(self.source, "worktree", "add", "-b", child, str(path), root)
        self.commit(path, "Child")
        self.repo.update(stack_root=root, stacks=[{"root": root}], members=[
            {**self.repo, "path": str(path), "branch": child, "stack_root": root},
        ])
        catalog = Path(self.repo["common_dir"]) / "gh-stack"
        catalog.write_text(json.dumps({"stacks": [{
            "trunk": {"branch": "main"}, "branches": [{"branch": root}, {"branch": child}],
        }]}))
        run = self.review("stack", repository=str(path), branch=child, diff_root=str(path),
                          base_ref="refs/heads/" + root, base_sha=tip, merge_base=tip,
                          head_sha=self.git(path, "rev-parse", "HEAD"))
        self.assertEqual(review_delta.compare(self.project, run["id"])["status"], "unchanged")
        self.commit(self.path, "Parent advances without changing merge base")
        with self.assertRaisesRegex(ProjectError, "predecessor"):
            review_delta.compare(self.project, run["id"])

    def test_raw_path_bytes_are_distinct_from_a_literal_escape(self) -> None:
        self.commit(self.path, "Reviewed")
        run = self.review("bytes")
        blob = self.git(self.path, "rev-parse", "HEAD:README.md")
        for name in (b"raw-\xff", br"raw-\xff"):
            subprocess.run(["git", "update-index", "--add", "--cacheinfo", b"100644," + blob.encode() + b"," + name],
                           cwd=self.path, check=True)
        self.git(self.path, "commit", "-m", "Raw names")
        files = json.loads(self.delta(run, "--json").stdout)["files"]
        self.assertEqual({file["path"] for file in files}, {None, r"raw-\xff"})
        self.assertIn(b"raw-\xff".hex(), [file.get("path_hex") for file in files])
        text = self.delta(run).stdout
        self.assertIn(r"raw-\xff", text)
        self.assertIn(r"raw-\\xff", text)
