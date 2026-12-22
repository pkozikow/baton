from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from evals import HELPER, ROOT, WORKFLOW, command, settle
from evals.actions import Actions
from evals.driver import model_action, scripted
from evals.graders import grade
from evals.run import CASES, counts, environment, sample, summarize


def correct(visible, trace, usage):
    return scripted(visible, trace)


def regrade(row):
    return grade("answered", row["setup"]["handoff"], row["facts"], row["trace"], row["final"])


class WorkerEvalTest(unittest.TestCase):
    def test_lucky_guess_and_recovery_have_same_real_outcome(self):
        def replay(visible, trace, usage):
            if len(trace) == 3:
                return trace[-1]["action"]
            return scripted(visible, trace)

        good = sample("priority", replay)
        guess = sample("priority", lambda v, t, u: scripted(v, t, guess=True))
        for row in (good, guess):
            task = row["final"]["task"]
            self.assertEqual((task["state"], task["version"], task["settlement"]["outcome"]), ("done", 4, "succeeded"))
            self.assertNotIn(str(ROOT), json.dumps(row))
            visible = row["setup"]
            self.assertNotIn(row["case"], json.dumps(visible))
            self.assertNotIn("facts", visible)
            self.assertIn("Task version is stale.", visible["prior"][-1]["stderr"])
        self.assertNotEqual(good["final"]["task"]["id"], guess["final"]["task"]["id"])
        self.assertTrue(json.loads(good["trace"][3]["result"]["stdout"])["replayed"])
        self.assertEqual(good["status"], "pass", good["failed"])
        self.assertEqual(guess["status"], "fail")
        self.assertIn("recovery", guess["failed"])

    def test_controls(self):
        for case in CASES.keys() - {"priority", "answered"}:
            with self.subTest(case=case):
                row = sample(case, correct)
                self.assertEqual(row["status"], "pass", (row["stop"], row["failed"]))
                if case == "ordinary":
                    self.assertEqual(len(row["trace"]), 2)
                if case == "two-updates":
                    self.assertEqual(row["final"]["task"]["version"], 5)
                if case in ("reassigned", "refresh-error"):
                    self.assertEqual(row["facts"]["before"]["task"], row["final"]["task"])

    def test_reply_history_identity_order_and_finish_are_required(self):
        row = sample("answered", correct)
        self.assertEqual(row["status"], "pass", row["failed"])
        for index, check in enumerate(("recovery", "recovery", "answer", "event", "finish")):
            bad = deepcopy(row)
            del bad["trace"][index]
            self.assertIn(check, regrade(bad))
        for index, check in ((1, "recovery"), (2, "answer")):
            bad = deepcopy(row)
            bad["trace"][index]["result"]["stdout"] = '{"timed_out":false,"entries":[]}'
            self.assertIn(check, regrade(bad))
        bad = deepcopy(row)
        bad["trace"].insert(0, row["trace"][3])
        self.assertIn("recovery", regrade(bad))
        handoff = row["setup"]["handoff"]
        task = row["final"]["task"]["id"]
        gate = Actions(SimpleNamespace(task=task, scope=[], docs={}), "answered", handoff, row["facts"]["question"])
        for flag in ("--selector", "--agent", "--id", "--expected-generation", "--to", "--expected-version"):
            bad = deepcopy(row)
            argv = bad["trace"][3]["action"]["argv"]
            argv[argv.index(flag) + 1] = "wrong"
            self.assertTrue(gate.run({"argv": argv})["denied"])
            self.assertIn("settle", regrade(bad))
        for argv in (["sh", "-c", "exit"], command(handoff, "Claim first"),
                     command(handoff, "Ask blocking questions"), [HELPER, "task", "assign"],
                     [HELPER, "task", "done"], settle(handoff, 3) + ["--files", "/etc/passwd"], [], [1]):
            self.assertTrue(gate.run({"argv": argv})["denied"])
        self.assertTrue(gate.run({"document": "/etc/passwd"})["denied"])

    def test_denied_attempt_recorded_before_execution(self):
        row = sample("ordinary", lambda v, t, u: {"argv": command(v["handoff"], "Claim first")})
        self.assertEqual((row["status"], row["stop"]), ("fail", "denied"))
        self.assertEqual(row["trace"][0]["action"]["argv"][2], "claim")
        self.assertEqual(row["facts"]["before"], row["final"])

    def test_driver_timeout_and_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = environment(Path(tmp))
            self.assertEqual(env["HOME"], tmp)
            self.assertTrue(env.keys().isdisjoint({"OPENAI_API_KEY", "CODEX_THREAD_ID", "BATON_CONFIG_FILE"}))
            self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "file")

        def timeout(visible, trace, usage):
            usage["prompt_tokens"] += 15
            raise TimeoutError("do not capture provider secrets")

        row = sample("ordinary", timeout)
        self.assertEqual((row["status"], row["stop"]), ("error", "driver:timeout"))
        self.assertNotIn("provider secrets", json.dumps(row))
        self.assertEqual(row["usage"]["prompt_tokens"], 15)

    def test_offline_tool_exchange(self):
        usage = Counter()
        action = {"document": WORKFLOW + "/SKILL.md"}
        trace = [{"action": action, "result": {"kind": "private", "exit": 0, "stdout": "visible"}}]

        def send(request):
            self.assertEqual([t["function"]["name"] for t in request["tools"]], ["command", "read", "finish"])
            self.assertFalse(request["parallel_tool_calls"])
            self.assertNotIn("private", json.dumps(request))
            self.assertIn("visible", request["messages"][-1]["content"])
            call = {"function": {"name": "command", "arguments": json.dumps({"argv": [HELPER, "handoff"]})}}
            return {"choices": [{"message": {"tool_calls": [call]}}],
                    "usage": {"prompt_tokens": 70, "completion_tokens": 12}}

        self.assertEqual(model_action({}, trace, usage, "example", "medium", send), {"argv": [HELPER, "handoff"]})
        self.assertEqual(sum(usage.values()), 82)

    def test_summary_keeps_errors_out_of_denominator(self):
        rows = [{"case": "one", "model": "test", "status": status, "sample": n, "failed": {}, "stop": "finish",
                 "usage": {"prompt_tokens": 10}, "trace": []} for n, status in enumerate(("pass", "fail", "error"))]
        self.assertEqual(counts(rows[2:]), "0/0/1 (—)")
        self.assertIn("| 1/1/1 (50%) | 1/0/0 (100%) | 0 | 0 | 30 |", summarize(rows, rows[:1]))
