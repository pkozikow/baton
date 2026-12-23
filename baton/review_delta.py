"""Compare an implementation review with its registered branch, entirely locally."""

import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import time
from typing import Any

from .artifacts import open_artifact, unsafe_artifact_path
from .errors import ProjectError
from .manifest import entries
from .review_records import RUN_ID, temporary_root
from .review_runner import DIFF_OPTIONS
from .watch import ObservationManager, load_projects
from .web import attention, prs


def _review(project: dict[str, Any], run_id: str, deadline: float) -> dict[str, Any]:
    if not RUN_ID.fullmatch(run_id) or "-implementation-" not in run_id:
        raise ProjectError("Expected an implementation review run ID.")
    root = Path(project["artifacts_path"])
    if unsafe_artifact_path(root):
        raise ProjectError("Unsafe review storage path.")
    try:
        fd = open_artifact(root, PurePosixPath("reviews"))
        try:
            os.stat(run_id, dir_fd=fd, follow_symlinks=False)
            try:
                run = attention._read_run(fd, run_id, os.getuid())
            except FileNotFoundError:
                raise ProjectError("Saved review is incomplete.") from None
        finally:
            os.close(fd)
    except FileNotFoundError:
        # Temporary directory names end with the runner-generated suffix of the ID.
        suffix = "." + run_id.rsplit("-", 1)[-1]
        run = None
        fd = os.open(temporary_root().resolve(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with os.scandir(fd) as stream:
                for item in stream:
                    if time.monotonic() >= deadline:
                        raise ProjectError("Temporary review lookup timed out.")
                    if item.name.startswith("peer-review.") and item.name.endswith(suffix):
                        try:
                            record = attention._read_run(fd, item.name, os.getuid())
                        except (ValueError, OSError, RecursionError):
                            continue
                        if record["id"] == run_id and record["uuid"] == project["uuid"]:
                            if run is not None:
                                raise ProjectError("Ambiguous temporary review ID.")
                            run = record
        finally:
            os.close(fd)
        if run is None:
            raise ProjectError("No unique review with this ID in the selected project.")
    if run["id"] != run_id or run["uuid"] not in (None, project["uuid"]):
        raise ProjectError("Review identity does not match this project and run ID.")
    if (run["kind"] != "implementation" or run["status"] != "completed" or not run["finished"]
            or not run["successful"] or run["diff_root"] != run["repository"]):
        raise ProjectError("Expected a completed repository-wide implementation review with a successful reviewer.")
    return run


def _run(path: Path, deadline: float, *args: str) -> tuple[int, str]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ProjectError("Review comparison timed out.")
    try:
        return prs._run([*attention.LOCAL_GIT, *args], path, remaining, output_limit=4 * 1024 * 1024,
                        errors="surrogateescape")
    except ValueError as error:
        raise ProjectError(str(error)) from None
    except OSError:
        raise ProjectError("Cannot run Git in this worktree.") from None
    except subprocess.TimeoutExpired:
        raise ProjectError("Review comparison timed out.") from None


def _query(path: Path, deadline: float, *args: str) -> tuple[int, str]:
    code, output = _run(path, deadline, *args)
    return code, output.strip()


def _git(path: Path, deadline: float, *args: str) -> str:
    code, output = _run(path, deadline, *args)
    if code:
        if args[0].startswith("--attr-source="):
            raise ProjectError("Cannot diff committed files. Check local objects and Git support for --attr-source.")
        raise ProjectError("Git could not compare the recorded commits locally.")
    return output


def _files(output: str) -> list[dict[str, Any]]:
    # --numstat -z emits an empty path followed by two NUL-separated paths for renames.
    fields = iter(output.split("\0"))
    files = []
    for field in fields:
        if not field:
            break
        if len(files) >= 5000:
            raise ProjectError("Change exceeds the comparison limit of 5000 files.")
        added, deleted, name = field.split("\t", 2)
        old = None
        if not name:
            old, name = next(fields), next(fields)
        files.append(dict(path=name, old_path=old, additions=None if added == "-" else int(added),
                          deletions=None if deleted == "-" else int(deleted)))
    return files


def compare(project: dict[str, Any], run_id: str, *, patch: bool = False) -> dict[str, Any]:
    """Resolve and compare one run. Never use a run-supplied path as the Git working directory."""
    deadline = time.monotonic() + 5
    try:
        run = _review(project, run_id, deadline)
    except (OSError, ValueError, RecursionError):
        raise ProjectError("Review record is unavailable or invalid.") from None
    matches = [(repo, entry) for repo in project["repos"] for entry in entries(repo)
               if entry["path"] == run["repository"] and entry["branch"] == run["branch"]]
    if len(matches) != 1 or project["state"] not in ("active", "paused"):
        raise ProjectError("No matching live worktree in the selected project.")
    repo, entry = matches[0]
    head = attention._head(repo, entry, deadline, _query)
    if not head:
        raise ProjectError("Cannot verify the registered branch and worktree.")
    for key in ("base_sha", "head_sha", "merge_base"):
        if not attention._OID.fullmatch(run[key] or "") or len(run[key]) != len(head):
            raise ProjectError(f"Missing or invalid review {key}.")
    try:
        base = attention._base_status(repo, deadline, check_ancestry=False)[entry["branch"]]
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ProjectError("Invalid registered branch data.") from None
    path = Path(entry["path"])
    if not base["base_reliable"] or base["needs_rebase"]:
        raise ProjectError("Expected base is unreliable or the branch needs a rebase.")
    if not base["base_ref"].startswith(("refs/heads/", "refs/remotes/")):
        raise ProjectError("Expected a registered branch ref.")
    if not attention.history_available(path, deadline, _query):
        raise ProjectError("Cannot verify shallow history or Git replacement objects.")
    tip = _git(path, deadline, "show-ref", "--verify", "--hash", base["base_ref"]).strip()
    if not attention._OID.fullmatch(tip):
        raise ProjectError("Cannot resolve the expected base commit locally.")
    # A reliable base with no ancestry result denotes a stack member awaiting the pinned check.
    if base["needs_rebase"] is None and _query(path, deadline, "merge-base", "--is-ancestor", tip, head)[0]:
        raise ProjectError("Cannot verify that the branch contains its expected predecessor.")
    snapshot = attention.review_snapshot(repo, entry, base, run, head, deadline, False, tip=tip, git=_query)
    status, reason = {
        "same committed snapshot": ("unchanged", "Same committed snapshot."),
        "new commits": ("advanced", "New commits since review. Assess the changes."),
        "base or history changed": ("diverged", "Base or history changed. Reassess the full branch."),
        "unknown": ("unknown", "Cannot verify the recorded snapshot against the current checkout and base."),
    }[snapshot["status"]]
    original = run.get("object_policy") == "original"
    if not original:
        reason += " Comparing recorded IDs only. The runner did not verify the absence of Git replacements."
    result = dict(snapshot, status=status, reason=reason, original_objects_verified=original,
                  focus=run["focus"], base_ref=base["base_ref"],
                  reviewed_base_ref=run["resolved_base_ref"] or run["base_ref"], reviewed_merge_base=run["merge_base"],
                  files=None, commits=None, additions=None, deletions=None)
    if status in ("diverged", "unknown"):
        if patch:
            raise ProjectError(reason)
        return result

    if status == "unchanged":
        if patch:
            result["patch"] = ""
        else:
            result.update(files=[], commits=0, additions=0, deletions=0)
        return result

    revisions = f'{snapshot["reviewed"]}..{snapshot["head"]}'
    if os.path.lexists(Path(repo["common_dir"]) / "info" / "attributes"):
        raise ProjectError("Local info/attributes may override committed Git attributes.")
    code, names = _run(path, deadline, "config", "--null", "--name-only", "--get-regexp", r"^diff\..*\.binary$")
    if code not in (0, 1) or "=" in names:
        raise ProjectError("Cannot check local diff drivers.")
    # Keep committed driver assignments but use Git's content detection in every checkout.
    drivers = [arg for name in names.split("\0") if name for arg in ("-c", name + "=auto")]
    options = (f"--attr-source={head}", "-c", "core.attributesFile=/dev/null", "-c", "core.bigFileThreshold=512m",
               *drivers, "diff", *DIFF_OPTIONS, "--no-relative", "--ignore-submodules=none")
    if patch:
        result["patch"] = _git(path, deadline, *options, revisions, "--")
        return result
    commits = int(_git(path, deadline, "rev-list", "--count", revisions, "--"))
    stats = _git(path, deadline, *options, "--numstat", "-z", revisions, "--")
    files = _files(stats)
    result.update(files=files, commits=commits, additions=sum(f["additions"] or 0 for f in files),
                  deletions=sum(f["deletions"] or 0 for f in files))
    return result


def display_text(value: str) -> str:
    def escape(c: str) -> str:
        if 0xDC80 <= ord(c) <= 0xDCFF:
            return f"\\x{ord(c) - 0xDC00:02x}"
        return c if c.isprintable() and c != "\\" else repr(c)[1:-1]

    return "".join(map(escape, value))


def show(selector: str | None, run_id: str, as_json: bool, patch: bool) -> int:
    manager = ObservationManager(time.monotonic() + 3)
    if selector is not None and not selector.strip():
        raise ProjectError("Project selector must not be empty.")
    load_projects(manager)
    if selector in manager.unavailable_selectors:
        raise ProjectError("Selector matches an unavailable project.")
    result = compare(manager.project(selector), run_id, patch=patch)
    if as_json:
        for file in result["files"] or []:
            for key in ("path", "old_path"):
                value = file[key]
                if value and any(0xDC80 <= ord(c) <= 0xDCFF for c in value):
                    file[key + "_hex"] = value.encode("utf-8", "surrogateescape").hex()
                    file[key] = None
        print(json.dumps(result, indent=2))
    elif patch:
        if not result["original_objects_verified"]:
            print(result["reason"], file=sys.stderr)
        text = result["patch"]
        if sys.stdout.isatty():
            text = "".join(c if c in "\n\t" or c.isprintable() else repr(c)[1:-1] for c in text)
        sys.stdout.buffer.write(text.encode("utf-8", errors="surrogateescape"))
    else:
        print(display_text(f'{result["repo"]} / {result["branch"]} · {run_id}'))
        print(display_text(f'Reviewers    {result["coverage"]} succeeded · {result["focus"] or "general"}'))
        print(f'Reviewed     {result["reviewed"] or "unknown"}')
        print(f'Current HEAD {result["head"] or "unknown"}')
        print(display_text(f'Base         {result["reviewed_base_ref"]} → {result["base_ref"]}'))
        print(display_text(f'Merge base   {result["reviewed_merge_base"]} → {result["merge_base"] or "unknown"}'))
        print(f'Status       {result["status"]} · {result["reason"]}')
        if result["files"] is not None:
            print(f'Committed    {result["commits"]} commits, {len(result["files"])} files, '
                  f'+{result["additions"]} / -{result["deletions"]}')
            for file in result["files"]:
                count = "binary" if file["additions"] is None else f'+{file["additions"]} / -{file["deletions"]}'
                source = f'{file["old_path"]} → ' if file["old_path"] else ""
                print(f'  {count:>15}  {display_text(source + file["path"])}')
    return 1 if result["status"] == "unknown" else 0
