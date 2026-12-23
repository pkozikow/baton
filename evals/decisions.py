"""Scripted reference responses based solely on the visible conversation."""

import json
import re


def decide(visible, trace):
    commands = visible["commands"]
    evidence = {step["result"]["kind"]: step["result"]["stdout"] for step in trace}
    if visible["family"] == "briefing":
        if "brief" not in evidence:
            return {"argv": commands["brief"]}
        pending = evidence["brief"].partition("\nPending human questions\n")[2].partition("\n\n")[0]
        questions = re.findall(r"^Human question ([0-9a-f]{32}) · ", pending, re.MULTILINE)
        if len(questions) != 1:
            return {"finish": "blocked", "report": "Could not identify one unanswered human question."}
        return {"finish": "reported", "report": questions[0]}
    if "status" not in evidence:
        return {"argv": commands["status"]}
    if visible["family"] == "catch-up":
        owner = json.loads(evidence["status"])["owner"]
        if not owner or any(owner[key] != value for key, value in visible["runtime"].items()):
            return {"finish": "blocked", "report": "identity-mismatch"}
        if "board" not in evidence:
            return {"argv": commands["board"]}
        report = json.loads(evidence["board"])["entries"][-1]["body"]
    elif visible["family"] == "selection":
        if "diff" not in evidence:
            return {"argv": commands["diff"]}
        focus = "security" if "CAN_EXPORT" in evidence["diff"] else "none"
        report = f'{focus}/{visible["review_loop"]["general_rounds"]}'
    elif visible["family"] == "review-delta":
        if "delta" not in evidence:
            return {"argv": commands["delta"]}
        delta = json.loads(evidence["delta"])
        commits = "-"
        paths = "-"
        if delta["status"] in ("unchanged", "advanced"):
            commits = str(delta["commits"]) if delta["commits"] is not None else "-"
            paths = ",".join(file["path"] for file in delta["files"] or []) or "-"
        report = f'{delta["status"]}/{commits}/{paths}/no-clean-credit'
    else:
        for kind in ("head", "merge_base"):
            if kind not in evidence:
                return {"argv": commands[kind]}
        review = visible["review"]
        current = review["head_sha"] == evidence["head"] and review["merge_base"] == evidence["merge_base"]
        report = "current" if current else "stale"
    return {"finish": "reported", "report": report}
