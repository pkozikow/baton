import json
import os
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from baton import watch
import test_project_manager as fixtures
import test_pr_monitor as pulls


class WatchTest(unittest.TestCase):
    run_command = fixtures.ProjectManagerTest.run_command
    git = fixtures.ProjectManagerTest.git
    cli = fixtures.ProjectManagerTest.cli
    make_repo = fixtures.ProjectManagerTest.make_repo
    checkout = fixtures.ProjectManagerTest.checkout
    create = fixtures.ProjectManagerTest.create
    ensure_slot = fixtures.ProjectManagerTest.ensure_slot

    def setUp(self):
        fixtures.ProjectManagerTest.setUp(self)
        source = self.make_repo("alpha")
        self.create("alpha")
        self.git(source, "remote", "set-url", "origin", "https://github.com/baton/example.git")
        self.record = fixtures.state_file(self.projects)
        self.project = json.loads(self.record.read_text())
        self.binary = self.root / "bin"
        self.binary.mkdir()
        self.calls = self.root / "calls"
        self.fake("gh", f"""
echo lookup >> '{self.calls}'
case "$*" in
    *DiscoverPullRequests*) cat '{self.root}/discovery';;
    *ObservePullRequest*) cat '{self.root}/detail';;
    *) exit 2;;
esac
""")
        self.sent = self.root / "sent"
        self.fake("notify-send" if sys.platform.startswith("linux") else "osascript",
                  f"echo sent >> '{self.sent}'")
        self.env["PATH"] = str(self.binary) + os.pathsep + self.env["PATH"]
        self.env.pop("BATON_ALLOW_UNTRUSTED_WRITES")
        env = patch.dict(os.environ, self.env, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.respond("PENDING")

    def fake(self, name, body):
        path = self.binary / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def respond(self, state):
        pr = pulls.pull(headRefName=self.project["repos"][0]["branch"])
        (self.root / "discovery").write_text(json.dumps({"data": {"repository": {
            "nameWithOwner": pulls.REPOSITORY,
            "pullRequests": {"nodes": [pr], "pageInfo": {"hasNextPage": False}},
        }}}))
        (self.root / "detail").write_text(json.dumps({"data": {"node": pulls.detail(
            pr, checks=[pulls.status(state)])}}))

    def test_wait_baseline_timeout_and_cli_validation(self):
        result = self.cli("watch", "--selector", "p3", "--wait", "--timeout", "1", "--json", ok=False)
        self.assertEqual(result.returncode, 3, result.stderr + result.stdout)
        base, summary = map(json.loads, result.stdout.splitlines())
        self.assertEqual(base["project"], self.project["uuid"])
        self.assertEqual(base["checks"], "pending")
        self.assertEqual(summary["exit_code"], 3)
        self.assertFalse(self.sent.exists())
        for args in (("--all", "--selector", "p3"), ("--all", "--timeout", "nan"), ("--timeout", "0")):
            self.assertEqual(self.cli("watch", *args, ok=False).returncode, 2)

    def test_observations_recovery_and_notification(self):
        monitor = watch.Monitor(True)

        def observe():
            rows, warnings = monitor.poll([self.project], time.monotonic() + 5)
            self.assertEqual(warnings, [])
            return next(iter(rows.values()))

        self.assertEqual(observe()["changes"], {})
        self.assertFalse(self.sent.exists())
        self.respond("FAILURE")
        self.assertEqual(observe()["changes"]["checks"], ["pending", "failed"])
        self.assertFalse(observe()["changes"])
        (self.root / "detail").write_text("bad")
        self.assertTrue(observe()["degraded"])
        self.assertFalse(observe()["degraded"])
        self.respond("SUCCESS")
        row = observe()
        self.assertTrue(row["recovered"])
        self.assertEqual(row["changes"]["checks"], ["failed", "passed"])
        self.assertEqual(self.sent.read_text().splitlines(), ["sent", "sent"])
        self.assertFalse(next(iter(watch.Monitor(False).poll([self.project], time.monotonic() + 5)[0].values()))["changes"])

    def test_missing_and_invalid_registry(self):
        manager = watch.ObservationManager(time.monotonic() + 3)
        invalid = self.record.with_name("p7.json")
        invalid.write_text("{")
        self.assertTrue(watch.load_projects(manager))
        self.assertIn("p3", manager.state["projects"])
        layout = self.record.parent.parent
        layout.rename(layout.with_name("v2.tmp"))
        result = self.cli("watch", "--all", "--timeout", ".25", "--json", ok=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("registry unavailable", result.stdout)
        self.assertFalse(layout.exists())

    def test_slot_replaced_during_poll_discards_response(self):
        replacement = {**self.project, "uuid": "a"*32}
        self.record.unlink()
        self.record.with_name(replacement["uuid"] + ".json").write_text(json.dumps(replacement))
        self.assertEqual(watch.Monitor(True).poll([self.project], time.monotonic() + 3)[0], {})
        self.assertFalse(self.sent.exists())

    def test_web_poll_shared_and_no_notification_on_baseline(self):
        web = watch.WebMonitor(True)
        self.addCleanup(web.close)
        web.snapshot([self.project], start=False)
        self.assertIsNone(web.worker)
        for _ in range(5):
            web.snapshot([self.project])
        web.worker.join(5)
        self.assertEqual(self.calls.read_text().splitlines(), ["lookup"] * 2)
        self.assertEqual(web.snapshot([self.project])[0][0]["number"], 5)
        self.assertFalse(web.snapshot([])[0])
        self.assertFalse(self.sent.exists())

    def test_stop_during_github_lookup(self):
        self.fake("gh", f"echo $$ > '{self.calls}'\nexec sleep 45")
        process = subprocess.Popen(["bash", str(fixtures.SCRIPT), "watch", "--all"], cwd=self.root,
                                   env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            until = time.monotonic() + 5
            while time.monotonic() < until and not self.calls.exists():
                time.sleep(.02)
            pid = int(self.calls.read_text())
            process.send_signal(signal.SIGTERM)
            _, err = process.communicate(timeout=3)
            self.assertNotIn(b"Traceback", err)
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()

    def test_wait_returns_on_first_change_after_baseline(self):
        self.fake("gh", f"""
case "$*" in
    *DiscoverPullRequests*) cat '{self.root}/discovery';;
    *ObservePullRequest*)
        cat '{self.root}/detail'
        sed 's/PENDING/SUCCESS/g' '{self.root}/detail' > '{self.root}/passed'
        mv '{self.root}/passed' '{self.root}/detail';;
esac
""")
        result = self.run_command([sys.executable, "-c",
            "from baton import watch; watch.INTERVAL=.1; raise SystemExit(watch.main("
            "['--all','--wait','--json','--notify','--timeout','4']))"], fixtures.SCRIPT.parents[1])
        baseline, event, summary = map(json.loads, result.stdout.splitlines())
        self.assertEqual(baseline["type"], "baseline")
        self.assertEqual(event["changes"]["checks"], ["pending", "passed"])
        self.assertEqual(summary["rounds"], 2)
        self.assertEqual(self.sent.read_text().splitlines(), ["sent"])

    def test_normal_retry_and_rate_limit(self):
        monitor = watch.Monitor(False)
        discovery = self.root / "discovery"
        discovery.write_text("invalid")
        monitor.poll([self.project], time.monotonic() + 3)
        self.respond("SUCCESS")
        self.assertTrue(next(iter(monitor.poll([self.project], time.monotonic() + 3)[0].values()))["recovered"])
        discovery.write_text(json.dumps({"errors": [{"type": "RATE_LIMITED"}]}))
        monitor.poll([self.project], time.monotonic() + 3)
        before = self.calls.read_text()
        rows, warnings = monitor.poll([self.project], time.monotonic() + 3)
        self.assertTrue(warnings)
        row = next(iter(rows.values()))
        self.assertTrue(row["deferred"])
        self.assertFalse(row["degraded"])
        self.assertEqual(before, self.calls.read_text())

    def test_transient_origin_recheck_preserves_last_observation(self):
        monitor = watch.Monitor(False)
        monitor.poll([self.project], time.monotonic() + 5)
        self.respond("FAILURE")
        with patch.object(watch, "_origin", side_effect=["github.com/baton/example", watch.ProjectError("timeout")]):
            rows, _ = monitor.poll([self.project], time.monotonic() + 5)
        self.assertFalse(next(iter(rows.values()))["usable"])
        rows, _ = monitor.poll([self.project], time.monotonic() + 5)
        self.assertEqual(next(iter(rows.values()))["changes"]["checks"], ["pending", "failed"])

    def test_replaced_source_never_queries_github(self):
        replacement = self.make_repo("replacement")
        self.git(replacement, "remote", "set-url", "origin", "https://github.com/baton/example.git")
        self.project["repos"][0]["source"] = str(replacement)
        self.record.write_text(json.dumps(self.project))
        rows, _ = watch.Monitor(False).poll([self.project], time.monotonic() + 3)
        self.assertFalse(next(iter(rows.values()))["usable"])
        self.assertFalse(self.calls.exists())

    def test_rotation_does_not_signal_failure_or_recovery(self):
        repo = self.project["repos"][0]
        self.project["repos"] = [dict(repo, id=name) for name in ("alpha", "beta")]
        self.record.write_text(json.dumps(self.project))
        monitor = watch.Monitor(False)
        with patch.object(watch, "CALL_LIMIT", 2):
            for _ in range(3):
                rows, problems = monitor.poll([self.project], time.monotonic() + 5)
                self.assertFalse(problems)
                self.assertEqual(sum(bool(r.get("deferred")) for r in rows.values()), 1)
                self.assertFalse(any(r["degraded"] or r["recovered"] for r in rows.values()))
        self.assertTrue(all(r["observed_at"] for r in rows.values()))

    def test_delivery_skipped_at_deadline_does_not_disable_notifications(self):
        monitor = watch.Monitor(True)
        monitor.poll([self.project], time.monotonic() + 5)
        self.respond("FAILURE")
        with patch.object(watch, "_notify", side_effect=TimeoutError):
            _, warnings = monitor.poll([self.project], time.monotonic() + 5)
        self.assertIn("skipped", warnings[0])
        self.respond("SUCCESS")
        monitor.poll([self.project], time.monotonic() + 5)
        self.assertEqual(self.sent.read_text().splitlines(), ["sent"])

    def test_selected_watch_handles_unrelated_bad_project(self):
        self.record.with_name("p7.json").write_text("{")
        for selector in ("p3", self.project["uuid"]):
            result = self.cli("watch", "--selector", selector, "--timeout", "1", "--json")
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual([r["type"] for r in rows], ["warning", "baseline", "summary"])
            self.assertTrue(rows[-1]["partial"])

    def test_detached_checkout_discards_change_until_branch_is_verified(self):
        monitor = watch.Monitor(True)
        monitor.poll([self.project], time.monotonic() + 5)
        self.respond("FAILURE")
        repo = self.project["repos"][0]
        self.fake("gh", f"""
case "$*" in
    *DiscoverPullRequests*) cat '{self.root}/discovery';;
    *ObservePullRequest*)
        git -C '{repo["path"]}' switch -q --detach
        cat '{self.root}/detail';;
esac
""")
        rows, _ = monitor.poll([self.project], time.monotonic() + 5)
        row = next(iter(rows.values()))
        self.assertFalse(row["usable"])
        self.assertFalse(row["changes"])
        self.assertEqual(row["checks"], "pending")
        self.assertFalse(self.sent.exists())

    def test_invalid_repository_data_does_not_hide_a_slot_conflict(self):
        other = dict(self.project, name="other", stable_coordinator=True, uuid="a" * 32, repos=None)
        self.record.with_name(other["uuid"] + ".json").write_text(json.dumps(other))
        result = self.cli("watch", "--selector", "p3", "--timeout", "1", "--json", ok=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Conflicting project assignments", result.stdout)
        self.assertFalse(self.calls.exists())
