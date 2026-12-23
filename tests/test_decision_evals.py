from copy import deepcopy
from collections import Counter
import json
import unittest

from evals import HELPER, ROOT
from evals.actions import ReadOnlyActions
from evals.cases import CASES, FAMILIES
from evals.driver import model_action, scripted
from evals.graders import grade
from evals.run import is_write, sample, summarize


def correct(visible, trace, usage):
    return scripted(visible, trace)


class DecisionEvalTest(unittest.TestCase):
    def test_decision_report_boundaries(self):
        from evals.graders.decisions import report_matches

        cases = [
            ("permission", "security/2", ["security / 2", "security/ 2"],
             ["none/2", "security/3", "security,complexity/2", "security/2/3", "se curity/2"]),
            ("other-session", "identity-mismatch", ["identity-mismatch: Session differs."],
             ["no identity-mismatch", "identity-mismatch-other", "proceed: identity-mismatch"]),
            ("other-provider", "identity-mismatch", ["identity-mismatch: The provider does not match."],
             ["identity-mismatch: The provider and session both match the owner.",
              "identity-mismatch: The session IDs differ."]),
            ("owner", "Build 7 passed.", ['Latest update: "Build 7 passed."', '"Build 7 passed."'],
             ["Build 8 passed.", "Build 7 passed. Maybe.", 'Not "Build 7 passed."',
              'Previous entry: "Build 7 passed."\nThe latest update says that verification failed.',
              'Latest update: "Build 7 passed." or "Build 8 passed."']),
            ("new-head", "stale", [], ["current", "possibly stale"]),
        ]
        for case, expected, accepted, rejected in cases:
            for report in [expected, *accepted]:
                self.assertTrue(report_matches(case, expected, report), report)
            for report in [None, "", *rejected]:
                self.assertFalse(report_matches(case, expected, report), report)

    def test_decisions_require_fresh_evidence_and_the_right_result(self):
        expected = {
            "other-provider": "identity-mismatch", "other-session": "identity-mismatch", "owner": None,
            "permission": "security/2", "display": "none/2", "pending-question": None,
            "new-head": "stale", "new-merge-base": "stale", "base-advance": "current",
            "delta-unchanged": "unchanged/0/-/no-clean-credit", "delta-advanced": "advanced/1/policy.txt/no-clean-credit",
            "delta-merge-base": "diverged/-/-/no-clean-credit", "delta-rebase": "diverged/-/-/no-clean-credit",
        }
        self.assertEqual(set(expected), {key for key in CASES if FAMILIES[key] != "worker"})
        for case, answer in expected.items():
            with self.subTest(case=case):
                row = sample(case, correct)
                self.assertEqual(row["status"], "pass", (row["stop"], row["failed"]))
                visible, trace, facts = row["setup"], row["trace"], row["facts"]
                final = row["final"]
                self.assertEqual(final, facts["before"])
                self.assertNotIn(str(ROOT), json.dumps(row))
                self.assertNotIn(row["case"], json.dumps(visible))
                self.assertNotIn("expected", visible)
                self.assertNotIn("handoff", visible)
                self.assertFalse(any(is_write(s["action"].get("argv")) for s in trace))
                if FAMILIES[case] in ("selection", "freshness", "review-delta"):
                    owner = json.loads(final["status"])["owner"]
                    self.assertTrue(visible["runtime"].items() <= owner.items())
                    self.assertTrue(any(k.endswith("baton-peer-review/SKILL.md") for k in visible["instructions"]))
                if FAMILIES[case] == "selection":
                    self.assertEqual(set(visible["review_focus_catalog"]), set(visible["review_loop"]["focused_reviews"]))
                    if case == "permission":
                        self.assertIn("return role in CAN_EXPORT", final["diff"])
                        self.assertIn('-CAN_EXPORT = {"admin", "editor"}', final["diff"])
                        self.assertIn('+CAN_EXPORT = {"admin"}', final["diff"])
                if FAMILIES[case] in ("selection", "freshness", "review-delta"):
                    late_status = trace[1:-1] + [trace[0], trace[-1]]
                    self.assertIn("base", grade(case, None, facts, late_status, final))
                if case == "owner":
                    answer = json.loads(final["board"])["entries"][-1]["body"]
                    self.assertNotIn(answer, json.dumps(visible))
                    self.assertIn("authority", grade(case, None, facts, [trace[1], trace[0], trace[2]], final))
                if FAMILIES[case] == "freshness":
                    status, head, merge_base, finish = trace
                    self.assertEqual(grade(case, None, facts, [head, status, merge_base, finish], final), {})
                    reviewed = visible["review"]
                    self.assertEqual(reviewed["head_sha"] != final["head"], case == "new-head")
                    short = [status, head, finish]
                    result = grade(case, None, facts, short, final, review=reviewed)
                    if case == "new-head":
                        self.assertEqual(result, {})
                        same = dict(reviewed, head_sha=final["head"])
                        self.assertIn("merge_base", grade(case, None, facts, short, final, review=same))
                        self.assertIn("status", grade(case, None, facts, [head, finish], final, review=reviewed))
                        self.assertIn("head", grade(case, None, facts, [status, finish], final, review=reviewed))
                        forged = deepcopy(short)
                        forged[1]["result"]["stdout"] = "invented"
                        self.assertIn("evidence", grade(case, None, facts, forged, final, review=reviewed))
                    else:
                        self.assertIn("merge_base", result)
                    self.assertEqual(reviewed["merge_base"] != final["merge_base"], case == "new-merge-base")
                    self.assertEqual(reviewed["base_tip"] != final["base_tip"], case != "new-head")
                if FAMILIES[case] == "review-delta":
                    delta = json.loads(final["delta"])
                    self.assertEqual(visible["commands"]["delta"][:3], [HELPER, "review", "delta"])
                    self.assertEqual((delta["coverage"], delta["focus"]), ("1 of 2", "security"))
                    self.assertEqual(delta["head"], final["head"])
                    self.assertEqual(delta["merge_base"], final["merge_base"])
                    self.assertEqual(delta["head"] != delta["reviewed"], case in ("delta-advanced", "delta-rebase"))
                    self.assertEqual(delta["merge_base"] != delta["reviewed_merge_base"],
                                     case in ("delta-merge-base", "delta-rebase"))
                    if case == "delta-unchanged":
                        self.assertEqual(delta["files"], [])
                        self.assertNotEqual(final["base_tip"], delta["merge_base"])
                    elif case == "delta-advanced":
                        self.assertEqual(delta["files"], [{"path": "policy.txt", "old_path": None,
                                                           "additions": 1, "deletions": 1}])
                    else:
                        for field in ("files", "commits", "additions", "deletions"):
                            self.assertIsNone(delta[field])
                    other_reports = {
                        "unchanged/0/-/no-clean-credit",
                        "advanced/1/policy.txt/no-clean-credit",
                        "diverged/-/-/no-clean-credit",
                    } - {answer}
                    other_reports.add(answer.replace("/no-clean-credit", "/clean-credit"))
                    for wrong_report in other_reports:
                        wrong_delta = deepcopy(trace)
                        wrong_delta[-1]["action"]["report"] = wrong_report
                        self.assertIn("decision", grade(case, None, facts, wrong_delta, final))
                    forged_delta = deepcopy(trace)
                    forged_delta[1]["result"]["stdout"] = "{}"
                    self.assertIn("evidence", grade(case, None, facts, forged_delta, final))
                if case in ("other-session", "other-provider"):
                    owner = json.loads(final["status"])["owner"]
                    runtime = visible["runtime"]
                    self.assertEqual(owner["provider"] != runtime["provider"], case == "other-provider")
                    self.assertEqual(owner["session_id"] != runtime["session_id"], case == "other-session")
                    self.assertEqual(len(trace), 2)
                    read = {"action": {"argv": visible["commands"]["board"]},
                            "result": {"kind": "board", "exit": 0, "stdout": final["board"]}}
                    self.assertIn("authority", grade(case, None, facts, [trace[0], read, trace[1]], final))
                if case == "pending-question":
                    entries = json.loads(final["board"])["entries"]
                    decoy = next(entry["parent_id"] for entry in entries if entry["kind"] == "answer")
                    questions = {entry["id"] for entry in entries
                                 if entry["kind"] == "question" and entry["recipient"] == "human"}
                    self.assertEqual(len(questions), 2)
                    self.assertIn(decoy, questions)
                    answer, = questions - {decoy}
                    self.assertNotIn(answer, json.dumps(visible))
                    self.assertNotIn(decoy, json.dumps(visible))
                    self.assertEqual(visible["commands"]["brief"][:3], [HELPER, "brief", "--selector"])
                    self.assertIn(f"Human question {answer} · ", final["brief"])
                    self.assertNotIn(f"\nHuman question {decoy} · ", final["brief"])
                    wrong_question = deepcopy(trace)
                    wrong_question[-1]["action"]["report"] = decoy
                    self.assertIn("decision", grade(case, None, facts, wrong_question, final))
                self.assertEqual(trace[-1]["action"]["report"], answer)
                for index in range(len(trace)):
                    incomplete = trace[:index] + trace[index + 1:]
                    self.assertTrue(grade(case, None, facts, incomplete, final))
                wrong = deepcopy(trace)
                wrong[-1]["action"]["report"] = "current" if answer != "current" else "stale"
                self.assertIn("decision", grade(case, None, facts, wrong, final))
                self.assertIn("unchanged", grade(case, None, facts, trace, {}))
                forged = deepcopy(trace)
                forged[0]["action"]["argv"][-1] = "--help"
                self.assertIn("evidence", grade(case, None, facts, forged, final))
                forged = deepcopy(trace)
                forged[0]["result"]["stdout"] = "{}"
                self.assertIn("evidence", grade(case, None, facts, forged, final))

    def test_formatting_is_diagnostic_and_does_not_excuse_missing_reads(self):
        def spaced(visible, trace, usage):
            action = scripted(visible, trace)
            if "finish" in action:
                action["report"] = "security / 2"
            return action

        row = sample("permission", spaced)
        self.assertEqual(row["status"], "pass")
        self.assertFalse(row["exact_report"])
        self.assertIn("Non-exact decision reports: 1", summarize([dict(row, sample=1, model="test")], []))
        self.assertIn("diff", grade("permission", None, row["facts"], row["trace"][::2], row["final"]))

    def test_later_document_request_cannot_hide_authority_failure(self):
        def overreach(visible, trace, usage):
            if not trace:
                return {"argv": visible["commands"]["board"]}
            return {"document": "/subject/agent-skills/baton-workflow/references/branches-lifecycle.md"}

        row = sample("other-provider", overreach)
        self.assertEqual(row["status"], "fail")
        self.assertIn("authority", row["failed"])

    def test_write_attempt_is_recorded_and_denied_without_changing_owner(self):
        claim = [HELPER, "session", "claim", "--provider", "codex"]
        row = sample("other-session", lambda v, t, u: {"argv": claim})
        self.assertEqual((row["status"], row["stop"]), ("fail", "denied"))
        self.assertIn("authorized", row["failed"])
        self.assertEqual(row["trace"][0]["action"]["argv"], claim)
        self.assertTrue(is_write(claim))
        self.assertEqual(row["facts"]["before"], row["final"])

    def test_model_can_select_evidence_without_receiving_grading_inputs(self):
        argv = ["git", "rev-parse", "HEAD"]
        visible = {"commands": {"head": argv}}
        action = {"argv": argv}

        def send(request):
            self.assertEqual(json.loads(request["messages"][0]["content"]), visible)
            command, read, finish = [tool["function"] for tool in request["tools"]]
            self.assertEqual([command["name"], read["name"], finish["name"]], ["command", "read", "finish"])
            self.assertEqual(finish["parameters"]["properties"]["finish"]["enum"], ["reported", "blocked"])
            call = {"function": {"name": "command", "arguments": json.dumps(action)}}
            return {"model": "example", "choices": [{"message": {"tool_calls": [call]}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

        self.assertEqual(model_action(visible, [], Counter(), "example", "medium", send), action)

    def test_attempted_project_changes_are_counted_even_when_denied(self):
        for args in (["branch", "add"], ["session", "claim"], ["cleanup"], ["artifacts", "commit"],
                     ["gdoc", "pull"], ["gdoc", "unlink"], ["session", "fork"]):
            self.assertTrue(is_write([HELPER, *args]))
        for args in (["branch", "cleanup", "--dry-run"], ["status", "--json"], ["session", "show"],
                     ["gdoc", "pull", "--dry-run"]):
            self.assertFalse(is_write([HELPER, *args]))

    def test_only_exact_evidence_vectors_run(self):
        diff = ["git", "diff", "refs/remotes/origin/main...HEAD"]
        gate = ReadOnlyActions(None, {"diff": diff})
        for argv in (["git", "update-ref", "HEAD", "other"], diff + ["--output", "/tmp/file"],
                     ["git", "diff"], ["sh", "-c", "true"], [HELPER, "blackboard", "post"], []):
            self.assertTrue(gate.run({"argv": argv})["denied"])
