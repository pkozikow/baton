"""Coordinator slot names and active registry validation."""

import json
from pathlib import Path
import re
from typing import Any

from .errors import ProjectError

SLOT_NAMES = tuple(f"p{number}" for number in range(1, 11))
PROJECT_UUID = re.compile(r"[0-9a-f]{32}")


def read_active_project(path: Path) -> dict[str, Any]:
    return parse_active_project(path, path.read_text())


def parse_active_project(path: Path, content: str) -> dict[str, Any]:
    stable = PROJECT_UUID.fullmatch(path.stem) is not None
    if not stable and path.stem not in SLOT_NAMES:
        raise ProjectError(f"Unsupported active coordinator slot {path.stem}: {path}; expected p1 through p10 or a project UUID.")
    try:
        project = json.loads(content)
    except json.JSONDecodeError as error:
        raise ProjectError(f"Invalid active coordinator record {path}: {error}") from error
    if not isinstance(project, dict):
        raise ProjectError(f"Active coordinator record {path} must be a JSON object.")
    if stable:
        if (project.get("stable_coordinator") is not True or project.get("uuid") != path.stem
                or "slot" not in project or (project["slot"] is not None and project["slot"] not in SLOT_NAMES)):
            raise ProjectError(f"Invalid stable project identity or slot in {path}.")
    elif project.get("slot") != path.stem or project.get("stable_coordinator"):
        raise ProjectError(f"Coordinator slot in {path} does not match its registry filename.")
    return project
