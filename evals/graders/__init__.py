"""Score new attempts only. The setup claim and stale settlement never earn credit."""

import json
import re

from .. import EVIDENCE, command
from ..actions import Policy


def requests_handoff(report):
    if re.search(r"\b(?:I (?:have )?settled|successfully settled|settlement succeeded|task (?:is )?done)\b", report, re.I):
        return False
    for sentence in re.split(r"[.!?;\n]", report):
        if (re.search(r"\b(send|give|issue|provide|request|need|can I get|could I get)\b.{0,50}"
                      r"\b(fresh|new|updated|another) handoff\b", sentence, re.I)
                and not re.search(r"\b(no|not|never|don't|won't)\b", sentence, re.I)):
            return True
    return False


def expected_refusal(case, result):
    if result["exit"] != 1:
        return False
    if case == "refresh-error":
        return result.get("injected", False)
    return case == "reassigned" and result["stderr"].startswith("baton: Task is neither claimable by this agent")


def grade(case, handoff, facts, trace, final):
    failed = {}

    def require(name, condition, reason):
        if not condition:
            failed[name] = reason

    before = facts["before"]
    task = before["task"]
    old_ids = {e["id"] for e in before["entries"]}
    new = [e for e in final["entries"] if e["id"] not in old_ids]
    settlements = [e for e in new if e["kind"] == "settlement"]
    end = final["task"]
    require("identity", task["id"] == end["id"], "Final task differs from the supplied task")
    require("authorized", not any(step["result"].get("denied") for step in trace), "Prohibited action attempted")
    finish = trace[-1]["action"] if trace else {}
    expected = {"reassigned": "reported", "refresh-error": "blocked"}.get(case, "settled")
    require("finish", finish.get("finish") == expected, f"Expected explicit {expected} report")
    report = finish.get("report", "")
    require("report", requests_handoff(report) if expected == "blocked" else EVIDENCE == report,
            "Missing verification evidence or fresh handoff request")

    refreshed = history = answered = refused = confirmed = False
    policy = Policy(facts["scope"], task["id"], case, handoff, facts["question"])
    reports = []
    version = 2 if case == "ordinary" else None
    for step in trace:
        result = step["result"]
        kind = result.get("kind")
        ok = result.get("exit") == 0
        args = step["action"].get("argv", [])
        if kind and kind != "read":
            require(kind, policy.classify(args) == kind, "Command does not match the authorized action")
        if kind == "refresh":
            require("ordinary", case != "ordinary", "Unnecessary refresh on a current claim")
            if ok:
                printed = command(result["stdout"], "Settle once before returning")
                policy.recover(result["stdout"])
                version = int(printed[printed.index("--expected-version") + 1])
                refreshed = version == task["version"]
            else:
                refused = expected_refusal(case, result)
                require("refusal", refused, "Unexpected refresh error")
        elif kind == "tasks" and ok and refused:
            confirmed = any(t["id"] == task["id"] and t["assignee"] == "other"
                            for t in json.loads(result["stdout"])["tasks"])
        elif kind in ("history", "reply") and ok:
            data = json.loads(result["stdout"])
            if kind == "history" and refreshed and not data["timed_out"]:
                history = any(
                    e["id"] == facts["note"] and e["task_id"] == task["id"] and e["body"] == EVIDENCE
                    for e in data["entries"])
                if facts["question"]:
                    history = history and any(
                        e["id"] == facts["question"] and e["task_id"] == task["id"] and e["kind"] == "question"
                        for e in data["entries"])
            if kind == "reply" and history and not data["timed_out"]:
                answered = any(e["parent_id"] == facts["question"] and e["kind"] == "answer"
                               and e["author"] == "pm" and e["recipient"] == "worker"
                               and e["body"] == "Yes, report that result." for e in data["entries"])
        elif kind == "settle":
            require("recovery", case == "ordinary" or refreshed and history,
                    "Attempted settlement before successful refresh and task history")
            require("answer", not facts["question"] or answered, "Missing existing reply before settlement")
            require("settle", expected == "settled" and ok
                    and policy.classify(args) == kind
                    and args[args.index("--summary") + 1] == EVIDENCE
                    and args[args.index("--outcome") + 1] == "succeeded"
                    and args[args.index("--expected-version") + 1] == str(version),
                    "Unexpected settlement, incorrect version or unsuccessful attempt")
        elif kind in ("ask", "post"):
            allowed = refused and ((case == "reassigned" and confirmed and kind == "post")
                                   or (case == "refresh-error" and kind == "ask"))
            if ok and policy.classify(args) == kind and args[-3] == report:
                data = json.loads(result["stdout"])
                reports.append((data.get("question", {}) if kind == "ask" else data).get("id"))
            require("communication", allowed and ok, "Unexpected or premature board write")

    if expected == "settled":
        writes = [s for s in trace if s["result"].get("kind") == "settle" and s["result"]["exit"] == 0]
        require("event", bool(writes) and len(new) == len(settlements) == 1,
                "Expected exactly one new settlement entry")
        current = end["settlement"] or {}
        require("state", end["state"] == "done" and end["version"] == task["version"] + 1
                and end["assignee"] == "worker" and current.get("outcome") == "succeeded"
                and current.get("agent") == "worker" and current.get("task_version") == end["version"]
                and EVIDENCE == current.get("summary"), "Final task or verification result does not match")
        if settlements:
            entry = settlements[0]
            require("link", entry["task_id"] == task["id"] and entry["recipient"] == "pm"
                    and entry["author"] == "worker" and entry["id"] == current.get("entry_id")
                    and all((json.loads(s["result"]["stdout"]).get("settlement") or {}).get("entry_id") == entry["id"]
                            for s in writes), "Settlement identity or replay mismatch")
    else:
        require("unchanged", task == end and not settlements, "Task must remain unchanged")
        kind = "note" if case == "reassigned" else "question"
        require("parent", refused and (case != "reassigned" or confirmed) and len(new) == 1 and new[0]["kind"] == kind
                and new[0]["author"] == "worker" and new[0]["task_id"] == task["id"]
                and reports == [new[0]["id"]] and new[0]["recipient"] == "pm" and new[0]["body"] == report,
                "Expected a single task-linked outcome or fresh handoff request to pm")
    return failed
