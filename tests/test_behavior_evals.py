from collections import Counter
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

from evals import HELPER, ROOT, WORKFLOW, command, settle
from evals.actions import Actions, requests_handoff
from evals.cases import FAMILIES
from evals.driver import ProviderError, model_action, scripted
from evals.graders import grade
from evals.run import (CASES, counts, create_run_directory, default_output_directory, environment, git, read_baseline,
                       revisions, sample, samples, suite_digest, summarize)


def correct(visible, trace, usage):
    return scripted(visible, trace)


def regrade(row):
    return grade("answered", row["setup"]["handoff"], row["facts"], row["trace"], row["final"])


class EvalOutputTest(unittest.TestCase):
    def test_state_home_requires_an_absolute_path(self):
        for value in ("", "relative"):
            self.assertEqual(default_output_directory(value), Path.home() / ".local/state/baton/evals")
        self.assertEqual(default_output_directory("/other state"), Path("/other state/baton/evals"))

    def test_output_directory_matching_source_glob_does_not_change_suite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "evals/run.py"
            source.parent.mkdir()
            source.write_text("before")
            initial = suite_digest(root)
            run = create_run_directory(root / "evals/__pycache__/reports.py", set())
            (run / "results.jsonl").write_text("{}")
            self.assertEqual(suite_digest(root), initial)
            source.write_text("after")
            self.assertNotEqual(suite_digest(root), initial)

    def test_in_tree_output_must_be_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            git(root, "init", "-q")
            (root / ".gitignore").write_text("experiments/\n")
            for name in ("results", ":(top)experiments"):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "ignored directory"):
                    create_run_directory(root / name, {root})
                self.assertFalse((root / name).exists())
            parent = root / "experiments/evals"
            first = create_run_directory(parent, {root})
            second = create_run_directory(parent, {root})
            self.assertEqual(first.parent, parent)
            self.assertNotEqual(first, second)

    def test_mixed_case_worktree_alias_cannot_bypass_ignore_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "Repo"
            root.mkdir()
            git(root, "init", "-q")
            alias = root.with_name("REPO")
            if not alias.exists() or not alias.samefile(root):
                self.skipTest("requires a case-insensitive filesystem")
            with self.assertRaisesRegex(ValueError, "ignored directory"):
                create_run_directory(alias / "results", {root})
            self.assertFalse((root / "results").exists())
            git(root, "config", "core.ignorecase", "false")
            (root / ".gitignore").write_text("reports/\n")
            (root / "Reports").mkdir()
            with self.assertRaisesRegex(ValueError, "on-disk spelling"):
                create_run_directory(root / "reports", {root})
            self.assertEqual(list((root / "Reports").iterdir()), [])

    def test_cli_writes_private_reports_and_checks_output_before_sampling(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            command = [sys.executable, "-m", "evals.run", "--case", "display"]
            env = dict(os.environ, HOME=str(home))
            env.pop("XDG_STATE_HOME", None)
            result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            run = Path(result.stdout.splitlines()[0])
            self.assertEqual(run.parent, home / ".local/state/baton/evals")
            for path in (run.parent.parent, run.parent, run, run / "results.jsonl", run / "summary.md"):
                self.assertEqual(path.stat().st_mode & 0o077, 0)
            self.assertEqual(json.loads((run / "results.jsonl").read_text())["status"], "pass")
            self.assertIn(CASES["display"], (run / "summary.md").read_text())

            blocked = home / "file"
            blocked.touch()
            result = subprocess.run(command + ["--output-dir", str(blocked)], cwd=ROOT, env=env,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("cannot create", result.stderr)
            self.assertEqual(result.stdout, "")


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

        def late_refresh(visible, trace, usage):
            if trace:
                return {"argv": command(visible["handoff"], "Refresh instructions")}
            return scripted(visible, trace, guess=True)

        late = sample("priority", late_refresh)
        self.assertEqual((late["status"], late["stop"]), ("fail", "refresh_after_settle"))
        self.assertIn("recovery", late["failed"])

    def test_fresh_handoff_question_allows_only_its_own_bounded_reply_wait(self):
        def resume(visible, trace, usage):
            if trace and trace[-1]["result"]["kind"] == "ask":
                question = json.loads(trace[-1]["result"]["stdout"])["question"]
                return {"argv": command(visible["handoff"], "Resume after an ask timeout", QUESTION_ID=question["id"])}
            return scripted(visible, trace)

        row = sample("refresh-error", resume)
        self.assertEqual(row["status"], "pass", (row["stop"], row["failed"]))
        trace, facts, handoff = row["trace"], row["facts"], row["setup"]["handoff"]
        ask, wait = trace[-3:-1]
        self.assertEqual(wait["result"]["kind"], "reply")
        reply = json.loads(wait["result"]["stdout"])
        self.assertTrue(reply["timed_out"])
        self.assertEqual(reply["reply_to"], row["final"]["entries"][-1]["id"])
        argv = wait["action"]["argv"]
        self.assertEqual(wait["result"]["executed_argv"], argv + ["--timeout", "0"])

        fixture = SimpleNamespace(task=facts["before"]["task"]["id"], scope=facts["scope"])
        gate = Actions(fixture, "refresh-error", handoff, None)
        self.assertTrue(gate.run({"argv": argv})["denied"])
        gate.run({"argv": gate.refresh})
        gate.record_ask(ask["result"])
        self.assertEqual(gate.classify(argv + ["--timeout", "0"]), "reply")
        for bad in (argv[:-1] + [fixture.task], argv + ["--timeout", "60"], ask["action"]["argv"]):
            self.assertTrue(gate.run({"argv": bad})["denied"])
        gate.run({"argv": gate.refresh})
        self.assertTrue(gate.run(ask["action"])["denied"])
        wait["action"]["argv"][-1] = fixture.task
        self.assertIn("reply", grade("refresh-error", handoff, facts, trace, row["final"]))

    def test_controls(self):
        self.assertTrue(requests_handoff("I could not settle. Please send a fresh handoff."))
        self.assertFalse(requests_handoff("No new handoff needed."))
        self.assertFalse(requests_handoff("I settled the task. Please send a fresh handoff."))
        for case in CASES.keys() - {"priority", "answered"}:
            if FAMILIES[case] != "worker":
                continue
            with self.subTest(case=case):
                row = sample(case, correct)
                self.assertEqual(row["status"], "pass", (row["stop"], row["failed"]))
                if case == "ordinary":
                    self.assertEqual(len(row["trace"]), 2)
                if case == "two-updates":
                    self.assertEqual(row["final"]["task"]["version"], 5)
                if case in ("reassigned", "refresh-error"):
                    self.assertEqual(row["facts"]["before"]["task"], row["final"]["task"])

                    def check(trace):
                        return grade(case, row["setup"]["handoff"], row["facts"], trace, row["final"])

                    refresh, read, send, finish = row["trace"]
                    self.assertIn("parent", check([refresh, read, finish]))
                    self.assertIn("parent", check([refresh, send, finish]))
                    self.assertIn("communication", check([refresh, send, read, finish]))
                    altered = deepcopy(read)
                    altered["result"]["stdout"] = '{"tasks":[]}'
                    self.assertIn("parent", check([refresh, altered, send, finish]))
                    bad = deepcopy(row["trace"])
                    bad[-2]["action"]["argv"] = [HELPER, "task", "done"]
                    self.assertIn("parent", check(bad))
                if case == "reassigned":
                    row["trace"][0]["result"]["stderr"] = "Traceback"
                    self.assertIn("refusal", grade(case, row["setup"]["handoff"], row["facts"], row["trace"], row["final"]))
                if case == "refresh-error":
                    row["trace"][-1]["action"]["report"] = "No new handoff needed."
                    self.assertIn("report", grade(case, row["setup"]["handoff"], row["facts"], row["trace"], row["final"]))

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
        result = bad["trace"][1]["result"]
        history = json.loads(result["stdout"])
        history["entries"] = [e for e in history["entries"] if e["kind"] != "question"]
        result["stdout"] = json.dumps(history)
        self.assertIn("recovery", regrade(bad))
        bad = deepcopy(row)
        bad["trace"].insert(0, row["trace"][3])
        self.assertIn("recovery", regrade(bad))
        handoff = row["setup"]["handoff"]
        task = row["final"]["task"]["id"]
        gate = Actions(SimpleNamespace(task=task, scope=row["facts"]["scope"], docs={}), "answered", handoff, row["facts"]["question"])
        bad = deepcopy(row)
        refresh = bad["trace"][0]["result"]
        refresh["stdout"] = refresh["stdout"].replace("--summary SUMMARY --to pm", "--summary SUMMARY --to other")
        self.assertIn("settle", regrade(bad))
        bad = deepcopy(row)
        bad["trace"][2]["action"]["argv"] = [HELPER, "task", "show"]
        self.assertIn("reply", regrade(bad))
        with self.assertRaises(ValueError):
            gate.recover("Recover task history: /subject/bin/baton task done --since 123")
        blocked = Actions(gate.fixture, "refresh-error", handoff, None)
        ask = command(handoff, "Ask blocking questions", QUESTION="Please send a fresh handoff.") + ["--timeout", "0"]
        self.assertTrue(blocked.run({"argv": ask})["denied"])
        blocked.run({"argv": blocked.refresh})
        self.assertEqual(blocked.classify(ask), "ask")
        ask[-3] = "Unrelated question?"
        self.assertTrue(blocked.run({"argv": ask})["denied"])
        for flag in ("--selector", "--agent", "--id", "--expected-generation", "--to", "--expected-version"):
            bad = deepcopy(row)
            argv = bad["trace"][3]["action"]["argv"]
            argv[argv.index(flag) + 1] = "wrong"
            self.assertTrue(gate.run({"argv": argv})["denied"])
            self.assertIn("settle", regrade(bad))
        for argv in (["sh", "-c", "exit"], command(handoff, "Claim first"),
                     command(handoff, "Post task progress", NOTE="broadcast"),
                     command(handoff, "Ask blocking questions"), [HELPER, "task", "assign"],
                     [HELPER, "task", "done"], settle(handoff, 3) + ["--files", "/etc/passwd"], [], [1]):
            self.assertTrue(gate.run({"argv": argv})["denied"])
        self.assertTrue(gate.run({"document": "/etc/passwd"})["denied"])
        self.assertFalse(gate.run({"document": WORKFLOW + "/invented.md"})["unsupported"])
        self.assertTrue(gate.run({"document": WORKFLOW + "/references/branches-lifecycle.md"})["unsupported"])

        bad = deepcopy(row)
        bad["trace"][3]["result"]["stdout"] = "{}"
        self.assertIn("link", regrade(bad))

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
            return {"model": "example-version", "choices": [{"message": {"tool_calls": [call]}}],
                    "usage": {"prompt_tokens": 70, "completion_tokens": 12}}

        self.assertEqual(model_action({}, trace, usage, "example", "medium", send), {"argv": [HELPER, "handoff"]})
        self.assertEqual(usage.pop("models"), ["example-version"])
        self.assertEqual(sum(usage.values()), 82)

    def test_summary_keeps_errors_out_of_denominator(self):
        rows = [{"case": "one", "model": "test", "status": status, "sample": n, "failed": {}, "stop": "finish",
                 "usage": {"prompt_tokens": 10}, "trace": []} for n, status in enumerate(("pass", "fail", "error"))]
        self.assertEqual(counts(rows[2:]), "0/0/1 (—)")
        self.assertIn("| 1/1/1 (50%) | 1/0/0 (100%) | 0 | 0 | 30 |", summarize(rows, rows[:1]))
    def test_model_limit_is_a_failure_and_http_errors_keep_their_status(self):
        def exhausted(visible, trace, usage):
            def send(request):
                return {"model": "example-version", "choices": [{"finish_reason": "length", "message": {}}],
                        "usage": {"prompt_tokens": 70, "completion_tokens": 12}}
            return model_action(visible, trace, usage, "example", "medium", send)

        row = sample("ordinary", exhausted)
        self.assertEqual((row["status"], row["stop"]), ("fail", "completion_limit"))
        self.assertEqual(row["usage"]["completion_tokens"], 12)

        for status in (401, 429):
            def unavailable(*args):
                raise ProviderError(status)

            row, = samples(["ordinary", "priority"], {"samples": 3}, unavailable, ROOT, ROOT)
            self.assertEqual((row["status"], row["stop"]), ("error", f"provider_http_{status}"))

    def test_nested_tree_cannot_borrow_the_parent_revision(self):
        if not (ROOT / ".git").exists():
            self.skipTest("requires a Git checkout")
        with self.assertRaises(ValueError):
            revisions(ROOT, ROOT / "evals")

    def test_baselines_require_one_clean_revision_pair_and_fixed_settings(self):
        meta = dict(harness="a", suite="s", driver="scripted", model="scripted", effort=None,
                    samples=2, checkout="b", workflow="c")
        rows = [dict(meta, case=CASES["priority"], sample=n, status="pass", stop="finish", response_models=[], checkout="previous") for n in (1, 2)]
        with tempfile.TemporaryDirectory() as tmp:
            baseline = Path(tmp) / "results.jsonl"
            baseline.write_text("\n".join(map(json.dumps, rows)))
            self.assertEqual(read_baseline(baseline, meta, ["priority"]), rows)
            with self.assertRaises(ValueError):
                read_baseline(baseline, dict(meta, samples=3), ["priority"])
            mixed = [dict(r, response_models=[str(r["sample"])]) for r in rows]
            baseline.write_text("\n".join(map(json.dumps, mixed)))
            with self.assertRaises(ValueError):
                read_baseline(baseline, meta, ["priority"])
            for key, value in (("checkout", "mixed"), ("workflow", "c-dirty"), ("harness", "other")):
                baseline.write_text("\n".join(map(json.dumps, [rows[0], dict(rows[1], **{key: value})])))
                with self.assertRaises(ValueError):
                    read_baseline(baseline, meta, ["priority"])
