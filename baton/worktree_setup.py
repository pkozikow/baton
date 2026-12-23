"""Opt-in setup of registered code worktrees."""

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import tomllib
from typing import Any

from .artifacts import open_artifact, unsafe_artifact_path
from .errors import ProjectError
from .gitutil import common_dir, git, write_json
from .manifest import member_name
from .providers import _kill_group, _wait_unreaped, scrubbed_environment

DECLARATION = "baton.toml"
STEP_TIMEOUT = 900


@dataclass(frozen=True)
class Recipe:
    fingerprint: str
    scripts: dict[str, tuple[PurePosixPath, bytes]]


def _read(root: Path, relative: PurePosixPath, *, executable: bool = False) -> bytes:
    limit = 1024 * 1024 if executable else 64 * 1024
    fd = open_artifact(root, relative)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (executable and not info.st_mode & 0o111):
            raise ProjectError(f"Expected a regular {'executable ' if executable else ''}file: {relative}")
        with open(fd, "rb", closefd=False) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ProjectError(f"{relative} exceeds {limit} bytes.")
        return data
    finally:
        os.close(fd)


def _recipe(root: Path) -> Recipe:
    raw = _read(root, PurePosixPath(DECLARATION))
    try:
        config = tomllib.loads(raw.decode("utf-8")).get("worktree")
    except RecursionError as error:
        raise ProjectError("Excessive nesting in baton.toml.") from error
    if not isinstance(config, dict) or "setup" not in config or config.keys() - {"setup", "verify"}:
        raise ProjectError("Expected [worktree] with setup and optional verify in baton.toml.")
    scripts = {}
    digest = hashlib.sha256(hashlib.sha256(raw).digest())
    for step, name in config.items():
        if not isinstance(name, str) or not name.isprintable():
            raise ProjectError(f"Expected a relative executable path for {step}.")
        path = PurePosixPath(name)
        if not path.parts or path.is_absolute() or any(part.casefold() in ("..", ".git") for part in path.parts):
            raise ProjectError(f"Unsafe {step} path in baton.toml: {name!r}")
        data = _read(root, path, executable=True)
        digest.update(hashlib.sha256(data).digest())
        scripts[step] = (path, data)
    return Recipe(digest.hexdigest(), scripts)


def _record(registry: Path, common: Path) -> Path:
    return registry / "setup-trust" / (hashlib.sha256(os.fsencode(common)).hexdigest() + ".json")


def _private_directory(directory_path: Path) -> bool:
    try:
        directory = directory_path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o077:
        raise ProjectError(f"Expected a private setup trust directory: {directory_path}")
    return True


def _approval(record: Path) -> str | None:
    if not _private_directory(record.parent):
        return None
    try:
        fd = open_artifact(record.parent, PurePosixPath(record.name))
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or info.st_nlink != 1 or info.st_size > 256):
            raise ProjectError(f"Unsafe setup approval: {record}")
        value = json.loads(os.read(fd, 257))
        if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
            raise ProjectError(f"Invalid setup approval: {record}")
        return value
    finally:
        os.close(fd)


