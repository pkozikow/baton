import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
import unittest

from baton.errors import ProjectError
from baton.gitutil import file_lock
from baton.web import prs
from baton.pr_cursor import CursorFile, InvalidCursor, decode_cursor, encode_cursor
from baton.pr_monitor import Pull, Tracker, fingerprint, Unavailable
from baton.pr_observation import _dependency_stale, _file_paths, _overlap, _reviews
from baton.pr_policy import check_results, effective_policy
import test_pr_monitor as pulls
import test_project_manager as projects
import test_watch as watch_fixtures

BASE = "2" * 40
APP = 17
RULE = {"type": "required_status_checks", "parameters": {
    "required_status_checks": [{"context": "build", "integration_id": APP}],
    "strict_required_status_checks_policy": False,
}}
CLASSIC = {"required_status_checks": {"strict": False, "contexts": ["test"],
                                      "checks": [{"context": "test", "app_id": None}]}}


def _run_check(head, outcome="SUCCESS", *, name="build", app=APP, run_id="run-1"):
    return dict(__typename="CheckRun", id=run_id, name=name,
                status="QUEUED" if outcome is None else "COMPLETED", conclusion=outcome,
                checkSuite=dict(app=dict(databaseId=app), commit=dict(oid=head)))


def _page(nodes=(), *, more=False):
    return {"nodes": list(nodes), "pageInfo": {"hasNextPage": more, "hasPreviousPage": False}}


def _detail(pr, checks=(), reviews=(), threads=(), comments=(), **kwargs):
    result = pulls.detail(pr, checks=checks)
    result.update(isDraft=False, changedFiles=1, reviews=_page(reviews), comments=_page(comments),
                  reviewThreads=_page(threads), potentialMergeCommit=None)
    result.update(kwargs)
    return result


