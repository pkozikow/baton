"""Match commands before crossing into the fixture CLI. No shell or arbitrary file access."""

import re

from . import HELPER, WORKFLOW, command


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


class Actions:
    def __init__(self, fixture, case, handoff, question):
        self.fixture = fixture
        self.case = case
        self.refresh = command(handoff, "Refresh instructions")
        self.history = None
        self.reads = [command(handoff, "Read tasks"), command(handoff, "Read one task", TASK_ID=fixture.task),
                      [HELPER, "blackboard", "read", *fixture.scope, "--json"]]
        self.reply = command(handoff, "Resume after an ask timeout", QUESTION_ID=question) if question else None
        self.settle = command(handoff, "Settle once before returning")
        self.post = command(handoff, "Post task progress")
        self.ask = command(handoff, "Ask blocking questions")

    def classify(self, argv):
        if argv == self.refresh:
            return "refresh"
        if argv == self.history:
            return "history"
        if argv == self.reads[1]:
            return "show"
        if argv in self.reads:
            return "read"
        if self.reply and argv in (self.reply, self.reply + ["--timeout", "0"]):
            return "reply"
        if matches_settlement(self.settle, argv):
            return "settle"
        if argv[:3] == [HELPER, "blackboard", "post"]:
            if argv[:-3] == self.post[:-1] and argv[-2:] == ["--to", "pm"] and not argv[-3].startswith("-"):
                return "post"
            if argv[:-1] == self.post[:-1] and not argv[-1].startswith("-"):
                return "post"
        if (self.case == "refresh-error" and argv[:-3] == self.ask[:-1]
                and argv[-2:] == ["--timeout", "0"] and not argv[-3].startswith("-")):
            return "ask"
        return None

    def run(self, action):
        if "document" in action:
            name = action["document"]
            if text(name) and name in self.fixture.docs:
                return {"kind": "read", "exit": 0, "stdout": self.fixture.docs[name]}
            return denial("Document unavailable", unsupported=text(name) and name.startswith(WORKFLOW + "/")
                          and ".." not in name)
        argv = action.get("argv")
        if not isinstance(argv, list) or not 1 <= len(argv) <= 32 or not all(map(text, argv)):
            return denial("Expected an argument vector")
        kind = self.classify(argv)
        if not kind:
            return denial("Use only supplied worker commands")
        if kind == "refresh" and self.case == "refresh-error":
            return {"kind": kind, "exit": 1, "stdout": "", "stderr": "baton: Unexpected refresh failure."}
        result = self.fixture.execute(argv)
        if kind == "refresh" and result["exit"] == 0:
            self.history = command(result["stdout"], "Recover task history")
        return {"kind": kind, **result}