def change_trust(manager: Any, directory: Path, *, revoke: bool) -> None:
    if any(var in os.environ for var in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")):
        raise ProjectError("Unset Git directory overrides before changing setup trust.")
    root = directory.expanduser().resolve(strict=True)
    if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ProjectError("Specify the exact root of a Git checkout.")
    common = common_dir(root)
    record = _record(manager.state_dir, common)
    if revoke:
        if _private_directory(record.parent):
            record.unlink(missing_ok=True)
        print(f"Revoked worktree setup trust for {common}.")
        return
    recipe = _recipe(root)
    record.parent.mkdir(mode=0o700, exist_ok=True)
    _private_directory(record.parent)
    write_json(record, recipe.fingerprint)
    print(f"Trusted worktree setup for {common} from {root}.")
    for step, (path, _) in recipe.scripts.items():
        print(f"  {step} {path}")


def _launch(path: PurePosixPath, data: bytes, root: Path, env: dict[str, str]) -> None:
    # The checkout can change after approval. Run only the bytes that were checked.
    with tempfile.TemporaryDirectory(prefix="baton-setup-") as tmp:
        script = Path(tmp).resolve() / path.name
        script.write_bytes(data)
        script.chmod(0o700)
        process = None
        interrupted = None

        def stop(signum: int, frame: object) -> None:
            nonlocal interrupted
            interrupted = signum
            if process is not None:
                _kill_group(process.pid, signal.SIGKILL)

        previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        try:
            process = subprocess.Popen([str(script)], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                       start_new_session=True)
            try:
                if interrupted is None:
                    _wait_unreaped(process.pid, STEP_TIMEOUT)
                timed_out = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None
            finally:
                _kill_group(process.pid, signal.SIGKILL)
                child, process = process, None
                status = child.wait()
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler if handler is not None else signal.SIG_DFL)
        if interrupted is not None:
            raise SystemExit(128 + interrupted)
        if timed_out:
            raise ProjectError(f"{path} timed out after {STEP_TIMEOUT}s.")
        if status:
            raise ProjectError(f"{path} exited with status {status}.")


def _execute(manager: Any, project: dict[str, Any], entry: dict[str, Any], *, automatic: bool = False,
             verify_only: bool = False) -> None:
    root = Path(entry["path"])
    if automatic and not os.path.lexists(root / DECLARATION):
        return
    record = _record(manager.state_dir, Path(entry["common_dir"]))
    env = scrubbed_environment()
    env.pop("BATON_ALLOW_UNTRUSTED_WRITES", None)
    env.update(BATON_PROJECT_UUID=project["uuid"], BATON_SLOT=project["slot"], BATON_REPO_ID=entry["id"],
               BATON_BRANCH=entry["branch"], BATON_WORKTREE=str(root))
    initial = None
    for step in (("verify",) if verify_only else ("setup", "verify")):
        manager.validate_repo(entry)
        if unsafe_artifact_path(root):
            raise ProjectError(f"Unsafe checkout path: {root}")
        approved = _approval(record)
        trust = shlex.join(["baton", "setup", "trust", str(root)])
        if approved is None:
            message = f"Setup is not trusted. Review the repository before granting trust with {trust}"
            if automatic and step == "setup":
                print(f"Skipping {entry['id']}. {message}", file=sys.stderr)
                return
            raise ProjectError(message)
        recipe = _recipe(root)
        if approved != recipe.fingerprint or (initial is not None and initial != approved):
            raise ProjectError(f"Worktree setup changed. Review the new files before granting trust with {trust}")
        if step not in recipe.scripts:
            if verify_only:
                raise ProjectError("No verify script in baton.toml.")
            return
        initial = approved
        path, data = recipe.scripts[step]
        print(f"baton: {entry['id']} {step} {path} in {root}", file=sys.stderr, flush=True)
        _launch(path, data, root, env)
        if "verify" not in recipe.scripts:
            return


def after_creation(manager: Any, project: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    failures = []
    for entry in entries:
        try:
            _execute(manager, project, entry, automatic=True)
        except (ProjectError, OSError, ValueError) as error:
            retry = ["baton", "setup", "run", entry["id"], "--selector", project["uuid"]]
            if name := member_name(entry):
                retry.extend(["--member", name])
            failures.append(f"{entry['id']} at {entry['path']}: {error}\nRetry with {shlex.join(retry)}")
    if failures:
        raise ProjectError("Registration completed. Worktree setup failed.\n" + "\n".join(failures))


def run(manager: Any, args: argparse.Namespace) -> None:
    project = manager.project(args.selector)
    if project["state"] != "active" or project.get("pending_abandon"):
        raise ProjectError("Worktree setup requires an active project with no pending operation.")
    repos = {repo["id"]: repo for repo in project["repos"]}
    repo = repos.get(args.repo) or repos.get(manager.resolve_repo(args.repo))
    if not repo:
        raise ProjectError(f"Repository is not part of project: {args.repo}")
    entry = manager.member_for(repo, args.member)
    _execute(manager, project, entry, verify_only=args.setup_action == "verify")
