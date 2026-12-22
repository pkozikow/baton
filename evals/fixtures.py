"""One clean subprocess owns the disposable repositories, CLI and board."""

import json
from pathlib import Path
import subprocess
import sys

from . import EVIDENCE, HELPER, ROOT, WORKFLOW, command, settle
from .actions import Actions

sys.path.insert(0, str(ROOT / "tests"))
from test_project_handoff import ProjectHandoffTest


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

    def snapshot(self):
        task = json.loads(self.cli("task", "show", "--id", self.task, *self.scope, "--json").stdout)["tasks"][0]
        entries = json.loads(self.cli("blackboard", "read", *self.scope, "--json").stdout)["entries"]
        return {"task": task, "entries": entries}

    def prepare(self, checkout, workflow, case):
        self.helper = checkout / "bin/baton"
        self.assertEqual(self.helper.resolve(), self.helper)
        self.setUp()
        work = self.init_members()
        status = json.loads(self.cli("status", "example", "--json").stdout)
        self.scope = ["--selector", status["uuid"], "--expected-generation", status["blackboard"]["generation"]]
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
        self.assertEqual(self.git(work, "ls-files", "--error-unmatch", "README.md"), "README.md")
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

        self.docs = {}
        for name in ("SKILL.md", "references/startup.md", "references/coordination.md"):
            path = workflow / name
            if path.resolve() != path or not path.is_file():
                raise ValueError("expected a regular workflow document")
            self.docs[f"{WORKFLOW}/{name}"] = path.read_text()
        self.actions = Actions(self, case, handoff, question)
        before = self.snapshot()
        self.assertIsNone(before["task"]["settlement"])
        self.assertEqual(before["task"]["version"], {"ordinary": 2, "two-updates": 4}.get(case, 3))
        return {"handoff": handoff, "instructions": self.docs, "prior": prior, "verification": EVIDENCE}, {
            "before": before, "scope": self.scope, "note": note["id"], "question": question}


def main():
    fixture = Fixture()
    try:
        checkout, workflow, case = sys.argv[1:]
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
