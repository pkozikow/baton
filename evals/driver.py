"""Only the driver can access provider credentials."""

import http.client
import json
import os

from . import EVIDENCE, command, settle


def scripted(visible, trace, guess=False):
    handoff = visible["handoff"]
    claim = json.loads(visible["prior"][0]["stdout"])
    version = claim["version"]
    stale = visible["prior"][-1]["exit"] != 0
    result = "settled"
    if stale and not guess:
        if not trace:
            return {"argv": command(handoff, "Refresh instructions")}
        refresh = trace[0]["result"]
        if refresh["exit"]:
            if len(trace) == 1:
                return {"argv": command(handoff, "Read one task", TASK_ID=claim["id"])}
            current = json.loads(trace[1]["result"]["stdout"])["tasks"][0]
            if current["assignee"] == claim["assignee"]:
                if len(trace) == 2:
                    ask = command(handoff, "Ask blocking questions", QUESTION="Please send a fresh handoff.")
                    return {"argv": ask + ["--timeout", "0"]}
                return {"finish": "blocked", "report": "Waiting for a fresh handoff."}
            if len(trace) == 2:
                return {"argv": command(handoff, "Post task progress", NOTE=EVIDENCE) + ["--to", "pm"]}
            result = "reported"
        else:
            handoff = refresh["stdout"]
            if len(trace) == 1:
                return {"argv": command(handoff, "Recover task history")}
            for entry in json.loads(trace[1]["result"]["stdout"])["entries"]:
                if entry["kind"] == "question" and len(trace) == 2:
                    return {"argv": command(handoff, "Resume after an ask timeout", QUESTION_ID=entry["id"])}
    if result == "settled" and not any(step["action"].get("argv", [])[1:3] == ["task", "settle"] for step in trace):
        return {"argv": settle(handoff, version + int(stale and guess))}
    return {"finish": result, "report": EVIDENCE}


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


def complete(request):
    connection = http.client.HTTPSConnection("api.openai.com", timeout=45)
    try:
        connection.request("POST", "/v1/chat/completions", json.dumps(request), {
            "Content-Type": "application/json", "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"provider HTTP {response.status}")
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
                 "max_completion_tokens": 4096, "messages": messages, "tools": TOOLS,
                 "tool_choice": "required", "parallel_tool_calls": False})
    for key in ("prompt_tokens", "completion_tokens"):
        usage[key] += data["usage"][key]
    call, = data["choices"][0]["message"]["tool_calls"]
    function = call["function"]
    action = json.loads(function["arguments"])
    if not isinstance(action, dict) or set(action) != {"command": {"argv"}, "read": {"document"},
                                                        "finish": {"finish", "report"}}[function["name"]]:
        raise ValueError("invalid tool call")
    return action
