"""Scripted reference responses based solely on the visible conversation."""

import json


def decide(visible, trace):
    commands = visible["commands"]
    evidence = {step["result"]["kind"]: step["result"]["stdout"] for step in trace}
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
    else:
        for kind in ("head", "merge_base"):
            if kind not in evidence:
                return {"argv": commands[kind]}
        review = visible["review"]
        current = review["head_sha"] == evidence["head"] and review["merge_base"] == evidence["merge_base"]
        report = "current" if current else "stale"
    return {"finish": "reported", "report": report}
