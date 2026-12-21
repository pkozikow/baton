import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from baton.pr_monitor import Tracker


HEAD = "a" * 40
NEW_HEAD = "b" * 40
REPOSITORY = "baton/example"
BRANCH = "baton/develop"
REVIEW = {"id": "review-1", "submittedAt": "2026-12-20T01:00:00Z"}
COMMENT = {"id": "comment-1", "createdAt": "2026-12-20T01:00:00Z"}


def pull(**fields):
    return {"id": "PR-5", "number": 5, "state": "OPEN", "headRefName": BRANCH, "baseRefName": "main",
            "headRefOid": HEAD, "isCrossRepository": False, **fields}


def status(state, *, required=True):
    return {"__typename": "StatusContext", "state": state, "isRequired": required}


def check(state, conclusion, *, required=True):
    return {"__typename": "CheckRun", "status": state, "conclusion": conclusion, "isRequired": required}


def detail(identity, *, sha=None, checks=None, more=False, reviews=(), comments=(), **fields):
    return {
        **identity,
        "repository": {"nameWithOwner": REPOSITORY},
        "mergeable": "MERGEABLE",
        "reviewDecision": None,
        "reviews": {"nodes": list(reviews)},
        "comments": {"nodes": list(comments)},
        "commits": {"nodes": [{"commit": {
            "oid": sha or identity["headRefOid"],
            "statusCheckRollup": {"contexts": {
                "nodes": [] if checks is None else checks,
                "pageInfo": {"hasNextPage": more},
            }},
        }}]},
        **fields,
    }


class PRMonitorTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        fake = self.root / "gh"
        fake.write_text(f"""#!{sys.executable}
from pathlib import Path
import json
import sys

args = sys.argv[1:]
assert args[:4] == ["api", "graphql", "--hostname", "github.com"]
assert args[4] == "-f"
query_kind = "discovery" if "DiscoverPullRequests" in args[5] else "detail"
with Path("calls").open("a") as calls:
    print(query_kind, file=calls)
variables = args[7::2]
if query_kind == "discovery":
    assert variables == ["owner=baton", "repo=example", "branch={BRANCH}"]
else:
    assert len(variables) == 1 and variables[0].startswith("id=PR-")
response = json.loads(Path(query_kind + ".json").read_text())
print(json.dumps(response["body"]))
sys.exit(response["code"])
""")
        fake.chmod(0o700)
        env = patch.dict(os.environ, PATH=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        self.target = {
            "project": "p" * 32, "repo": "example", "branch": BRANCH, "source": self.root,
            "repository": f"github.com/{REPOSITORY}", "tip": HEAD, "member": "child", "base": "main",
        }
        self.tracker = Tracker()

    def response(self, query, body, code=0):
        path = self.root / f"{query}.json"
        path.write_text(json.dumps({"code": code, "body": body}))

    def discovery(self, pulls, *, more=False):
        self.response("discovery", {"data": {"repository": {
            "nameWithOwner": REPOSITORY,
            "pullRequests": {"nodes": pulls, "pageInfo": {"hasNextPage": more}},
        }}})

    def sample(self, *, budget=2):
        return self.tracker.sample(self.target, time.monotonic() + budget)

    def observe(self, identity, *, discovered=None, **fields):
        self.discovery([identity] if discovered is None else discovered)
        self.response("detail", {"data": {"node": detail(identity, **fields)}})
        return self.sample()

    def test_empty_to_open_and_subsequent_coalesced_events(self):
        self.discovery([pull(isCrossRepository=True), pull(headRefName="other")])
        result = self.sample()
        self.assertTrue(result["usable"])
        self.assertIsNone(result["number"])
        self.assertEqual((self.root / "calls").read_text(), "discovery\n")
        self.assertEqual(self.observe(pull(), checks=[status("PENDING")])["changes"], {"state": [None, "OPEN"]})
        result = self.observe(pull(), checks=[check("COMPLETED", "SUCCESS"), status("ERROR", required=False)],
                              reviews=[REVIEW], comments=[COMMENT], mergeable="CONFLICTING",
                              reviewDecision="CHANGES_REQUESTED")
        self.assertEqual(result["changes"], {
            "checks": ["pending", "passed"],
            "check_failure": [False, True],
            "conflict": [False, True],
            "review_decision": [None, "CHANGES_REQUESTED"],
            "review": [None, {"id": "review-1", "timestamp": REVIEW["submittedAt"]}],
            "comment": [None, {"id": "comment-1", "timestamp": COMMENT["createdAt"]}],
        })
        self.assertEqual(self.sample()["changes"], {})

    def test_new_head_and_same_head_new_base_reset_checks_only(self):
        self.observe(pull(), checks=[status("PENDING")], reviews=[REVIEW], comments=[COMMENT])
        result = self.observe(pull(headRefOid=NEW_HEAD), checks=[status("SUCCESS")], reviews=[], comments=[])
        self.assertEqual(result["changes"], {"head": [HEAD, NEW_HEAD]})
        result = self.observe(pull(headRefOid=NEW_HEAD, baseRefName="stack-parent"),
                              checks=[status("PENDING")], reviews=[REVIEW],
                              comments=[{"id": "comment-2", "createdAt": "2026-12-20T02:00:00Z"}])
        self.assertIn("unexpected base", result["warning"])
        self.assertEqual(set(result["changes"]), {"base", "comment"})
        self.assertEqual(result["checks"], "pending")
        self.assertEqual(result["review"]["id"], "review-1")

    def test_activity_timestamps_never_rewind(self):
        self.observe(pull(), reviews=[REVIEW], comments=[COMMENT])
        self.assertEqual(self.observe(pull())["changes"], {})
        result = self.observe(pull(), reviews=[{"id": "older", "submittedAt": "2026-12-20T00:00:00Z"}],
                              comments=[{"id": "same-time", "createdAt": "2026-12-20T02:00:00+01:00"}])
        self.assertEqual(set(result["changes"]), {"comment"})
        self.assertEqual(result["review"]["id"], REVIEW["id"])
        self.assertEqual(result["comment"]["id"], "same-time")
        self.assertEqual(self.observe(pull(), comments=[COMMENT])["changes"], {})
        result = self.observe(pull(), reviews=[{"id": "newer", "submittedAt": "2026-12-20T12:00:00Z"}])
        self.assertEqual(result["changes"]["review"][1]["id"], "newer")

    def test_partial_check_results_never_establish_success(self):
        for checks, more in (
            ([status("SUCCESS")], True),
            ([status("SUCCESS", required=False)], False),
            ([check("COMPLETED", "SKIPPED")], False),
            ([check("COMPLETED", "CANCELLED")], False),
            ([status("SUCCESS"), status("PENDING")], False),
            ([status("SUCCESS"), status("PENDING", required=None)], False),
        ):
            with self.subTest(checks=checks, more=more):
                self.tracker = Tracker()
                result = self.observe(pull(), checks=checks, more=more)
                self.assertTrue(result["usable"])
                self.assertNotEqual(result["checks"], "passed")
                self.assertEqual(result["changes"], {})

    def test_discovery_detail_race_and_check_commit_mismatch(self):
        self.observe(pull(), checks=[status("PENDING")])
        self.discovery([pull()])
        self.response("detail", {"data": {"node": detail(pull(headRefOid=NEW_HEAD))}})
        result = self.sample()
        self.assertFalse(result["usable"])
        self.assertTrue(result["stale"])
        self.assertEqual(result["changes"], {})
        self.assertEqual(result["head"], HEAD)
        result = self.observe(pull(headRefOid=NEW_HEAD), sha=HEAD, checks=[status("SUCCESS")])
        self.assertTrue(result["usable"])
        self.assertEqual(result["changes"], {"head": [HEAD, NEW_HEAD]})
        self.assertIsNone(result["checks"])
        result = self.observe(pull(headRefOid=NEW_HEAD), checks=[status("SUCCESS")])
        self.assertEqual(result["changes"], {})
        self.assertEqual(result["checks"], "passed")

    def test_absence_never_closes_and_terminal_pr_can_be_replaced(self):
        self.assertEqual(self.observe(pull())["changes"], {})
        self.discovery([])
        missing = self.sample()
        self.assertEqual(missing["state"], "OPEN")
        self.assertEqual(missing["changes"], {})
        closed = pull(state="CLOSED")
        result = self.observe(closed)
        self.assertEqual(result["changes"], {"state": ["OPEN", "CLOSED"]})
        second = pull(id="PR-9", number=9)
        result = self.observe(second, discovered=[second, closed], comments=[COMMENT])
        self.assertEqual(result["changes"], {"state": [None, "OPEN"]})
        self.assertEqual(result["number"], 9)
        self.assertEqual(result["url"], "https://github.com/baton/example/pull/9")

    def test_terminal_pr_at_local_tip_can_appear_after_empty_baseline(self):
        merged = pull(state="MERGED")
        self.assertEqual(self.observe(merged)["changes"], {})
        self.tracker = Tracker()
        self.discovery([pull(id="PR-8", number=8, state="CLOSED", headRefOid=NEW_HEAD)])
        self.assertIsNone(self.sample()["number"])
        self.assertEqual(self.observe(merged)["changes"], {"state": [None, "MERGED"]})

    def test_named_member_dry_run_requires_exact_tip_and_no_open_competitor(self):
        self.observe(pull())
        merged = pull(state="MERGED")
        result = self.observe(merged)
        self.assertEqual(result["changes"], {"state": ["OPEN", "MERGED"]})
        self.assertEqual(result["suggestion"],
                         f"baton branch cleanup example child --selector {self.target['project']} --dry-run")
        self.target["tip"] = NEW_HEAD
        self.assertIsNone(self.observe(merged)["suggestion"])
        self.target["tip"] = HEAD
        competitor = pull(id="PR-9", number=9, baseRefName="other")
        self.assertIsNone(self.observe(merged, discovered=[competitor, merged])["suggestion"])
        self.target["member"] = None
        self.assertIsNone(self.observe(merged)["suggestion"])

    def test_incomplete_and_ambiguous_discovery(self):
        self.discovery([pull()], more=True)
        result = self.sample()
        self.assertFalse(result["usable"])
        self.assertIn("discovery is incomplete", result["warning"])
        self.assertEqual((self.root / "calls").read_text(), "discovery\n")
        self.discovery([pull(), pull(id="PR-9", number=9)])
        result = self.sample()
        self.assertFalse(result["usable"])
        self.assertIn("Multiple open PRs", result["warning"])

    def test_rate_limit_and_unavailable_first_samples_do_not_create_open_event(self):
        self.response("discovery", {"errors": [{"type": "RATE_LIMITED", "message": "secret"}]}, code=1)
        result = self.sample()
        self.assertTrue(result["rate_limited"])
        self.assertNotIn("secret", result["warning"])
        result = self.observe(pull())
        self.assertEqual(result["changes"], {})

    def test_exhausted_deadline_launches_no_command(self):
        self.assertIn("time budget", self.sample(budget=0)["warning"])
        self.assertFalse((self.root / "calls").exists())

    def test_local_tip_change_does_not_create_merge(self):
        merged = pull(state="MERGED", headRefOid=NEW_HEAD)
        self.assertIsNone(self.observe(merged)["number"])
        self.target["tip"] = NEW_HEAD
        row = self.observe(merged)
        self.assertEqual(row["state"], "MERGED")
        self.assertEqual(row["changes"], {})

    def test_partial_sample_hides_unverified_success_and_conflict(self):
        self.observe(pull(), checks=[status("SUCCESS")], mergeable="CONFLICTING")
        row = self.observe(pull(), checks=[status("SUCCESS")], more=True, mergeable="UNKNOWN")
        self.assertIsNone(row["checks"])
        self.assertIsNone(row["conflict"])
        self.assertFalse(row["changes"])
        row = self.observe(pull(), checks=[status("FAILURE")], mergeable="UNKNOWN")
        self.assertEqual(row["changes"]["checks"], ["passed", "failed"])
        self.assertIsNone(row["warning"])
        self.assertIsNone(self.observe(pull(headRefOid=NEW_HEAD), mergeable="UNKNOWN")["conflict"])

    def test_new_terminal_pr_after_close_requires_new_discovery(self):
        old = pull(state="CLOSED")
        recent = pull(id="PR-9", number=9, state="MERGED", headRefOid=NEW_HEAD)
        for already_present in (True, False):
            self.tracker = Tracker()
            self.target["tip"] = HEAD
            self.observe(old, discovered=[old, recent] if already_present else [old])
            self.target["tip"] = NEW_HEAD
            row = self.observe(recent, discovered=[recent, old])
            self.assertEqual(row["number"], 9)
            self.assertEqual(row["changes"], {} if already_present else {"state": [None, "MERGED"]})
            self.assertFalse(self.sample()["changes"])
