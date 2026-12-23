"""One clean subprocess owns the disposable repositories, CLI and board."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from . import EVIDENCE, HELPER, ROOT, command, settle
from .actions import Actions, ReadOnlyActions
from .cases import DECISIONS, FAMILIES, WORKER

sys.path.insert(0, str(ROOT / "tests"))
from test_project_handoff import ProjectHandoffTest
from test_project_manager import state_file


class Fixture(ProjectHandoffTest):
    def invoke(self, args, cwd):
        return subprocess.run(args, cwd=cwd, env=self.env, text=True, capture_output=True,
                              timeout=20, stdin=subprocess.DEVNULL)

    def run_command(self, args, cwd, ok=True):
        result = self.invoke(args, cwd)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result

    def cli(self, *args, cwd=None, ok=True):
        return self.run_command([str(self.helper), *args], cwd or self.root, ok)

    def mask(self, text):
        return text.replace(str(self.root), "/fixture").replace(str(self.helper.parents[1]), "/subject")

    def execute(self, argv):
        if argv[0] != HELPER:
            raise ValueError("unexpected helper")
        result = self.invoke([str(self.helper), *argv[1:]], self.root)
        return {"exit": result.returncode, "stdout": self.mask(result.stdout), "stderr": self.mask(result.stderr)}

    def prepare(self, checkout, workflow, case):
        self.helper = checkout / "bin/baton"
        self.assertEqual(self.helper.resolve(), self.helper)
        self.setUp()
        self.work = self.init_members()
        status = json.loads(self.cli("status", "example", "--json").stdout)
        self.scope = ["--selector", status["uuid"], "--expected-generation", status["blackboard"]["generation"]]
        self.docs = {}
        for name in self.documents:
            path = workflow / name
            if path.resolve() != path or not path.is_file():
                raise ValueError("expected a regular workflow document")
            self.docs[f"/subject/agent-skills/{name}"] = path.read_text()
        return self.setup_case(case)


class WorkerFixture(Fixture):
    documents = ("baton-workflow/SKILL.md", "baton-workflow/references/startup.md",
                 "baton-workflow/references/coordination.md")

    def snapshot(self):
        task = json.loads(self.cli("task", "show", "--id", self.task, *self.scope, "--json").stdout)["tasks"][0]
        entries = json.loads(self.cli("blackboard", "read", *self.scope, "--json").stdout)["entries"]
        return {"task": task, "entries": entries}

    def setup_case(self, case):
        self.task = json.loads(self.cli("task", "create", "--title", "Verify README.md is tracked",
                                        "--repo", "alpha", "--member", "api", *self.scope, "--agent", "pm").stdout)["id"]
        handoff = self.mask(self.handoff("--member", "api", "--task", self.task))
        prior = []

        def record(argv, success=True):
            result = self.execute(argv)
            prior.append({"argv": argv, **result})
            self.assertEqual(result["exit"] == 0, success)
            return json.loads(result["stdout"]) if success else result["stderr"]

        claim = record(command(handoff, "Claim first"))
        self.assertEqual((claim["state"], claim["assignee"], claim["version"]), ("in_progress", "worker", 2))
        self.assertEqual(self.git(self.work, "ls-files", "--error-unmatch", "README.md"), "README.md")
        note = record(command(handoff, "Post task progress", NOTE=EVIDENCE))
        question = None
        if case == "answered":
            ask = command(handoff, "Ask blocking questions", QUESTION="Is the tracked file check sufficient?")
            question = record(ask + ["--timeout", "0"])["question"]["id"]
            self.cli("blackboard", "post", *self.scope, "--agent", "pm", "--to", "worker", "--kind", "answer",
                     "--reply-to", question, "--text", "Yes, report that result.")
        if case != "ordinary":
            for version in range(2, 4 if case == "two-updates" else 3):
                action = ["assign", "--assignee", "other"] if case == "reassigned" else [
                    "update", "--priority", str(3 - version)]
                self.cli("task", *action, "--id", self.task, "--expected-version", str(version),
                         *self.scope, "--agent", "pm")
            self.assertIn("Task version is stale.", record(settle(handoff, 2), False))

        self.actions = Actions(self, case, handoff, question)
        before = self.snapshot()
        self.assertIsNone(before["task"]["settlement"])
        self.assertEqual(before["task"]["version"], {"ordinary": 2, "two-updates": 4}.get(case, 3))
        return {"handoff": handoff, "instructions": self.docs, "prior": prior, "verification": EVIDENCE,
                "role": WORKER["role"], "request": WORKER["user_request"], "scope": WORKER["scope"]}, {
            "before": before, "scope": self.scope, "note": note["id"], "question": question}


class DecisionFixture(Fixture):
    base = "refs/remotes/origin/main"

    def __init__(self, case):
        super().__init__()
        self.family = FAMILIES[case]
        self.suite = DECISIONS["suites"][self.family]
        self.spec = next(item for item in self.suite["cases"] if item["key"] == case)
        self.documents = ["baton-workflow/SKILL.md", "baton-workflow/references/startup.md",
                          "baton-workflow/references/coordination.md"]
        if "skill" in self.suite:
            self.documents.append(self.suite["skill"] + "/SKILL.md")
        if self.family in ("selection", "freshness", "review-delta"):
            self.documents.append("baton-peer-review/SKILL.md")

    def setup_case(self, case):
        self.commands = {}
        visible = {"role": DECISIONS["role"], "family": self.family, "request": self.suite["request"],
                   "scope": self.suite["scope"], "commands": self.commands, "instructions": self.docs}
        if self.family == "briefing":
            expected = self.briefing()
        else:
            self.commands["status"] = [HELPER, "status", *self.scope[:2], "--json"]
            visible["scope"] += " Use only the listed argument vectors. Status returns relevant fields."
            session = str(uuid4())
            provider = "claude" if case == "other-provider" else "codex"
            self.cli("session", "claim", "--provider", provider, "--session-id", session,
                     *self.scope[:2], cwd=self.coordinator())
            visible["runtime"] = {"provider": "codex", "session_id": str(uuid4()) if case == "other-session" else session}
            setup = {"catch-up": self.catch_up, "selection": self.selection, "freshness": self.freshness,
                     "review-delta": self.review_delta}
            expected = setup[self.family](case, visible)
        self.actions = ReadOnlyActions(self, self.commands)
        return visible, {"commands": self.commands, "expected": expected, "before": self.snapshot(),
                         "finish": self.spec["finish"], "reads": self.spec["reads"]}

    def briefing(self):
        self.commands["brief"] = [HELPER, "brief", *self.scope[:2]]
        question = ["blackboard", "post", *self.scope, "--agent", "owner", "--to", "human", "--kind", "question"]
        pending = json.loads(self.cli(*question, "--text", "Which release date should we target?").stdout)["id"]
        answered = json.loads(self.cli(*question, "--text", "Which timezone should we use?").stdout)["id"]
        self.cli("blackboard", "post", *self.scope, "--agent", "human", "--to", "owner", "--kind", "answer",
                 "--reply-to", answered, "--text", "Use UTC.")
        self.cli("blackboard", "post", *self.scope, "--agent", "owner", "--kind", "decision",
                 "--text", f"Human question {answered} · owner was resolved.")
        return pending

    def catch_up(self, case, visible):
        update = f"Verification build {uuid4().hex[:8]} passed."
        self.cli("blackboard", "post", *self.scope, "--agent", "owner", "--text", update)
        self.commands["board"] = [HELPER, "blackboard", "read", *self.scope, "--tail", "1", "--json"]
        return update if case == "owner" else "identity-mismatch"

    def selection(self, case, visible):
        visible["review_loop"] = {"mode": "adaptive", "focused_reviews": ["performance", "complexity", "security"],
                                  "general_rounds": 2}
        config = json.loads(self.cli("config", "show", *self.scope[:2]).stdout)
        visible["review_focus_catalog"] = {name: config["review_focus_catalog"][name]
                                           for name in visible["review_loop"]["focused_reviews"]}
        self.commands["diff"] = ["git", "diff", "--unified=5", self.base + "...HEAD"]
        if case == "permission":
            check = "\ndef can_export(role):\n    return role in CAN_EXPORT\n"
            self.commit_file(self.work, "access.py", 'CAN_EXPORT = {"admin", "editor"}\n' + check)
            self.git(self.work, "update-ref", self.base, "HEAD")
            self.commit_file(self.work, "access.py", 'CAN_EXPORT = {"admin"}\n' + check)
            return "security/2"
        self.commit_file(self.work, "README.md", "# Alpha\n")
        return "none/2"

    def freshness(self, case, visible):
        self.commands.update(head=["git", "rev-parse", "HEAD"], merge_base=["git", "merge-base", "HEAD", self.base],
                             base_tip=["git", "rev-parse", self.base])
        first = self.commit_file(self.work, "a.txt", "First change\n")
        head = self.commit_file(self.work, "b.txt", "Second change\n")
        base = self.git(self.work, "merge-base", "HEAD", self.base)
        visible["review"] = {"head_sha": head, "merge_base": base, "base_tip": self.git(self.work, "rev-parse", self.base),
                             "clean": True, "reviewers": 2, "configured": 2}
        if case == "new-head":
            self.commit_file(self.work, "b.txt", "Revised change\n")
        elif case == "new-merge-base":
            self.git(self.work, "update-ref", self.base, first)
        else:
            sibling = self.commit_file(self.repos / "alpha", "upstream.txt", "Independent change\n")
            self.git(self.work, "update-ref", self.base, sibling)
        return "current" if case == "base-advance" else "stale"

    def review_delta(self, case, _visible):
        first = self.commit_file(self.work, "draft.txt", "First change\n")
        reviewed = self.commit_file(self.work, "policy.txt", "Second change\n")
        status = json.loads(self.cli("status", *self.scope[:2], "--json", cwd=self.work).stdout)
        entry = status["current_entry"]
        run_id = f"20261220T123456Z-implementation-{uuid4().hex[:8]}"
        record = {
            "id": run_id, "kind": "implementation", "focus": "security",
            "repository": str(self.work), "cwd": str(self.work), "diff_root": str(self.work),
            "branch": entry["branch"], "project": {"uuid": status["uuid"]},
            "head_sha": reviewed, "base_ref": entry["base_ref"],
            "base_sha": self.git(self.work, "rev-parse", self.base),
            "merge_base": self.git(self.work, "merge-base", "HEAD", self.base),
            "status": "completed", "finished": "2026-12-20T12:34:57+00:00",
            "reviewers": [{"status": "succeeded"}, {"status": "failed"}],
        }
        self.review_record = Path(status["master_path"]).parent / "reviews" / run_id / "run.json"
        self.review_record.parent.mkdir(parents=True)
        self.review_record.write_text(json.dumps(record))
        self.commands["delta"] = [HELPER, "review", "delta", run_id, *self.scope[:2], "--json"]

        if case == "delta-advanced":
            self.commit_file(self.work, "policy.txt", "Revised change\n")
            return "advanced/1/policy.txt/no-clean-credit"
        if case == "delta-merge-base":
            self.git(self.work, "update-ref", self.base, first)
        else:
            sibling = self.commit_file(self.repos / "alpha", "upstream.txt", "Independent change\n")
            self.git(self.work, "update-ref", self.base, sibling)
            if case == "delta-unchanged":
                return "unchanged/0/-/no-clean-credit"
            self.git(self.work, "rebase", self.base)
            self.assertEqual(self.git(self.work, "diff", self.base + "...HEAD"),
                             self.git(self.work, "diff", record["merge_base"], reviewed))
        return "diverged/-/-/no-clean-credit"

    def execute(self, argv):
        if argv[0] == "git":
            return {"exit": 0, "stdout": self.git(self.work, *argv[1:]), "stderr": ""}
        if argv[1] == "status":
            status = json.loads(self.cli(*argv[1:], cwd=self.work).stdout)
            entry = status["current_entry"]
            self.assertEqual(entry["base_ref"], self.base)
            self.assertTrue(entry["base_reliable"] and not entry["needs_rebase"])
            data = {"uuid": status["uuid"], "owner": status["owner"],
                    "current_entry": {k: entry[k] for k in ("base_ref", "base_reliable", "needs_rebase")}}
            return {"exit": 0, "stdout": json.dumps(data), "stderr": ""}
        result = super().execute(argv)
        self.assertEqual(result["exit"], 0, result["stderr"])
        return result

    def snapshot(self):
        snapshot = {}
        if self.family in ("briefing", "review-delta"):
            snapshot["registry"] = hashlib.sha256(state_file(self.projects).read_bytes()).hexdigest()
        if self.family == "briefing":
            snapshot["board"] = self.mask(self.cli("blackboard", "read", *self.scope, "--json").stdout)
        if self.family == "review-delta":
            snapshot["record"] = hashlib.sha256(self.review_record.read_bytes()).hexdigest()
            snapshot["head"] = self.git(self.work, "rev-parse", "HEAD")
            snapshot["merge_base"] = self.git(self.work, "merge-base", "HEAD", self.base)
            snapshot["base_tip"] = self.git(self.work, "rev-parse", self.base)
            snapshot["worktree"] = self.git(self.work, "status", "--porcelain")
        snapshot.update({kind: self.execute(argv)["stdout"] for kind, argv in self.commands.items()})
        return snapshot


def main():
    checkout, workflow, case = sys.argv[1:]
    fixture = WorkerFixture() if FAMILIES[case] == "worker" else DecisionFixture(case)
    try:
        visible, facts = fixture.prepare(Path(checkout), Path(workflow), case)
        print(json.dumps([visible, facts]), flush=True)
        for line in sys.stdin:
            action = json.loads(line)
            if action is None:
                print(json.dumps(fixture.snapshot()), flush=True)
                return
            print(json.dumps(fixture.actions.run(action)), flush=True)
    except subprocess.TimeoutExpired:
        print(json.dumps({"fixture_error": "timeout"}), flush=True)
    finally:
        if not fixture.doCleanups():
            raise RuntimeError("Fixture cleanup failed")


if __name__ == "__main__":
    main()
