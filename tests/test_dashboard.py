"""Focused coverage for the live dashboard and its HTTP boundary."""

from concurrent.futures import ThreadPoolExecutor
import re
import shutil
import threading
import time
import unittest
from unittest.mock import patch

from baton.web import server, views
import test_web as web_fixtures


class DashboardTest(unittest.TestCase):
    setUp = web_fixtures.WebTest.setUp
    run_command = web_fixtures.WebTest.run_command
    git = web_fixtures.WebTest.git
    cli = web_fixtures.WebTest.cli
    make_repo = web_fixtures.WebTest.make_repo
    checkout = web_fixtures.WebTest.checkout
    create = web_fixtures.WebTest.create
    ensure_slot = web_fixtures.WebTest.ensure_slot
    fake_github_cli = web_fixtures.WebTest.fake_github_cli
    serve = web_fixtures.WebTest.serve
    request = web_fixtures.WebTest.request
    page = web_fixtures.WebTest.page
    board_state = web_fixtures.WebTest.board_state

    def test_read_only_fragment_and_old_human_question(self) -> None:
        marker = self.fake_github_cli([])
        self.serve(override=True)
        manager = server.RequestManager()
        manager.load()
        board = manager.board_for(manager.state["projects"]["p3"])
        question = board.post("worker", "Question <script>", "human", kind="question")
        board.post("worker", "Public question", "all", kind="question")
        for number in range(51):
            board.post("worker", f"Update {number}")
        before = self.board_state()
        index = self.page("/")
        self.assertIn('data-attention="/attention"', index)
        self.assertIn(f'<a href="/project/{self.uuid}">example</a>', index)
        self.assertFalse(marker.exists())
        status, headers, body = self.request("/attention", method="HEAD")
        self.assertEqual((status, body, headers["Cache-Control"]), (200, "", "no-store"))
        self.assertFalse(marker.exists())
        fragment = self.page("/attention")
        self.assertNotIn("<!doctype", fragment)
        self.assertEqual(re.findall(r'data-slot="(p\d+)"', fragment), list(views.SLOT_NAMES))
        self.assertIn(">Human</span>", fragment)
        self.assertIn(f'href="/project/{self.uuid}/board#unanswered"', fragment)
        questions = self.page(f"/project/{self.uuid}/board")
        self.assertIn(question["id"], questions.split("Recent posts")[0])
        self.assertIn("Question &lt;script&gt;", questions.split("Recent posts")[0])
        self.assertEqual(before, self.board_state())

    def test_slot_precedence_and_escaping(self) -> None:
        self.serve()
        manager = server.RequestManager()
        manager.load()
        project = manager.state["projects"]["p3"]
        follow_up = {**project, "name": "Passed", "uuid": "a" * 32, "slot": "p1"}
        working = {**project, "name": "Running", "uuid": "b" * 32, "slot": "p2"}
        unknown = {**project, "name": "<Unknown>", "uuid": "c" * 32, "slot": "p4"}
        evidence = {
            self.uuid: {"attention": ["Unanswered question to all"], "human": False, "task_counts": {"open": 2}},
            working["uuid"]: {"working": ["Review running"]},
            unknown["uuid"]: {"unknown": ["Board unavailable"]},
        }
        rows = [
            {"project": self.uuid, "checks": "failed", "state": "OPEN", "url": "javascript:<script>", "number": 2},
            {"project": follow_up["uuid"], "checks": "passed", "state": "OPEN", "latest": {"checks": ["failed", "passed"]},
             "url": "https://github.com/test/alpha/pull/3", "number": 3},
        ]
        page = views.attention_page(manager, [follow_up, unknown, working, project], evidence, rows, [], [],
                                    "2026-12-21T00:00:00+00:00").body
        self.assertEqual(re.findall(r'data-slot="(p\d+)"', page), list(views.SLOT_NAMES))
        self.assertEqual(re.findall(r'data-slot="p\d+" class="dashboard-(\w+)"', page),
                         ["follow_up", "working", "attention", "attention", *(["idle"] * 6)])
        self.assertIn('class="dashboard-legend"', page)
        self.assertIn('Needs attention <b>2</b>', page)
        self.assertIn('Idle <b>6</b>', page)
        self.assertEqual(page.count('aria-expanded="false"'), 4)
        self.assertIn(f'aria-controls="evidence-{self.uuid}"', page)
        self.assertIn(f'<tr id="evidence-{self.uuid}" hidden>', page)
        self.assertIn(">Owner</span>", page)
        self.assertNotIn(">Human</span>", page)
        self.assertIn("2 open", page)
        self.assertIn("CI failed", page)
        self.assertIn("Reported required checks passed", page)
        self.assertIn('&lt;Unknown&gt;', page)
        self.assertIn('href="https://github.com/test/alpha/pull/3"', page)
        self.assertNotIn("javascript:", page)
        idle = views.attention_page(manager, [project], {self.uuid: {}}, [], [], [], "2026-12-21T00:00:00+00:00")
        self.assertIn('data-slot="p3" class="dashboard-idle"', idle.body)
        self.assertIn("No current signal", idle.body)
        self.assertEqual(idle.body.count("Free slot"), 9)

    def test_summary_groups_repeated_signals_and_limits_the_visible_list(self):
        reasons = ["Unanswered question from worker to owner · yesterday"] * 4
        reasons += ["Held task failure · task", "CI failed", "Merge conflict"]
        self.assertEqual(views.slot_summary({"attention": reasons}, "attention"),
                         "Unanswered question ×4 · Held task failure +2 more")

    def test_attention_refuses_cross_origin_and_never_repairs_staging(self) -> None:
        registry = self.projects / ".git" / "baton"
        shutil.rmtree(registry / "v2")
        (registry / "v2.tmp").mkdir()
        self.serve(override=True)
        self.assertEqual(self.request("/attention", headers={"Sec-Fetch-Site": "same-site"})[0], 403)
        self.assertEqual(self.request("/attention", headers={"Host": "example.com"})[0], 403)
        self.assertEqual(self.request("/attention", method="POST")[0], 405)
        body = self.page("/attention")
        self.assertIn("Project registry unavailable", body)
        self.assertNotIn("Free slot", body)
        self.assertFalse((registry / "v2").exists())

    def test_concurrent_tabs_share_registry_and_local_scan(self) -> None:
        self.fake_github_cli([])
        self.serve()
        calls = []
        start = threading.Barrier(3)
        real_load = server.watch.load_projects

        def tracked_load(manager: server.RequestManager) -> list[str]:
            if isinstance(manager, server.RequestManager):
                calls.append(manager.deadline - time.monotonic())
            return real_load(manager)

        def request_attention() -> str:
            start.wait(timeout=8)
            return self.page("/attention")

        with patch.object(server.watch, "load_projects", tracked_load):
            with ThreadPoolExecutor(max_workers=3) as pool:
                pages = list(pool.map(lambda _: request_attention(), range(3)))
        self.assertTrue(all(f"/project/{self.uuid}" in page for page in pages))
        self.assertEqual(len(calls), 1)
        self.assertGreater(calls[0], 4)

    def test_expired_scan_is_served_while_one_refresh_runs(self) -> None:
        dashboard = server.Dashboard(notify=False)
        self.addCleanup(dashboard.close)
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def scan() -> server.LocalSnapshot:
            started.set()
            if not release.wait(5):
                raise TimeoutError()
            return server.LocalSnapshot(None, [], {}, ["Updated"], "after", True)

        dashboard.local = server.LocalSnapshot(None, [], {}, ["Cached"], "before", True)
        with patch.object(dashboard, "scan", side_effect=scan) as calls:
            self.assertIn("Cached", dashboard.show(head=True).body)
            self.assertTrue(started.wait(2))
            dashboard.share_until = 0
            self.assertIn("Cached", dashboard.show(head=True).body)
            self.assertEqual(calls.call_count, 1)
            release.set()
            dashboard.refresh.join(5)
            dashboard.share_until = time.monotonic() + 15
            self.assertIn("Updated", dashboard.show(head=True).body)
            self.assertEqual(calls.call_count, 1)

    def test_registry_outage_keeps_previous_slots_until_recovery(self) -> None:
        dashboard = server.Dashboard(notify=False)
        self.addCleanup(dashboard.close)
        dashboard.local = server.LocalSnapshot(None, [], {}, ["Cached"], "before", True)
        missing = server.LocalSnapshot(None, [], {}, ["Unavailable"], "during", False)
        recovered = server.LocalSnapshot(None, [], {}, ["Recovered"], "after", True)
        with patch.object(dashboard, "scan", side_effect=[missing, recovered]), patch.object(
                dashboard.monitor, "snapshot", return_value=([], [])) as monitor:
            dashboard.show(head=False)
            dashboard.refresh.join(5)
            dashboard.share_until = 0
            page = dashboard.show(head=False).body
            self.assertIn("Cached", page)
            self.assertIn("Local refresh failed", page)
            dashboard.refresh.join(5)
            self.assertEqual([call.kwargs["start"] for call in monitor.call_args_list], [False, False, True])
            page = dashboard.show(head=True).body
            self.assertIn("Recovered", page)
            self.assertNotIn("Local refresh failed", page)

    def test_refresh_failure_preserves_scan_and_shutdown_joins_worker(self) -> None:
        dashboard = server.Dashboard(notify=False)
        self.addCleanup(dashboard.close)
        dashboard.local = server.LocalSnapshot(None, [], {}, ["Cached"], "before", True)
        with patch.object(dashboard, "scan", side_effect=OSError()):
            dashboard.show(head=True)
            dashboard.refresh.join(5)
            page = dashboard.show(head=True).body
            self.assertIn("Local refresh failed", page)
            self.assertIn("Cached", page)
            dashboard.share_until = 0
            dashboard.show(head=True)
            dashboard.close()
            self.assertFalse(dashboard.refresh.is_alive())
            self.assertEqual(dashboard.show(head=True).status, 503)

    def test_out_of_range_local_time(self):
        raw = "0001-01-01T00:00:00+01:00"
        self.assertEqual(views.observed_time(raw), raw)

    def test_registry_lookup_failure_does_not_recommend_initializing(self) -> None:
        self.serve()
        with patch.object(server.watch, "_git", side_effect=server.ProjectError("timeout")):
            page = self.page("/", 503)
        self.assertIn("Project registry unavailable", page)
        self.assertNotIn("not initialized", page)

    def test_deferred_branch_and_uncertain_merge_labels(self) -> None:
        self.assertEqual(views.pr_signals({"deferred": True})[0][0], "working")
        self.assertEqual(views.pr_signals({"state": "MERGED", "member": "child", "warning": "Bad base"}),
                         [("follow_up", "Pull request merged")])

    def test_reviews_report_unreadable_record(self) -> None:
        record = self.directory / "reviews" / "broken" / "run.json"
        record.parent.mkdir(parents=True)
        record.write_text("{")
        self.serve()
        page = self.page(f"/project/{self.uuid}/reviews")
        self.assertIn("Review scan incomplete", page)
        self.assertNotIn("no qualifying review", page)