class PolicyTest(unittest.TestCase):
    def test_union_app_binding_missing_and_complete(self):
        policy = effective_policy(CLASSIC, [RULE])
        pr = pulls.pull()
        head = pr["headRefOid"]
        wrong = _run_check(head, app=APP + 1, run_id="wrong")
        right = _run_check(head)
        test = _run_check(head, name="test", run_id="test")
        check, _ = check_results(_detail(pr, [wrong, test]), head, BASE, policy)
        self.assertEqual(check["state"], "pending")
        self.assertIsNotNone(check["revision"])
        result, complete = check_results(_detail(pr, [wrong, right, test]), head, BASE, policy)
        self.assertTrue(complete)
        self.assertEqual(result["state"], "passed")
        self.assertIsNotNone(result["revision"])
        rerun, _ = check_results(_detail(pr, [_run_check(head, run_id="rerun"), test]), head, BASE, policy)
        self.assertNotEqual(rerun["revision"], result["revision"])

    def test_explicit_empty_ambiguous_truncated_and_unverified_head(self):
        pr = pulls.pull()
        head = pr["headRefOid"]
        optional = _run_check(head, "FAILURE")
        result, _ = check_results(_detail(pr, [optional]), head, BASE, effective_policy({}, []))
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["optional_failures"][0]["outcome"], "FAILURE")
        policy = effective_policy({}, [RULE])
        other = _run_check(head, run_id="interesting")
        result, complete = check_results(_detail(pr, [optional, other]), head, BASE, policy)
        self.assertEqual(result["state"], "unknown")
        self.assertFalse(complete)
        truncated = pulls.detail(pr, checks=[other], more=True, potentialMergeCommit=None)
        self.assertEqual(check_results(truncated, head, BASE, policy)[0]["state"], "unknown")
        self.assertEqual(check_results(truncated, head, BASE, None)[0]["state"], "unknown")
        with self.assertRaises(Unavailable):
            check_results(pulls.detail(pr, sha=pulls.NEW_HEAD), head, BASE, policy)
        with self.assertRaises(Unavailable):
            effective_policy({"required_status_checks": {"contexts": ["build"]}}, [])

    def test_optional_ci_only_gates_bases_without_required_checks(self):
        pr = pulls.pull()
        head = pr["headRefOid"]
        build = _run_check(head)
        lint = _run_check(head, "FAILURE", name="lint", run_id="lint")
        protected = effective_policy({}, [RULE])
        unprotected = effective_policy({}, [])
        passed, complete = check_results(_detail(pr, [build, lint]), head, BASE, protected)
        self.assertTrue(complete)
        self.assertEqual(passed["state"], "passed")
        self.assertEqual(passed["optional_failures"], [{"context": "lint", "app_id": APP, "outcome": "FAILURE"}])
        baseline, _ = check_results(_detail(pr, [build]), head, BASE, protected)
        self.assertEqual(passed["revision"], baseline["revision"])
        failed, _ = check_results(_detail(pr, [_run_check(head, "FAILURE")]), head, BASE, protected,
                                  frozenset({"build"}))
        self.assertEqual(failed["state"], "failed")

        for outcome, state in ((None, "pending"), ("FAILURE", "failed"), ("ERROR", "failed"),
                               ("TIMED_OUT", "failed"), ("CANCELLED", "not_required"), ("SKIPPED", "not_required")):
            with self.subTest(outcome=outcome):
                node = _detail(pr, [_run_check(head, outcome)])
                result, _ = check_results(node, head, BASE, unprotected, frozenset({"Build"}))
                advisory, _ = check_results(node, head, BASE, unprotected, frozenset({"build"}))
                self.assertEqual(result["state"], state)
                self.assertEqual(advisory["state"], "not_required")
                self.assertEqual(advisory["optional_failures"], result["optional_failures"])

        first = _detail(pr, [build])
        rerun = _detail(pr, [_run_check(head, run_id="retry")])
        for names in (frozenset(), frozenset({"build"})):
            first_rev = check_results(first, head, BASE, unprotected, names)[0]["revision"]
            rerun_rev = check_results(rerun, head, BASE, unprotected, names)[0]["revision"]
            self.assertEqual(first_rev == rerun_rev, bool(names))

    def test_attribution_approval_uses_effective_github_review_decision(self):
        pr = pulls.pull()
        head = pr["headRefOid"]
        parameters = {"required_approving_review_count": 0, "require_extra_approval_for_unattributed_changes": True}
        rule = {"type": "pull_request", "parameters": parameters}
        policy = effective_policy({}, [rule])
        node = _detail(pr, reviewDecision=None)
        self.assertTrue(_reviews(node, head, [], policy)[0]["satisfied"])

        parameters["required_approving_review_count"] = 1
        policy = effective_policy({}, [rule])
        approval = dict(id="approve", state="APPROVED", author=dict(login="reviewer", __typename="User"),
                        submittedAt="2026-01-20T01:00:00Z")
        for decision, expected in ((None, None), ("REVIEW_REQUIRED", False), ("APPROVED", True)):
            with self.subTest(decision=decision):
                node = _detail(pr, reviews=[approval], reviewDecision=decision)
                self.assertIs(_reviews(node, head, [], policy)[0]["satisfied"], expected)
        self.assertFalse(_reviews(_detail(pr, reviewDecision="APPROVED"), head, [], policy)[0]["satisfied"])

    def test_test_merge_checks_take_precedence_and_require_current_parents(self):
        pr = pulls.pull()
        head = pr["headRefOid"]
        merge = "4" * 40
        policy = effective_policy({}, [RULE])
        parents = _page([{"oid": BASE}, {"oid": head}])
        node = _detail(pr, [_run_check(head)], potentialMergeCommit={
            "oid": merge, "parents": parents, "statusCheckRollup": None,
        })
        head_checks, _ = check_results(node, head, BASE, policy)
        self.assertEqual(head_checks["state"], "passed")

        alternate = node["potentialMergeCommit"]
        alternate["statusCheckRollup"] = {"contexts": _page([_run_check(merge, "FAILURE")])}
        failed, _ = check_results(node, head, BASE, policy)
        self.assertEqual(failed["state"], "failed")
        self.assertNotEqual(failed["revision"], head_checks["revision"])

        alternate["statusCheckRollup"]["contexts"] = _page([_run_check(merge)])
        passing, _ = check_results(node, head, BASE, policy)
        self.assertEqual(passing["state"], "passed")
        self.assertNotEqual(passing["revision"], head_checks["revision"])

        alternate["statusCheckRollup"]["contexts"] = _page(more=True)
        incomplete, complete = check_results(node, head, BASE, policy)
        self.assertEqual(incomplete["state"], "unknown")
        self.assertIsNone(incomplete["revision"])
        self.assertFalse(complete)

        alternate["parents"] = _page([{"oid": "5" * 40}, {"oid": head}])
        with self.assertRaisesRegex(Unavailable, "current base and head"):
            check_results(node, head, BASE, policy)

    def test_bot_reviews_bind_to_verified_head_and_not_dismissed(self):
        pr = pulls.pull()
        head = pr["headRefOid"]
        bot = dict(id="bot-old", author=dict(login="Checker", __typename="Bot"), state="COMMENTED",
                   submittedAt="2026-01-20T01:00:00Z", commit=dict(oid=pulls.NEW_HEAD))
        dismissed = dict(bot, id="bot-dismissed", state="DISMISSED", commit=dict(oid=head))
        active = dict(bot, id="bot-active", commit=dict(oid=head))
        human = dict(active, author=dict(login="Checker", __typename="User"))
        self.assertFalse(_reviews(_detail(pr, reviews=[human]), head, ["checker"],
                                  effective_policy({}, []))[1]["satisfied"])
        for reviews, expected in (([bot, dismissed], False), ([bot, active], True), ([bot, human], False)):
            with self.subTest(reviews=reviews):
                _, result, _, _ = _reviews(_detail(pr, reviews=reviews), head,
                                           ["checker[bot]"], effective_policy({}, []))
                self.assertEqual(result["satisfied"], expected)

    def test_overlap_carries_through_disjoint_change_and_clears_on_incorporation(self):
        pr_paths = (_file_paths([dict(filename="renamed", previous_filename="old", status="renamed")]), 1)
        new_base = "3" * 40
        row, outstanding = _overlap(pr_paths, 1, (BASE, {"old"}), new_base, None, None, None)
        self.assertEqual(row["paths"], ["old"])
        self.assertEqual(row["state"], "overlap")
        self.assertTrue(row["history_uncertain"])
        later = "4" * 40
        row, outstanding = _overlap(pr_paths, 1, (BASE, {"unrelated"}), later,
                                    new_base, outstanding, (new_base, {"unrelated"}))
        self.assertEqual(row["state"], "overlap")
        row, outstanding = _overlap(pr_paths, 1, (later, set()), later, later, outstanding, None)
        self.assertEqual(row["state"], "clear")
        self.assertIsNone(outstanding)
        first, _ = _overlap(pr_paths, 1, (BASE, {"elsewhere"}), new_base, None, None, None)
        second, _ = _overlap(pr_paths, 1, (BASE, {"elsewhere"}), new_base, new_base, None, None,
                             first["history_uncertain"])
        self.assertEqual(first["state"], "unknown")
        self.assertEqual(second["state"], "unknown")

    def test_detailed_discovery_prefers_an_open_replacement_at_the_local_tip(self):
        tracker = Tracker()
        tracker._pull = Pull("old", 5, "OPEN", pulls.HEAD, "main")
        closed = Pull("old", 5, "CLOSED", pulls.HEAD, "main")
        replacement = Pull("new", 6, "OPEN", pulls.NEW_HEAD, "main")
        chosen = tracker._select([closed, replacement], [replacement], True,
                                 dict(tip=pulls.NEW_HEAD, base="main"), [], allow_wrong_base=True)
        self.assertEqual(chosen, replacement)

    def test_cursor_only_accepts_comparison_history(self):
        now = time.time()
        cursor = dict(version=1, uuid="a" * 32, filters=[None, None], time=now, offset=2,
                      selection=fingerprint("scope"), cooldown=0, rows={})
        self.assertEqual(decode_cursor(encode_cursor(cursor, 4)), cursor)
        self.assertIsNone(encode_cursor(cursor, 101))
        for value in (dict(cursor, stable=True), dict(cursor, offset=100),
                      dict(cursor, time=now + 300), dict(cursor, version=True)):
            with self.assertRaises(InvalidCursor):
                decode_cursor(encode_cursor(value, 4))


    def test_cursor_file_retains_large_state_and_rejects_unsafe_updates(self):
        with TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            path = parent / "pr-cursor.json"
            now = time.time()
            activity = {fingerprint(i): "2026-01-20T01:00:00Z" for i in range(100)}
            rows = {fingerprint(i): dict(identity=fingerprint(i), values={}, activity={
                kind: activity for kind in ("review", "issue_comment", "inline_comment")
            }, overlap_base=None, overlap_observed_base=None, overlap_history_uncertain=False,
                stable_event=None, observed=now) for i in range(4)}
            cursor = dict(version=1, uuid="a" * 32, filters=[None, None], time=now, offset=2,
                          selection=fingerprint("scope"), cooldown=0, rows=rows)
            self.assertIsNone(encode_cursor(cursor, 4))
            with CursorFile(str(path)).locked() as fresh:
                self.assertIsNone(fresh.retained)
                fresh.save(cursor)
            self.assertGreater(path.stat().st_size, 64 * 1024)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

            updated = dict(cursor, offset=3)
            with CursorFile(str(path)).locked() as stale:
                self.assertEqual(stale.retained, cursor)
                path.write_text(json.dumps(updated))
                with self.assertRaises(InvalidCursor):
                    stale.save(cursor)

            symlink, hardlink = parent / "symlink", parent / "hardlink"
            symlink.symlink_to(path)
            os.link(path, hardlink)
            for unsafe in (symlink, hardlink):
                with self.assertRaises(InvalidCursor), CursorFile(str(unsafe)).locked():
                    self.fail("Unsafe cursor was opened")
            hardlink.unlink()
            path.chmod(0o644)
            with self.assertRaises(InvalidCursor), CursorFile(str(path)).locked():
                self.fail("Public cursor was opened")
            path.chmod(0o600)
            with CursorFile(str(path)).locked() as saved:
                self.assertEqual(saved.retained, updated)

    def test_private_wait_lock_never_truncates_a_hardlink(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "locks" / "pr-wait.lock"
            path.parent.mkdir()
            target = root / "private"
            target.write_text("unchanged")
            os.link(target, path)
            with self.assertRaisesRegex(ProjectError, "private regular"):
                with file_lock(path, "baton pr wait", private=True):
                    self.fail("accepted a linked lock")
            self.assertEqual(target.read_text(), "unchanged")

    def test_capped_output_terminates_the_writer(self):
        with TemporaryDirectory() as directory:
            with self.assertRaises(prs.ResponseTooLarge):
                prs._run([sys.executable, "-c", "import time; print('x' * 8192, flush=True); time.sleep(20)"],
                         Path(directory), 2, output_limit=256)


class PRCommandTest(unittest.TestCase):
    setUp = watch_fixtures.WatchTest.setUp
    run_command = watch_fixtures.WatchTest.run_command
    git = watch_fixtures.WatchTest.git
    cli = watch_fixtures.WatchTest.cli
    make_repo = watch_fixtures.WatchTest.make_repo
    checkout = watch_fixtures.WatchTest.checkout
    create = watch_fixtures.WatchTest.create
    ensure_slot = watch_fixtures.WatchTest.ensure_slot
    fake = watch_fixtures.WatchTest.fake
    respond = watch_fixtures.WatchTest.respond

    def _fixture(self, *, check=None, status="OPEN", denied=False, comments=(), predecessor_moved=False):
        self.env["BATON_ALLOW_UNTRUSTED_WRITES"] = "1"
        self.project = json.loads(self.record.read_text())
        fixtures = {}
        number = 4
        for entry in self.project["repos"]:
            source = str(Path(entry["source"]).resolve())
            fixture = {
                "pulls": {}, "nodes": {}, "comparisons": {}, "predecessor_moved": predecessor_moved,
                "protection": {"message": "Not Found" if denied else "Branch not protected"},
                "rules": [RULE],
                "files": [{"filename": "source.py", "status": "modified"}],
                "inline": [],
            }
            fixtures[source] = fixture
            parent = "main"
            base = self.git(Path(source), "rev-parse", entry["base_ref"])
            for member in [entry, *entry.get("members", [])]:
                number += 1
                tip = self.git(Path(member["path"]), "rev-parse", "HEAD")
                pr = pulls.pull(id=f"PR-{number}", number=number, headRefName=member["branch"], headRefOid=tip,
                                state=status, baseRefName=parent, baseRefOid=base, baseRef={"target": {"oid": base}})
                node = _detail(pr, checks=[] if check is None else [_run_check(tip, check)], comments=comments)
                fixture["pulls"][member["branch"]] = pr
                fixture["nodes"][pr["id"]] = node
                fixture["comparisons"][f"{tip}...{base}"] = {
                    "base_commit": {"sha": tip}, "merge_base_commit": {"sha": base},
                    "commits": [], "files": [], "total_commits": 0,
                }
                parent, base = member["branch"], tip
        (self.root / "remote").write_text(json.dumps(fixtures))
        self.fake("gh", f"""exec {shlex.quote(sys.executable)} '{self.root}/remote.py' "$@" """)
        (self.root / "remote.py").write_text(rf"""
from pathlib import Path
import json
import re
import subprocess
import sys
import time
root = Path({str(self.root)!r})
fixture = json.loads((root / "remote").read_text())[str(Path.cwd().resolve())]
cmd = " ".join(sys.argv[1:])
match = next(kind for kind, fragment in (
    ("discovery", "DiscoverPullRequests"), ("predecessors", "DiscoverStackPredecessors"),
    ("detail", "ObserveDetailedPullRequest"),
    ("protect", "/protection"), ("rules", "/rules/branches/"), ("files", "/files?"),
    ("inline", "/comments?"), ("compare", "/compare/"), ("recheck", "RecheckPullRequestPredecessors"))
    if fragment in cmd)
with (root / "calls").open("a") as handle:
    print("protection" if match == "protect" else match, file=handle)
if match == "discovery":
    if fixture.get("discovery_delay"):
        time.sleep(fixture["discovery_delay"])
    branch = next(arg.partition("=")[2] for arg in sys.argv[1:] if arg.startswith("branch="))
    data = {{"data": {{"repository": {{"nameWithOwner": {pulls.REPOSITORY!r}, "pullRequests":
             {{"pageInfo": {{"hasNextPage": False}}, "nodes": [fixture["pulls"][branch]]}}}}}}}}
elif match == "predecessors":
    branches = dict(arg.split("=", 1) for arg in sys.argv[1:] if re.match(r"branch\d+=", arg))
    repository = {{"nameWithOwner": {pulls.REPOSITORY!r}}}
    for key, branch in branches.items():
        repository[key] = {{"pageInfo": {{"hasNextPage": False}}, "nodes": [fixture["pulls"][branch]]}}
    data = {{"data": {{"repository": repository}}}}
elif match == "detail":
    if fixture.get("unrelated_bot_churn"):
        import os
        config = Path(os.environ["BATON_CONFIG_FILE"])
        saved = json.loads(config.read_text()) if config.exists() else {{}}
        unrelated = saved.get("review_bots", {{}}).get("unrelated/project")
        saved["review_bots"] = {{"unrelated/project": ["a-bot" if unrelated == ["b-bot"] else "b-bot"]}}
        pending = config.with_suffix(".new")
        pending.write_text(json.dumps(saved))
        pending.replace(config)
    if target := fixture.get("late_change_path"):
        counter = root / "late-change"
        count = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(count))
        if count == 2:
            subprocess.run(["git", "commit", "--allow-empty", "-qm", "Advance local tip"], cwd=target, check=True)
    identity = next(arg.partition("=")[2] for arg in sys.argv[1:] if arg.startswith("id="))
    data = {{"data": {{"node": fixture["nodes"][identity]}}}}
elif match == "recheck":
    if reordering := fixture.get("reorder_after_first_sweep"):
        counter = root / "late-reorder"
        count = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(count))
        if count == 2:
            Path(reordering["path"]).write_text(json.dumps(reordering["catalog"]))
    identities = json.loads(re.search(r"nodes\(ids: (\[.*?\])\)", cmd)[1])
    nodes = [dict(fixture["nodes"][identity]) for identity in identities]
    if fixture["predecessor_moved"]:
        for node in nodes:
            node["headRefOid"] = "e" * 40
    data = {{"data": {{"nodes": nodes}}}}
elif match == "compare":
    sha_range = cmd.split("/compare/", 1)[1].partition("?")[0]
    data = fixture["comparisons"][sha_range]
else:
    data = fixture["protection" if match == "protect" else match]
status = fixture.get("classic_status", 404) if match == "protect" else 200
if match == "rules" and fixture.get("rate_limited"):
    status = 429
    data = "PLAIN_RATE_LIMIT"
if "--include" in sys.argv[1:]:
    print(f"HTTP/2.0 {{status}}")
    print()
print("Retry later" if data == "PLAIN_RATE_LIMIT" else json.dumps(data))
raise SystemExit(0 if status == 200 else 1)
""")

    def _json_cli(self, *argv, code=0):
        result = self.cli("pr", *argv, "--json", ok=code == 0)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        return json.loads(result.stdout)

    def test_status_is_instantaneous_and_read_only(self):
        self._fixture(check="SUCCESS")
        before = self.record.read_bytes()
        result = self._json_cli("status", "--selector", "p3")
        self.assertEqual(result["reason"], "status")
        self.assertEqual(result["version"], 1)
        self.assertEqual(result["rows"][0]["checks"]["state"], "passed")
        self.assertFalse(result["rows"][0]["checks"]["stable"])
        self.assertEqual(self.record.read_bytes(), before)
        self.assertCountEqual(self.calls.read_text().splitlines(),
                              ["discovery", "detail", "protection", "rules", "files", "inline"])
        self.assertFalse((self.record.parent.parent.parent / "pr-wait-locks").exists())
        from_checkout = self.cli("pr", "status", "--json", cwd=Path(self.project["repos"][0]["path"]))
        self.assertEqual(json.loads(from_checkout.stdout)["rows"][0]["repo"], "alpha")
        text = self.cli("pr", "status", "--selector", "p3")
        self.assertIn("PR status", text.stdout)
        self.assertIn("https://github.com/baton/example/pull/5", text.stdout)

    def test_denied_policy_never_matches_green(self):
        self._fixture(check="SUCCESS", denied=True)
        result = self._json_cli("status", "--selector", "p3")
        self.assertTrue(result["partial"])
        self.assertEqual(result["rows"][0]["checks"]["state"], "unknown")
        self.assertIn("checks_unknown", result["rows"][0]["blockers"])
        result = self._json_cli("wait", "--selector", "p3", "--until", "green", "--timeout", "3", code=3)
        self.assertEqual(result["reason"], "timeout")

    def test_resume_detects_check_transition_and_activity_once(self):
        self._fixture()
        status = self._json_cli("status", "--selector", "p3")
        self.assertEqual(status["rows"][0]["checks"]["state"], "pending")
        self._fixture(check="FAILURE", comments=[pulls.COMMENT])
        matched = self._json_cli("wait", "--selector", "p3", "--since", status["cursor"], "--timeout", "2")
        self.assertEqual(matched["reason"], "matched")
        self.assertEqual({event["kind"] for event in matched["changes"]}, {"checks", "issue_comment"})
        timeout = self._json_cli("wait", "--selector", "p3", "--since", matched["cursor"],
                                 "--timeout", "1", code=3)
        self.assertEqual(timeout["changes"], [])

    def test_cursor_file_resumes_changes_after_status_refresh(self):
        self._fixture()
        cursor = self.root.resolve() / "pr-cursor.json"
        arguments = ("--selector", "p3", "--cursor-file", str(cursor))
        status = self._json_cli("status", *arguments)
        self.assertIsNone(status["cursor"])
        self.assertEqual(status["rows"][0]["checks"]["state"], "pending")
        self._fixture(check="FAILURE", comments=[pulls.COMMENT])
        refreshed = self._json_cli("status", *arguments)
        self.assertIsNone(refreshed["cursor"])
        self.assertEqual(refreshed["rows"][0]["checks"]["state"], "failed")
        before = cursor.read_bytes()
        filtered = self._json_cli("status", *arguments, "--repo", "alpha", code=2)
        self.assertEqual(filtered["reason"], "invalid_cursor")
        self.assertEqual(cursor.read_bytes(), before)

        matched = self._json_cli("wait", *arguments, "--timeout", "5")
        self.assertIsNone(matched["cursor"])
        self.assertEqual(matched["reason"], "matched")
        self.assertEqual({event["kind"] for event in matched["changes"]}, {"checks", "issue_comment"})
        self.assertNotEqual(cursor.read_bytes(), before)
        self.assertEqual(self._json_cli("wait", *arguments, "--timeout", "1", code=3)["changes"], [])

        unrelated = self.root / "unrelated"
        unrelated.write_text("keep this")
        unrelated.chmod(0o600)
        self.assertEqual(self._json_cli("status", "--selector", "p3", "--cursor-file", str(unrelated),
                                       code=2)["reason"], "invalid_cursor")
        self.assertEqual(unrelated.read_text(), "keep this")

    def test_cursor_file_diagnoses_empty_path_and_symlink_parent(self):
        empty = self._json_cli("status", "--selector", "p3", "--cursor-file", "", code=2)
        self.assertEqual(empty["reason"], "invalid_input")
        self.assertIn("nonempty path", empty["warnings"][0])
        root = self.root.resolve()
        real = root / "physical"
        real.mkdir()
        alias = root / "alias"
        alias.symlink_to(real, target_is_directory=True)
        result = self._json_cli("status", "--selector", "p3", "--cursor-file", str(alias / "cursor"), code=2)
        self.assertEqual(result["reason"], "invalid_cursor")
        for fragment in (str(alias), "symlink", "pwd -P"):
            self.assertIn(fragment, result["warnings"][0])
        self.assertFalse((real / "cursor").exists())

    def test_status_cannot_replace_a_waiters_cursor(self):
        self._fixture()
        root = self.root.resolve()
        file = root / "shared-cursor"
        shared = ("--selector", "p3", "--cursor-file", str(file))
        self._json_cli("status", *shared)
        before = file.read_bytes()
        wait_lock = self.record.parent.parent.parent / "pr-wait-locks" / f"pr-wait-{self.project['uuid']}.lock"
        process = subprocess.Popen([sys.executable, "-c",
            "import sys; from baton import pr_command; pr_command.INTERVAL=.2; "
            "raise SystemExit(pr_command.main(sys.argv[1:]))", "wait", *shared, "--timeout", "30", "--json"],
            cwd=projects.SCRIPT.parents[1], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            end = time.monotonic() + 8
            while time.monotonic() < end and not wait_lock.exists() and process.poll() is None:
                time.sleep(.02)
            self.assertTrue(wait_lock.exists())
            busy = self._json_cli("status", *shared, code=1)
            self.assertEqual(busy["reason"], "cursor_busy")
            self.assertEqual(file.read_bytes(), before)
            self._json_cli("status", "--selector", "p3", "--cursor-file", str(root / "other-cursor"))
            self._json_cli("status", "--selector", "p3")

            remote = root / "remote"
            data = json.loads(remote.read_text())
            repo, = data.values()
            node, = repo["nodes"].values()
            commit = node["commits"]["nodes"][0]["commit"]
            commit["statusCheckRollup"]["contexts"]["nodes"] = [_run_check(commit["oid"])]
            updated = remote.with_suffix(".new")
            updated.write_text(json.dumps(data))
            updated.replace(remote)

            stdout, stderr = process.communicate(timeout=12)
            self.assertEqual(process.returncode, 0, stdout + stderr)
            self.assertEqual(json.loads(stdout)["reason"], "matched")
            self.assertNotEqual(file.read_bytes(), before)
            self._json_cli("status", *shared)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()

    def test_advisory_checks_apply_to_status_and_wait(self):
        self._fixture(check="FAILURE")
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        repo, = data.values()
        repo["rules"] = []
        node, = repo["nodes"].values()
        commit = node["commits"]["nodes"][0]["commit"]
        rollup = commit["statusCheckRollup"]["contexts"]["nodes"]
        rollup.append(_run_check(commit["oid"], None, name="lint", run_id="lint"))
        fixture.write_text(json.dumps(data))
        args = ("--selector", "p3", "--advisory-check", "build", "--advisory-check", "lint")
        status = self._json_cli("status", *args)
        checks = status["rows"][0]["checks"]
        self.assertEqual(checks["state"], "not_required")
        self.assertEqual(checks["optional_failures"][0]["context"], "build")
        result = self.run_command([sys.executable, "-c",
            "import sys; from baton import pr_command; pr_command.INTERVAL=0; "
            "raise SystemExit(pr_command.main(sys.argv[1:]))",
            "wait", *args, "--until", "ready", "--timeout", "10", "--json"], projects.SCRIPT.parents[1])
        self.assertEqual(json.loads(result.stdout)["reason"], "matched")

        rollup[0]["conclusion"] = "ERROR"
        fixture.write_text(json.dumps(data))
        result = self._json_cli("wait", *args, "--since", status["cursor"], "--timeout", "5")
        self.assertEqual(result["rows"][0]["checks"]["revision"], checks["revision"])
        self.assertEqual([event["kind"] for event in result["changes"]], ["optional_failures"])

    def test_terminal_invalid_and_filtered_results(self):
        for state in ("MERGED", "CLOSED"):
            self._fixture(status=state)
            result = self._json_cli("wait", "--selector", "p3", "--until", "ready", "--timeout", "2", code=1)
            self.assertEqual(result["reason"], state.lower())
        result = self._json_cli("status", "--member", "other", code=2)
        self.assertEqual(result["reason"], "invalid_input")
        result = self._json_cli("wait", "--selector", "p3", "--since", "forged!", code=2)
        self.assertEqual(result["reason"], "invalid_cursor")
        result = self._json_cli("status", "--selector", "p3", "--repo", "other", code=1)
        self.assertEqual(result["reason"], "unavailable")

    def test_wait_contention_interrupt_and_reacquisition(self):
        self._fixture()
        shared_locks = self.record.parent.parent.parent / "locks"
        shared_locks.mkdir(exist_ok=True)
        shared_locks.chmod(0o775)
        path = self.record.parent.parent.parent / "pr-wait-locks" / f"pr-wait-{self.project['uuid']}.lock"
        process = subprocess.Popen(["bash", str(projects.SCRIPT), "pr", "wait", "--selector", "p3",
                                    "--timeout", "20", "--json"], cwd=self.root, env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            end = time.monotonic() + 8
            while time.monotonic() < end and not path.exists():
                time.sleep(.02)
            self.assertTrue(path.exists())
            result = self._json_cli("wait", "--selector", "p3", "--timeout", "2", code=1)
            self.assertEqual(result["reason"], "duplicate_waiter")
            self._json_cli("status", "--selector", "p3")
            process.send_signal(signal.SIGTERM)
            stdout, stderr = process.communicate(timeout=6)
            self.assertEqual(process.returncode, 130, stdout + stderr)
            self.assertEqual(json.loads(stdout)["reason"], "interrupted")
            result = self._json_cli("wait", "--selector", "p3", "--timeout", "1", code=3)
            self.assertEqual(result["reason"], "timeout")
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()

    def test_configured_bots_set_show_remove(self):
        self._fixture()
        set_result = self.cli("config", "set", "--review-bot", "Baton/Example=Builder[bot]",
                              "--review-bot", "baton/example=builder[bot]")
        self.assertEqual(json.loads(set_result.stdout)["review_bots"], {"baton/example": ["builder[bot]"]})
        shown = self.cli("config", "show", "--section", "review_bots")
        self.assertEqual(json.loads(shown.stdout)["review_bots"], {"baton/example": ["builder[bot]"]})
        sampled = self._json_cli("status", "--selector", "p3")
        self.assertEqual(sampled["rows"][0]["bot"]["pending"], ["builder[bot]"])
        removed = self.cli("config", "set", "--remove-review-bot", "BaToN/example")
        self.assertEqual(json.loads(removed.stdout)["review_bots"], {})

    def test_four_targets_require_two_complete_sweeps_after_resume(self):
        for repo in ("beta", "gamma", "zeta"):
            self.make_repo(repo)
        self.env["BATON_ALLOW_UNTRUSTED_WRITES"] = "1"
        self.cli("add", "beta", "gamma", "zeta", "--selector", "p3")
        for entry in json.loads(self.record.read_text())["repos"]:
            self.git(Path(entry["source"]), "remote", "set-url", "origin", "https://github.com/baton/example.git")
        self._fixture(check="SUCCESS")
        status = self._json_cli("status", "--selector", "p3")
        self.assertEqual([row["coverage"] for row in status["rows"]], ["complete"] * 4)
        self.assertEqual(len(decode_cursor(status["cursor"])["rows"]), 4)
        self.assertLessEqual(len(self.calls.read_text().splitlines()), 30)
        self.calls.unlink()

        result = self.run_command([sys.executable, "-c",
            "import sys; from baton import pr_command; pr_command.INTERVAL=.06; "
            "raise SystemExit(pr_command.main(sys.argv[1:]))",
            "wait", "--selector", "p3", "--since", status["cursor"],
            "--until", "green", "--timeout", "8", "--json"], projects.SCRIPT.parents[1])
        matched = json.loads(result.stdout)
        self.assertEqual(matched["reason"], "matched")
        self.assertEqual(matched["rows"][-1]["repo"], "zeta")
        self.assertTrue(all(row["checks"]["stable"] for row in matched["rows"]))
        self.assertEqual(self.calls.read_text().splitlines().count("discovery"), 8)

        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        alpha_path = next(entry["path"] for entry in self.project["repos"] if entry["id"] == "alpha")
        data[str((self.repos / "zeta").resolve())]["late_change_path"] = alpha_path
        fixture.write_text(json.dumps(data))
        result = self.run_command([sys.executable, "-c",
            "import sys; from baton import pr_command; pr_command.INTERVAL=.06; "
            "raise SystemExit(pr_command.main(sys.argv[1:]))",
            "wait", "--selector", "p3", "--until", "ready", "--timeout", "3", "--json"],
            projects.SCRIPT.parents[1], ok=False)
        older = json.loads(result.stdout)["rows"][0]
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("local_head_mismatch", older["blockers"])

    def test_retained_cursor_only_covers_its_selection(self):
        self._fixture(check="SUCCESS")
        status = self._json_cli("status", "--selector", "p3")
        self.make_repo("beta")
        self.cli("add", "beta", "--selector", "p3")
        self.record.with_name("p7.json").write_text("{")
        result = self._json_cli("wait", "--selector", "p3", "--since", status["cursor"], code=1)
        self.assertEqual(result["reason"], "selection_changed")
        self.assertIsNone(result["cursor"])

    def test_fifth_uncovered_target_establishes_its_own_baseline_after_slow_round(self):
        for repo in ("beta", "gamma", "omega", "zeta"):
            self.make_repo(repo)
        self.env["BATON_ALLOW_UNTRUSTED_WRITES"] = "1"
        self.cli("add", "beta", "gamma", "omega", "zeta", "--selector", "p3")
        for entry in json.loads(self.record.read_text())["repos"]:
            self.git(Path(entry["source"]), "remote", "set-url", "origin", "https://github.com/baton/example.git")
        self._fixture(check="SUCCESS")
        baseline = self._json_cli("status", "--selector", "p3")
        self.assertEqual(baseline["rows"][-1]["repo"], "zeta")
        self.assertEqual(baseline["rows"][-1]["coverage"], "deferred")
        rotated = self._json_cli("status", "--selector", "p3", "--since", baseline["cursor"])
        self.assertEqual(rotated["rows"][-1]["coverage"], "complete")
        self.assertEqual(len(decode_cursor(rotated["cursor"])["rows"]), 5)
        self.assertLessEqual(len(self.calls.read_text().splitlines()), 60)
        self.calls.unlink()
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        data[str((self.repos / "alpha").resolve())]["discovery_delay"] = 10
        zeta = data[str((self.repos / "zeta").resolve())]
        for detail in zeta["nodes"].values():
            detail["comments"] = _page([pulls.COMMENT])
        fixture.write_text(json.dumps(data))
        # Let the slow discovery hit the normal per-call deadline, then finish the sweep.
        wait_one_sweep = """
import sys
import time
from types import SimpleNamespace
from baton import pr_command

completed = 0
close_sweep = pr_command.Observation.close_sweep

def count_completed_sweep(observation, deadline):
    global completed
    result = close_sweep(observation, deadline)
    if result is not None:
        completed += 1
    return result

pr_command.Observation.close_sweep = count_completed_sweep
pr_command.INTERVAL = 0
pr_command.time = SimpleNamespace(
    time=time.time, monotonic=lambda: time.monotonic() + (60 if completed else 0)
)
code = pr_command.main(sys.argv[1:])
assert completed == 1, completed
raise SystemExit(code)
"""
        result = self.run_command([sys.executable, "-c", wait_one_sweep,
            "wait", "--selector", "p3", "--since", baseline["cursor"], "--timeout", "60", "--json"],
            projects.SCRIPT.parents[1], ok=False)
        output = json.loads(result.stdout)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(output["reason"], "timeout")
        self.assertTrue(output["partial"])
        alpha = output["rows"][0]
        self.assertEqual(alpha["repo"], "alpha")
        self.assertEqual(alpha["coverage"], "unavailable")
        self.assertTrue(any("PR lookup timed out" in warning for warning in alpha["warnings"]), alpha)
        self.assertEqual(self.calls.read_text().splitlines().count("discovery"), 5)
        fifth = output["rows"][-1]
        self.assertEqual(fifth["repo"], "zeta")
        self.assertEqual(fifth["coverage"], "complete")
        self.assertIsNotNone(fifth["observed_at"])
        self.assertEqual(fifth["checks"]["state"], "passed")
        self.assertEqual(output["changes"], [])

    def _add_native_child(self):
        self.project = json.loads(self.record.read_text())
        entry = next(entry for entry in self.project["repos"] if entry["id"] == "alpha")
        source, root_path = Path(entry["source"]), Path(entry["path"])
        root_branch = entry["branch"]
        child_branch = root_branch + "--child"
        child = self.root.resolve() / "stack-child"
        self.git(root_path, "commit", "--allow-empty", "-m", "Parent")
        self.git(source, "worktree", "add", "-b", child_branch, str(child), root_branch)
        self.git(child, "commit", "--allow-empty", "-m", "Child")
        entry.update(stack_root=root_branch, stacks=[{"root": root_branch}])
        member = dict(entry, branch=child_branch, path=str(child), member="child")
        member.pop("stacks")
        entry["members"] = [member]
        self.record.write_text(json.dumps(self.project))
        (Path(entry["common_dir"]) / "gh-stack").write_text(json.dumps({"stacks": [{
            "trunk": {"branch": "main"}, "branches": [{"branch": root_branch}, {"branch": child_branch}],
        }]}))
        return entry, child_branch

    def test_status_covers_four_targets_and_unprotected_stack_ci_blocks_wait(self):
        self.env["BATON_ALLOW_UNTRUSTED_WRITES"] = "1"
        for repo in ("beta", "gamma"):
            self.make_repo(repo)
        self.cli("add", "beta", "gamma", "--selector", "p3")
        _, child_branch = self._add_native_child()
        for entry in json.loads(self.record.read_text())["repos"]:
            self.git(Path(entry["source"]), "remote", "set-url", "origin", "https://github.com/baton/example.git")
            if entry["id"] in ("beta", "gamma"):
                self.git(Path(entry["path"]), "commit", "--allow-empty", "-m", "Independent head")
        self._fixture(check="SUCCESS")
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        alpha = data[str((self.repos / "alpha").resolve())]
        alpha["rules"] = []
        child = next(node for node in alpha["nodes"].values() if node["headRefName"] == child_branch)
        commit = child["commits"]["nodes"][0]["commit"]
        rollup = commit["statusCheckRollup"]["contexts"]
        file = self.root.resolve() / "pr-cursor.json"
        wait_two_sweeps = """
import sys
import time
from types import SimpleNamespace
from baton import pr_command

samples = []
close_sweep = pr_command.Observation.close_sweep

def count_sweeps(observation, deadline):
    result = close_sweep(observation, deadline)
    if result is not None:
        row, = observation.rows.values()
        assert row["coverage"] == "complete", row
        samples.append(row["checks"]["state"])
    return result

pr_command.Observation.close_sweep = count_sweeps
pr_command.INTERVAL = 0
pr_command.time = SimpleNamespace(
    time=time.time, monotonic=lambda: time.monotonic() + (60 if len(samples) >= 2 else 0)
)
code = pr_command.main(sys.argv[2:])
assert samples == [sys.argv[1]] * 2, samples
raise SystemExit(code)
"""
        for outcome, expected, until in ((None, "pending", "green"), ("FAILURE", "failed", "ready")):
            with self.subTest(outcome=outcome, until=until):
                rollup["nodes"] = [_run_check(commit["oid"], outcome)]
                fixture.write_text(json.dumps(data))
                if self.calls.exists():
                    self.calls.unlink()
                status = self._json_cli("status", "--selector", "p3", "--cursor-file", str(file))
                self.assertIsNone(status["cursor"])
                self.assertEqual([row["coverage"] for row in status["rows"]], ["complete"] * 4)
                calls = self.calls.read_text().splitlines()
                self.assertEqual(calls.count("compare"), 4)
                self.assertEqual(calls.count("predecessors"), 1)
                self.assertLessEqual(len(calls), 30)
                row = next(row for row in status["rows"] if row["branch"] == child_branch)
                self.assertEqual(row["checks"]["state"], expected)
                self.assertIn("checks_" + expected, row["blockers"])
                result = self.run_command([sys.executable, "-c", wait_two_sweeps, expected, "wait", "--selector", "p3",
                    "--repo", "alpha", "--member", "child", "--until", until, "--timeout", "60", "--json"],
                    projects.SCRIPT.parents[1], ok=False)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)["reason"], "timeout")

    def test_filtered_child_rechecks_predecessor_before_ready(self):
        entry, child_branch = self._add_native_child()
        source, root_path = Path(entry["source"]), Path(entry["path"])
        root_branch = entry["branch"]
        member, = entry["members"]
        child = Path(member["path"])
        self._fixture(check="SUCCESS", predecessor_moved=True)
        result = self._json_cli("status", "--selector", "p3", "--repo", "alpha", "--member", "child")
        self.assertEqual(len(result["rows"]), 1)
        dependency = result["rows"][0]["dependencies"][0]
        self.assertEqual(dependency["branch"], root_branch)
        self.assertFalse(dependency["stale"])
        # Let both sweeps run with full call budgets so a shortened final poll cannot replace the recheck result.
        wait_two_sweeps = """
import sys
import time
from types import SimpleNamespace
from baton import pr_command

completed = 0
close_sweep = pr_command.Observation.close_sweep

def count_completed_sweep(observation, deadline):
    global completed
    result = close_sweep(observation, deadline)
    if result is not None:
        row, = observation.rows.values()
        assert row["checks"]["state"] == "passed", row
        completed += 1
    return result

pr_command.Observation.close_sweep = count_completed_sweep
pr_command.INTERVAL = 0
pr_command.time = SimpleNamespace(
    time=time.time, monotonic=lambda: time.monotonic() + (60 if completed >= 2 else 0)
)
code = pr_command.main(sys.argv[1:])
assert completed == 2, completed
raise SystemExit(code)
"""
        invocation = [sys.executable, "-c", wait_two_sweeps, "wait", "--selector", "p3",
            "--repo", "alpha", "--member", "child", "--until", "ready", "--json", "--timeout", "60"]
        result = self.run_command(invocation, projects.SCRIPT.parents[1], ok=False)
        output = json.loads(result.stdout)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("dependency_stale", output["rows"][0]["blockers"])
        self.assertFalse(output["rows"][0]["checks"]["stable"])
        self._fixture(check="SUCCESS")
        result = self.run_command(invocation, projects.SCRIPT.parents[1])
        self.assertEqual(json.loads(result.stdout)["reason"], "matched")

        main = self.git(source, "rev-parse", entry["base_ref"])
        self.git(source, "commit", "--allow-empty", "-m", "Squash merge")
        squash = self.git(source, "rev-parse", "HEAD")
        catalog = Path(entry["common_dir"]) / "gh-stack"
        stacks = json.loads(catalog.read_text())
        stacks["stacks"][0]["branches"][0]["pullRequest"] = {"merged": True}
        catalog.write_text(json.dumps(stacks))
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        remote, = data.values()
        parent_pr = remote["pulls"][root_branch]
        child_pr = remote["pulls"][child_branch]
        for pr in (parent_pr, remote["nodes"][parent_pr["id"]]):
            pr.update(state="MERGED", mergeCommit={"oid": squash})
        for pr in (child_pr, remote["nodes"][child_pr["id"]]):
            pr.update(baseRefName="main", baseRefOid=main, baseRef={"target": {"oid": main}})
        remote["comparisons"][f"{child_pr['headRefOid']}...{main}"] = {
            "base_commit": {"sha": child_pr["headRefOid"]}, "merge_base_commit": {"sha": main},
            "commits": [], "files": [], "total_commits": 0,
        }
        fixture.write_text(json.dumps(data))
        result = self._json_cli("status", "--selector", "p3", "--repo", "alpha", "--member", "child")
        row = result["rows"][0]
        self.assertTrue(row["dependencies"][0]["stale"])
        self.assertIn("dependency_stale", row["blockers"])

        middle_branch = root_branch + "--middle"
        middle_path = self.root.resolve() / "middle"
        self.git(source, "worktree", "add", "-b", middle_branch, str(middle_path), root_branch)
        self.git(middle_path, "commit", "--allow-empty", "-m", "Middle")
        middle = dict(member, branch=middle_branch, path=str(middle_path), member="middle")
        self.project["repos"][0]["members"] = [middle, member]
        self.record.write_text(json.dumps(self.project))
        ordered = [{"branch": root_branch}, {"branch": middle_branch, "pullRequest": {"merged": True}},
                   {"branch": child_branch}]
        catalog.write_text(json.dumps({"stacks": [{"trunk": {"branch": "main"}, "branches": ordered}]}))
        self._fixture(check="SUCCESS")
        data = json.loads(fixture.read_text())
        remote, = data.values()
        middle_pr = remote["pulls"][middle_branch]
        child_pr = remote["pulls"][child_branch]
        parent_tip = remote["pulls"][root_branch]["headRefOid"]
        for pr in (middle_pr, remote["nodes"][middle_pr["id"]]):
            pr.update(state="MERGED", mergeCommit={"oid": squash})
        for pr in (child_pr, remote["nodes"][child_pr["id"]]):
            pr.update(baseRefName=root_branch, baseRefOid=parent_tip, baseRef={"target": {"oid": parent_tip}})
        remote["comparisons"][f"{child_pr['headRefOid']}...{parent_tip}"] = {
            "base_commit": {"sha": child_pr["headRefOid"]}, "merge_base_commit": {"sha": parent_tip},
            "commits": [], "files": [], "total_commits": 0,
        }
        fixture.write_text(json.dumps(data))
        result = self._json_cli("status", "--selector", "p3", "--repo", "alpha", "--member", "child")
        row = result["rows"][0]
        self.assertEqual(row["expected_base"], root_branch)
        self.assertEqual({dep["branch"]: dep["stale"] for dep in row["dependencies"]},
                         {root_branch: False, middle_branch: True})

        ordered = [{"branch": root_branch}, {"branch": child_branch}, {"branch": middle_branch}]
        catalog.write_text(json.dumps({"stacks": [{"trunk": {"branch": "main"}, "branches": ordered}]}))
        remote["reorder_after_first_sweep"] = {
            "path": str(catalog),
            "catalog": {"stacks": [{"trunk": {"branch": "main"}, "branches": [
                {"branch": root_branch}, {"branch": middle_branch, "pullRequest": {"merged": True}},
                {"branch": child_branch},
            ]}]},
        }
        fixture.write_text(json.dumps(data))
        result = self.run_command(invocation, projects.SCRIPT.parents[1], ok=False)
        row = json.loads(result.stdout)["rows"][0]
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(row["expected_base"], root_branch)
        self.assertTrue({"dependency_order_changed", "dependency_stale"} & set(row["blockers"]), row)
        self.assertEqual(int((self.root / "late-reorder").read_text()), 2)

        self.git(child, "merge", "--no-edit", middle_branch)
        ordered = [{"branch": root_branch, "pullRequest": {"merged": True}}, {"branch": middle_branch},
                   {"branch": child_branch}]
        catalog.write_text(json.dumps({"stacks": [{"trunk": {"branch": "main"}, "branches": ordered}]}))
        self._fixture(check="SUCCESS")
        data = json.loads(fixture.read_text())
        remote, = data.values()
        root_pr = remote["pulls"][root_branch]
        middle_pr = remote["pulls"][middle_branch]
        for pr in (root_pr, remote["nodes"][root_pr["id"]]):
            pr.update(state="MERGED", mergeCommit={"oid": squash})
        for pr in (middle_pr, remote["nodes"][middle_pr["id"]]):
            pr.update(baseRefName="main", baseRefOid=main, baseRef={"target": {"oid": main}})
        fixture.write_text(json.dumps(data))
        result = self._json_cli("status", "--selector", "p3", "--repo", "alpha", "--member", "child")
        row = result["rows"][0]
        self.assertEqual(row["expected_base"], middle_branch)
        self.assertEqual({dep["branch"]: dep["stale"] for dep in row["dependencies"]},
                         {root_branch: True, middle_branch: False})
        green = invocation.copy()
        green[green.index("ready")] = "green"
        result = self.run_command(green, projects.SCRIPT.parents[1])
        self.assertEqual(json.loads(result.stdout)["reason"], "matched")

    def test_resuming_does_not_repeat_stable_completion(self):
        self._fixture(check="SUCCESS")
        command = [sys.executable, "-c",
            "import sys; from baton import pr_command; pr_command.INTERVAL=.06; "
            "raise SystemExit(pr_command.main(sys.argv[1:]))",
            "wait", "--selector", "p3", "--json", "--timeout", "2.2", "--until"]
        green = self.run_command([*command, "green"], projects.SCRIPT.parents[1])
        first = json.loads(green.stdout)
        self.assertEqual([event["kind"] for event in first["changes"]], ["stable_completion"])
        resumed = self.run_command([*command, "any-change", "--since", first["cursor"]],
                                   projects.SCRIPT.parents[1], ok=False)
        self.assertEqual(resumed.returncode, 3, resumed.stdout + resumed.stderr)
        self.assertEqual(json.loads(resumed.stdout)["changes"], [])

    def test_any_change_observes_a_job_transition_while_checks_remain_pending(self):
        self._fixture()
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        remote = data[str((self.repos / "alpha").resolve())]
        required = remote["rules"][0]["parameters"]["required_status_checks"]
        required.append({"context": "lint", "integration_id": APP})
        fixture.write_text(json.dumps(data))
        baseline = self._json_cli("status", "--selector", "p3")

        node, = remote["nodes"].values()
        commit = node["commits"]["nodes"][0]["commit"]
        commit["statusCheckRollup"]["contexts"]["nodes"] = [_run_check(commit["oid"])]
        fixture.write_text(json.dumps(data))
        result = self._json_cli("wait", "--selector", "p3", "--since", baseline["cursor"], "--timeout", "2")
        self.assertEqual(result["rows"][0]["checks"]["state"], "pending")
        self.assertEqual([event["kind"] for event in result["changes"]], ["required_checks"])

    def test_inline_numeric_id_and_same_sha_retarget_are_transitions(self):
        self._fixture(check="SUCCESS")
        baseline = self._json_cli("status", "--selector", "p3")
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        remote, = data.values()
        for identity in [*remote["pulls"].values(), *remote["nodes"].values()]:
            identity["baseRefName"] = "release"
        remote["inline"] = [{"id": 401, "created_at": pulls.COMMENT["createdAt"]}]
        fixture.write_text(json.dumps(data))
        result = self._json_cli("wait", "--selector", "p3", "--since", baseline["cursor"], "--timeout", "3")
        self.assertEqual(result["rows"][0]["base"], "release")
        self.assertIn("unexpected_base", result["rows"][0]["blockers"])
        events = {event["kind"]: event["after"] for event in result["changes"]}
        self.assertEqual(events, {"base": "release", "inline_comment": "401"})

    def test_malformed_classic_protection_cannot_make_checks_not_required(self):
        self._fixture(check="SUCCESS")
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        remote, = data.values()
        remote.update(classic_status=200, protection={
            "url": "https://api.github.com/repos/baton/example/branches/main/protection", **CLASSIC,
        })
        node, = remote["nodes"].values()
        commit = node["commits"]["nodes"][0]["commit"]
        commit["statusCheckRollup"]["contexts"]["nodes"].append(
            _run_check(commit["oid"], name="test", run_id="test-run"))
        fixture.write_text(json.dumps(data))
        verified = self._json_cli("status", "--selector", "p3")
        self.assertEqual(verified["rows"][0]["checks"]["state"], "passed")
        self.assertEqual({row["context"] for row in verified["rows"][0]["checks"]["required"]}, {"build", "test"})
        remote.update(protection={"message": "unexpected"}, rules=[])
        fixture.write_text(json.dumps(data))
        result = self._json_cli("status", "--selector", "p3")
        self.assertEqual(result["rows"][0]["checks"]["state"], "unknown")

    def test_rate_limited_policy_sets_cooldown_before_later_lookup(self):
        self._fixture(check="SUCCESS")
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        remote, = data.values()
        remote["rate_limited"] = True
        fixture.write_text(json.dumps(data))
        result = self._json_cli("wait", "--selector", "p3", "--until", "green", "--timeout", "2", code=1)
        self.assertGreater(decode_cursor(result["cursor"])["cooldown"], time.time())

    def test_forged_overlap_history_cannot_grant_readiness(self):
        entry = self.project["repos"][0]
        source, checkout = Path(entry["source"]), Path(entry["path"])
        common = self.git(checkout, "rev-parse", "HEAD")
        self.git(checkout, "commit", "--allow-empty", "-m", "PR work")
        self.git(source, "commit", "--allow-empty", "-m", "Target work")
        base = self.git(source, "rev-parse", "HEAD")
        self.git(source, "update-ref", entry["base_ref"], base)
        self._fixture(check="SUCCESS")
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        remote, = data.values()
        comparison, = remote["comparisons"].values()
        comparison.update(merge_base_commit={"sha": common}, commits=[{"sha": base}], total_commits=1,
                          files=[{"filename": "other.py", "status": "modified"}])
        fixture.write_text(json.dumps(data))
        baseline = self._json_cli("status", "--selector", "p3")
        data = decode_cursor(baseline["cursor"])
        row, = data["rows"].values()
        row.update(overlap_observed_base=base, overlap_history_uncertain=False)
        row["values"]["overlap"] = "clear"
        forged = encode_cursor(data, 1)
        result = self.run_command([sys.executable, "-c",
            "import sys; from baton import pr_command; pr_command.INTERVAL=.06; "
            "raise SystemExit(pr_command.main(sys.argv[1:]))",
            "wait", "--selector", "p3", "--since", forged,
            "--until", "ready", "--timeout", "2.2", "--json"],
            projects.SCRIPT.parents[1], ok=False)
        output = json.loads(result.stdout)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("overlap_unknown", output["rows"][0]["blockers"])

    def test_status_uses_the_live_base_even_when_the_recorded_base_lags(self):
        self._fixture(check="SUCCESS")
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        remote, = data.values()
        for pr in [*remote["pulls"].values(), *remote["nodes"].values()]:
            pr["baseRefOid"] = BASE
        fixture.write_text(json.dumps(data))
        result = self._json_cli("status", "--selector", "p3")
        row = result["rows"][0]
        self.assertNotEqual(row["base_sha"], BASE)
        self.assertEqual(row["base_sha"], row["head"])
        self.assertEqual(row["checks"]["state"], "passed")

        node, = remote["nodes"].values()
        node["baseRef"]["target"]["oid"] = "9" * 40
        fixture.write_text(json.dumps(data))
        changed = self._json_cli("status", "--selector", "p3", code=1)
        self.assertEqual(changed["rows"][0]["checks"]["state"], "unknown")
        self.assertTrue(any("base changed" in message for message in changed["rows"][0]["warnings"]))

    def test_green_keeps_its_streak_when_unrelated_bot_config_changes(self):
        self._fixture(check="SUCCESS")
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        remote, = data.values()
        remote["unrelated_bot_churn"] = True
        fixture.write_text(json.dumps(data))
        result = self.run_command([sys.executable, "-c",
            "import sys; from baton import pr_command; pr_command.INTERVAL=.06; "
            "raise SystemExit(pr_command.main(sys.argv[1:]))",
            "wait", "--selector", "p3", "--until", "green", "--timeout", "4", "--json"],
            projects.SCRIPT.parents[1])
        self.assertEqual(json.loads(result.stdout)["reason"], "matched")

    def test_later_base_commit_does_not_undo_verified_merge_containment(self):
        repo = self.project["repos"][0]
        checkout = Path(repo["path"])
        source = Path(repo["source"])
        self.git(checkout, "commit", "--allow-empty", "-m", "Squash")
        merge = self.git(checkout, "rev-parse", "HEAD")
        self.git(source, "merge", "--ff-only", repo["branch"])
        self.git(source, "commit", "--allow-empty", "-m", "Later independent commit")
        base = self.git(source, "rev-parse", "HEAD")
        dependency = dict(state="MERGED", branch="predecessor", head=merge, local_tip=merge, merge_commit=merge)
        downstream = dict(head=merge, base="main", base_sha=base)
        self.assertFalse(_dependency_stale(dependency, downstream, checkout, time.monotonic() + 2))

    def test_wait_cannot_report_ready_with_incomplete_feedback(self):
        # Expire the command after two real sweeps without shortening either poll's budget.
        wait_two_sweeps = """
import sys
import time
from types import SimpleNamespace
from baton import pr_command

samples = []
close_sweep = pr_command.Observation.close_sweep

def count_completed_sweep(observation, deadline):
    result = close_sweep(observation, deadline)
    if result is not None:
        row, = observation.rows.values()
        assert row["checks"]["state"] == "passed", row
        assert row["checks"]["revision"], row
        samples.append((row["sample_time"], row["checks"]["revision"]))
    return result

pr_command.Observation.close_sweep = count_completed_sweep
pr_command.INTERVAL = 0
pr_command.time = SimpleNamespace(
    time=time.time, monotonic=lambda: time.monotonic() + (60 if len(samples) == 2 else 0)
)
code = pr_command.main(sys.argv[1:])
first, second = samples
assert first[0] < second[0] and first[1] == second[1], samples
raise SystemExit(code)
"""
        for source in ("issue_comments", "inline"):
            with self.subTest(source=source):
                self._fixture(check="SUCCESS")
                fixture = self.root / "remote"
                data = json.loads(fixture.read_text())
                remote, = data.values()
                node, = remote["nodes"].values()
                if source == "issue_comments":
                    node["comments"]["pageInfo"]["hasPreviousPage"] = True
                else:
                    remote["inline"] = {"message": "Resource not accessible"}
                fixture.write_text(json.dumps(data))
                row = self._json_cli("status", "--selector", "p3")["rows"][0]
                self.assertEqual(row["checks"]["state"], "passed")
                self.assertEqual(row["coverage"], "partial")
                self.assertIn("coverage_incomplete", row["blockers"])

                result = self.run_command([sys.executable, "-c", wait_two_sweeps,
                    "wait", "--selector", "p3", "--until", "ready", "--timeout", "60", "--json"],
                    projects.SCRIPT.parents[1], ok=False)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)["reason"], "timeout")

    def test_green_wait_checks_the_test_merge_and_status_exposes_its_revision(self):
        self._fixture(check="SUCCESS")
        baseline = self._json_cli("status", "--selector", "p3")
        self.assertRegex(baseline["rows"][0]["checks"]["revision"], r"^[0-9a-f]{64}$")
        fixture = self.root / "remote"
        data = json.loads(fixture.read_text())
        remote, = data.values()
        node, = remote["nodes"].values()
        merge = "4" * 40
        node["potentialMergeCommit"] = {
            "oid": merge,
            "parents": _page([{"oid": node["baseRefOid"]}, {"oid": node["headRefOid"]}]),
            "statusCheckRollup": {"contexts": _page([_run_check(merge, "FAILURE")])},
        }
        fixture.write_text(json.dumps(data))
        blocked = self._json_cli("wait", "--selector", "p3", "--until", "green", "--timeout", "3", code=3)
        self.assertEqual(blocked["rows"][0]["checks"]["state"], "failed")

        reports = node["potentialMergeCommit"]["statusCheckRollup"]["contexts"]
        reports["nodes"] = [_run_check(merge, run_id="merge-rerun")]
        fixture.write_text(json.dumps(data))
        fixed = self._json_cli("status", "--selector", "p3")
        self.assertEqual(fixed["rows"][0]["checks"]["state"], "passed")
        self.assertNotEqual(fixed["rows"][0]["checks"]["revision"], baseline["rows"][0]["checks"]["revision"])
        reports["nodes"] = [_run_check(merge, run_id="same-commit-rerun")]
        fixture.write_text(json.dumps(data))
        rerun = self._json_cli("status", "--selector", "p3")
        self.assertEqual(rerun["rows"][0]["head"], fixed["rows"][0]["head"])
        self.assertNotEqual(rerun["rows"][0]["checks"]["revision"], fixed["rows"][0]["checks"]["revision"])
