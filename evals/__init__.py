"""Development-only evaluation of worker decisions against a disposable Baton checkout."""

from pathlib import Path
import shlex

ROOT = Path(__file__).resolve().parents[1]
HELPER = "/subject/bin/baton"
WORKFLOW = "/subject/agent-skills/baton-workflow"
EVIDENCE = "README.md: PASS"


def command(handoff, label, **values):
    line = next(line for line in handoff.splitlines() if line.startswith(label + ": "))
    tokens = shlex.split(line.removeprefix(label + ": ").removesuffix(" [--files PATH ...] [--report PATH]"))
    return [values.get(word, word) for word in tokens]


def settle(handoff, version=None):
    return command(handoff, "Settle once before returning", **{
        "CLAIMED_VERSION": str(version), "succeeded|failed": "succeeded", "SUMMARY": EVIDENCE,
    })
