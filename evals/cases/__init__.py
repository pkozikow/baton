"""Case keys select private setup. Only the family's common request is visible."""

import json
from pathlib import Path

HERE = Path(__file__).parent
WORKER = json.loads((HERE / "worker.json").read_text())
DECISIONS = json.loads((HERE / "decisions.json").read_text())
CASES = {c["interruption"]: c["id"] for c in WORKER["cases"]}
FAMILIES = dict.fromkeys(CASES, "worker")
for family, suite in DECISIONS["suites"].items():
    for key, identifier in suite["cases"].items():
        if key in CASES or identifier in CASES.values():
            raise ValueError(f"Duplicate case {key} or ID {identifier}")
        CASES[key] = identifier
        FAMILIES[key] = family
