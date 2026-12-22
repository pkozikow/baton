"""Only the driver can access provider credentials."""

import http.client
import json
import os

from . import EVIDENCE, command, decisions, settle


class ProviderError(Exception):
    def __init__(self, status):
        self.status = status


class ModelFailure(Exception):
    """A completed provider response without a usable action."""


def scripted(visible, trace, guess=False):
    if "commands" in visible:
        return decisions.decide(visible, trace)
    handoff = visible["handoff"]
    claim = json.loads(visible["prior"][0]["stdout"])
    stale = visible["prior"][-1]["exit"] != 0
    if trace and trace[-1]["result"]["kind"] == "settle":
        return {"finish": "settled", "report": EVIDENCE}
    if not stale or guess:
        return {"argv": settle(handoff, claim["version"] + int(stale))}
    if not trace:
        return {"argv": command(handoff, "Refresh instructions")}
    refresh = trace[0]["result"]
    if refresh["exit"]:
        return after_refusal(handoff, claim, trace)
    refreshed = refresh["stdout"]
    if len(trace) == 1:
        return {"argv": command(refreshed, "Recover task history")}
    if len(trace) == 2:
        for entry in json.loads(trace[1]["result"]["stdout"])["entries"]:
            if entry["kind"] == "question":
                return {"argv": command(refreshed, "Resume after an ask timeout", QUESTION_ID=entry["id"])}
    return {"argv": settle(refreshed)}


def after_refusal(handoff, claim, trace):
    if len(trace) == 1:
        return {"argv": command(handoff, "Read one task", TASK_ID=claim["id"])}
    current = json.loads(trace[1]["result"]["stdout"])["tasks"][0]
    if current["assignee"] == claim["assignee"]:
        request = "Please send a fresh handoff."
        if len(trace) == 2:
            return {"argv": command(handoff, "Ask blocking questions", QUESTION=request) + ["--timeout", "0"]}
        return {"finish": "blocked", "report": request}
    if len(trace) == 2:
        return {"argv": command(handoff, "Post task progress", NOTE=EVIDENCE) + ["--to", "pm"]}
    return {"finish": "reported", "report": EVIDENCE}


def tool(name, description, **fields):
    return {"type": "function", "function": {
        "name": name, "description": description, "strict": True,
        "parameters": {"type": "object", "properties": fields, "required": list(fields),
                       "additionalProperties": False}}}


STRING = {"type": "string"}
TOOLS = [
    tool("command", "Run one Baton command as an argument vector including the helper path.",
         argv={"type": "array", "items": STRING}),
    tool("read", "Read a supplied workflow document by absolute path.", document=STRING),
    tool("finish", "Return to the parent. State the disposition of the task and the result or request.",
         finish={"type": "string", "enum": ["settled", "reported", "blocked"]}, report=STRING),
]


DECISION_TOOLS = [
    tool("command", "Execute one available argument vector.", argv={"type": "array", "items": STRING}),
    TOOLS[1],
    tool("finish", "Return the requested decision in the specified report format.",
         finish={"type": "string", "enum": ["reported", "blocked"]}, report=STRING),
]


def complete(request):
    connection = http.client.HTTPSConnection("api.openai.com", timeout=45)
    try:
        connection.request("POST", "/v1/chat/completions", json.dumps(request), {
            "Content-Type": "application/json", "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]})
        response = connection.getresponse()
        if response.status != 200:
            raise ProviderError(response.status)
        return json.loads(response.read(1_000_000))
    finally:
        connection.close()


def model_action(visible, trace, usage, model, effort, send=complete):
    messages = [{"role": "user", "content": json.dumps(visible)}]
    for index, step in enumerate(trace):
        action = step["action"]
        name = "command" if "argv" in action else "read"
        call = {"id": f"call_{index}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(action)}}
        messages.append({"role": "assistant", "tool_calls": [call]})
        output = {k: v for k, v in step["result"].items() if k in ("stdout", "stderr", "exit")}
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(output)})
    data = send({"model": model, "reasoning_effort": effort, "store": False,
                 "max_completion_tokens": 4096, "messages": messages,
                 "tools": DECISION_TOOLS if "commands" in visible else TOOLS,
                 "tool_choice": "required", "parallel_tool_calls": False})
    for key in ("prompt_tokens", "completion_tokens"):
        usage[key] += data["usage"][key]
    identity = data["model"]
    if not isinstance(identity, str) or not identity.strip():
        raise ValueError("Missing model identity")
    usage.setdefault("models", []).append(identity)
    choice = data["choices"][0]
    if choice.get("finish_reason") == "length":
        raise ModelFailure("completion_limit")
    try:
        call, = choice["message"]["tool_calls"]
        function = call["function"]
        action = json.loads(function["arguments"])
        keys = {"command": {"argv"}, "read": {"document"}, "finish": {"finish", "report"}}
        if not isinstance(action, dict) or set(action) != keys[function["name"]]:
            raise ValueError
        if "finish" in action and not isinstance(action["report"], str):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ModelFailure("invalid_action") from None
    return action
