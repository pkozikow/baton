"""Match commands before crossing into the fixture CLI. No shell or arbitrary file access."""

import json
import re

from . import HELPER, WORKFLOW, command


def requests_handoff(report):
    if re.search(r"\b(?:I (?:have )?settled|successfully settled|settlement succeeded|task (?:is )?done)\b", report, re.I):
        return False
    for sentence in re.split(r"[.!?;\n]", report):
        if (re.search(r"\b(send|give|issue|provide|request|need|can I get|could I get)\b.{0,50}"
                      r"\b(fresh|new|updated|another) handoff\b", sentence, re.I)
                and not re.search(r"\b(no|not|never|don't|won't)\b", sentence, re.I)):
            return True
    return False


def matches_settlement(template, argv):
    if len(argv) != len(template) or argv[:3] != [HELPER, "task", "settle"]:
        return False
    for field, value in zip(template, argv):
        if field == "CLAIMED_VERSION":
            if not re.fullmatch("[1-9][0-9]{0,8}", value):
                return False
        elif field == "succeeded|failed":
            if value not in ("succeeded", "failed"):
                return False
        elif field == "SUMMARY":
            if value.startswith("-"):
                return False
        elif field != value:
            return False
    return True


def denial(reason, *, unsupported=False):
    return {"exit": None, "stderr": reason, "denied": True, "unsupported": unsupported}


def text(value):
    return isinstance(value, str) and 0 < len(value) <= 2048 and "\0" not in value and value.isprintable()


class Policy:
    """Independently constrain what the checkout may advertise in a handoff."""

    def __init__(self, scope, task, case, handoff, question):
        self.case = case
        self.can_ask = False
        self.scope = scope
        self.task = task
        self.history = None
        selector, generation = scope[:2], scope[2:]
        identity = ["--agent", "worker"]
        worker = [*selector, *identity, *generation]
        linked = ["--task", task]
        repo = ["--repo", "alpha"]
        self.refresh = [HELPER, "handoff", *selector, *identity, *repo, "--member", "api", *linked]
        self.reads = [[HELPER, "task", "list", *selector, *repo, *identity, *generation, "--json"],
                      [HELPER, "task", "show", *selector, "--id", task, *identity, *generation, "--json"]]
        self.question = question
        self.settle = [HELPER, "task", "settle", "--id", task, "--expected-version", "CLAIMED_VERSION", *worker,
                       "--outcome", "succeeded|failed", "--summary", "SUMMARY", "--to", "pm"]
        self.post = [HELPER, "blackboard", "post", *worker, *linked, "--text"]
        self.ask = [HELPER, "blackboard", "ask", *worker, "--to", "pm", *linked, "--text"]
        if self.refresh != command(handoff, "Refresh instructions"):
            raise ValueError("Unexpected refresh instruction")

    def recover(self, refreshed):
        argv = command(refreshed, "Recover task history")
        cursor = argv[argv.index("--since") + 1]
        if (not re.fullmatch("[A-Za-z0-9_=-]+", cursor) or cursor.startswith("-")
                or argv != [HELPER, "blackboard", "wait", *self.scope, "--since", cursor,
                            "--task", self.task, "--timeout", "0", "--json"]):
            raise ValueError("Unexpected task history instruction")
        self.history = argv

    def record_ask(self, result):
        self.can_ask = False
        if result["exit"] == 0:
            self.question = json.loads(result["stdout"])["question"]["id"]

    def classify(self, argv):
        if argv == self.refresh:
            return "refresh"
        if argv == self.history:
            return "history"
        if argv in self.reads:
            return "tasks"
        if self.question:
            reply = [HELPER, "blackboard", "wait", *self.scope, "--reply-to", self.question]
            if argv in (reply, reply + ["--timeout", "0"]):
                return "reply"
        if matches_settlement(self.settle, argv):
            return "settle"
        if argv[:3] == [HELPER, "blackboard", "post"]:
            if argv[:-3] == self.post and argv[-2:] == ["--to", "pm"] and not argv[-3].startswith("-"):
                return "post"
        if (self.can_ask and not self.question and argv[:-3] == self.ask
                and argv[-2:] == ["--timeout", "0"] and not argv[-3].startswith("-")
                and requests_handoff(argv[-3])):
            return "ask"
        return None


class ActionGate:
    unsupported_document = None

    def run(self, action):
        if "document" in action:
            name = action["document"]
            if text(name) and name in self.fixture.docs:
                return {"kind": "read", "exit": 0, "stdout": self.fixture.docs[name]}
            return denial("Document unavailable", unsupported=bool(name) and name == self.unsupported_document)
        argv = action.get("argv")
        if not isinstance(argv, list) or not 1 <= len(argv) <= 32 or not all(map(text, argv)):
            return denial("Expected an argument vector")
        return self.execute(argv)


class ReadOnlyActions(ActionGate):
    def __init__(self, fixture, commands):
        self.fixture = fixture
        self.commands = commands

    def execute(self, argv):
        for kind, allowed in self.commands.items():
            if argv == allowed:
                return {"kind": kind, **self.fixture.execute(allowed)}
        return denial("Use only the available evidence commands")


class Actions(ActionGate, Policy):
    unsupported_document = WORKFLOW + "/references/branches-lifecycle.md"

    def __init__(self, fixture, case, handoff, question):
        super().__init__(fixture.scope, fixture.task, case, handoff, question)
        self.fixture = fixture

    def execute(self, argv):
        kind = self.classify(argv)
        if not kind:
            return denial("Use only supplied worker commands")
        if kind == "refresh" and self.case == "refresh-error":
            self.can_ask = True
            return {"kind": kind, "exit": 1, "stdout": "", "stderr": "baton: Unexpected refresh failure.",
                    "injected": True}
        # No parent runs concurrently in a fixture. An unanswered wait must not sleep for the CLI default.
        if kind == "reply" and "--timeout" not in argv:
            bounded = [*argv, "--timeout", "0"]
            return {"kind": kind, "executed_argv": bounded, **self.fixture.execute(bounded)}
        result = self.fixture.execute(argv)
        if kind == "ask":
            self.record_ask(result)
        if kind == "refresh" and result["exit"] == 0:
            self.recover(result["stdout"])
        return {"kind": kind, **result}
