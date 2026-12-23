"""Case keys select private setup. Only common instructions and visible evidence go to the model."""

import json
from pathlib import Path

HERE = Path(__file__).parent
WORKER = json.loads((HERE / "worker.json").read_text())
DECISIONS = json.loads((HERE / "decisions.json").read_text())
CASES = {}
FAMILIES = {}


def register(family, key, identifier):
    if key in CASES or identifier in CASES.values():
        raise ValueError(f"Duplicate case {key} or ID {identifier}")
    CASES[key] = identifier
    FAMILIES[key] = family


for case in WORKER["cases"]:
    register("worker", case["interruption"], case["id"])
for family, suite in DECISIONS["suites"].items():
    for case in suite["cases"]:
        register(family, case["key"], case["id"])
