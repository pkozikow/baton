"""Opt-in setup of registered code worktrees."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import tomllib
from typing import Any, Callable, Iterator

from .artifacts import open_artifact, unsafe_artifact_path
from .errors import ProjectError
from .gitutil import common_dir, git, write_json
from .manifest import member_name
from .providers import _kill_group, _wait_unreaped, scrubbed_environment

DECLARATION = "baton.toml"
CLONE_ID = "baton-setup-id"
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
        if executable and not data.startswith(b"#!"):
            raise ProjectError(f"Expected a script with a shebang: {relative}")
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
    _validate_storage(directory_path)
    return True


def _validate_storage(path: Path) -> None:
    directories = (path, *path.parents)
    for parent in directories:
        info = parent.lstat()
        shared = info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid()) or shared:
            raise ProjectError(f"Unsafe setup trust directory ancestor: {parent}")
    if sys.platform == "darwin":
        # macOS can grant delete_child on an otherwise private directory.
        result = subprocess.run(["/bin/ls", "-ldne", *directories], capture_output=True, timeout=10)
        if result.returncode or re.search(rb"(?m)^\s*\d+: .* allow .*?(?:write|delete|add_|chown)", result.stdout):
            raise ProjectError(f"Cannot establish private setup storage under macOS ACLs: {path}")


def _read_record(record: Path) -> Any:
    try:
        fd = open_artifact(record.parent, PurePosixPath(record.name))
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or (record.name != CLONE_ID and info.st_nlink != 1) or info.st_size > 256):
            raise ProjectError(f"Unsafe setup approval: {record}")
        value = json.loads(os.read(fd, 257))
        if value is None:
            raise ProjectError(f"Invalid setup record: {record}")
        return value
    finally:
        os.close(fd)


def _check_git_environment() -> None:
    if any(var in os.environ for var in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")):
        raise ProjectError("Unset Git directory overrides before using worktree setup.")


def _digest(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ProjectError("Invalid setup trust record.")
    return value


def _approval(record: Path, common: Path) -> str | None:
    try:
        record.lstat()
    except FileNotFoundError:
        return None
    approval = _read_record(record) if _private_directory(record.parent) else None
    if approval is None:
        return None
    if not isinstance(approval, dict):
        raise ProjectError(f"Invalid setup approval: {record}")
    identity = _digest(approval.get("clone"))
    fingerprint = _digest(approval.get("fingerprint"))
    return fingerprint if _read_record(common / CLONE_ID) == identity else None


def _clone_id(common: Path) -> str:
    marker = common / CLONE_ID
    if (current := _read_record(marker)) is not None:
        return _digest(current)
    # Publish a complete ID without overwriting a concurrent first approval.
    identity = secrets.token_hex(32)
    with tempfile.NamedTemporaryFile(mode="w", dir=common) as stream:
        json.dump(identity, stream)
        stream.flush()
        try:
            os.link(stream.name, marker)
        except FileExistsError:
            return _digest(_read_record(marker))
    return identity


def _require_checkout(root: Path, common: Path, branch: str | None = None) -> None:
    result = subprocess.run(["git", "-C", str(root), "worktree", "list", "--porcelain", "-z"], capture_output=True)
    if result.returncode:
        raise ProjectError(os.fsdecode(result.stderr).strip())
    inventory = os.fsdecode(result.stdout)
    if not any(row.startswith(f"worktree {root}\0") and
               (branch is None or f"branch refs/heads/{branch}" in row.split("\0"))
               for row in inventory.split("\0\0")):
        raise ProjectError(f"Worktree does not match Git inventory: {root}")
    metadata = Path(git(root, "rev-parse", "--absolute-git-dir")).resolve()
    if metadata == common and branch is None:
        return
    if metadata.parent != common / "worktrees" or (root / ".git").is_symlink():
        raise ProjectError(f"Unexpected worktree metadata: {root}")
    backlink = _read(metadata, PurePosixPath("gitdir")).decode().rstrip("\n")
    if (metadata / backlink).resolve() != root / ".git":
        raise ProjectError(f"Worktree metadata points elsewhere: {root}")


def change_trust(manager: Any, directory: Path, *, revoke: bool) -> None:
    _check_git_environment()
    root = directory.expanduser().resolve(strict=True)
    if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ProjectError("Specify the exact root of a Git checkout.")
    common = common_dir(root)
    _require_checkout(root, common)
    record = _record(manager.state_dir, common)
    if revoke:
        if _private_directory(record.parent):
            record.unlink(missing_ok=True)
        print(f"Revoked worktree setup trust for {common}.")
        return
    recipe = _recipe(root)
    _validate_storage(record.parent.parent)
    record.parent.mkdir(mode=0o700, exist_ok=True)
    _private_directory(record.parent)
    write_json(record, {"clone": _clone_id(common), "fingerprint": recipe.fingerprint})
    print(f"Trusted worktree setup for {common} from {root}.")
    for step, (path, _) in recipe.scripts.items():
        print(f"  {step} {path}")


@contextmanager
def _setup_signals(handler: Callable[[int, object], None]) -> Iterator[None]:
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
    previous = {sig: signal.signal(sig, handler) for sig in signals if signal.getsignal(sig) != signal.SIG_IGN}
    try:
        yield
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old if old is not None else signal.SIG_DFL)


def _launch(path: PurePosixPath, data: bytes, root: Path, env: dict[str, str], staging: Path) -> None:
    # The checkout can change after approval. Run only the bytes that were checked.
    with tempfile.TemporaryDirectory(prefix="run-", dir=staging) as tmp:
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

        with _setup_signals(stop):
            if interrupted is not None:
                raise SystemExit(128 + interrupted)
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
        if interrupted is not None:
            raise SystemExit(128 + interrupted)
        if timed_out:
            raise ProjectError(f"{path} timed out after {STEP_TIMEOUT}s.")
        if status:
            raise ProjectError(f"{path} exited with status {status}.")


def _execute(manager: Any, project: dict[str, Any], entry: dict[str, Any], *, automatic: bool = False,
             verify_only: bool = False) -> None:
    root = Path(entry["path"])
    _check_git_environment()
    common = Path(entry["common_dir"])
    record = _record(manager.state_dir, common)
    trust = shlex.join(["baton", "setup", "trust", str(root)])
    initial = None
    for step in (("verify",) if verify_only else ("setup", "verify")):
        approved = _approval(record, common)
        if approved is None:
            message = f"Setup is not trusted. Review the repository before granting trust with {trust}"
            if automatic and step == "setup":
                print(f"Skipping {entry['id']}. {message}", file=sys.stderr)
                return
            raise ProjectError(message)
        manager.validate_repo(entry)
        if unsafe_artifact_path(root):
            raise ProjectError(f"Unsafe checkout path: {root}")
        _require_checkout(root, common, entry["branch"])
        recipe = _recipe(root)
        if approved != recipe.fingerprint or (initial is not None and initial != approved):
            raise ProjectError(f"Worktree setup changed. Review the new files before granting trust with {trust}")
        if step not in recipe.scripts:
            raise ProjectError("No verify script in baton.toml.")
        initial = approved
        path, data = recipe.scripts[step]
        env = scrubbed_environment()
        for key in git(root, "rev-parse", "--local-env-vars").splitlines():
            env.pop(key, None)
        env.pop("BATON_ALLOW_UNTRUSTED_WRITES", None)
        env.update(BATON_PROJECT_UUID=project["uuid"], BATON_SLOT=project["slot"], BATON_REPO_ID=entry["id"],
                   BATON_BRANCH=entry["branch"], BATON_WORKTREE=str(root))
        print(f"baton: {entry['id']} {step} {path} in {root}", file=sys.stderr, flush=True)
        _launch(path, data, root, env, record.parent)
        if "verify" not in recipe.scripts:
            return


def _retry(project: dict[str, Any], entry: dict[str, Any]) -> str:
    retry = ["baton", "setup", "run", entry["id"], "--canonical", "--selector", project["uuid"]]
    if name := member_name(entry):
        retry.extend(["--member", name])
    return shlex.join(retry)


def after_creation(manager: Any, project: dict[str, Any], entries: list[dict[str, Any]]) -> None:
    def interrupt(signum: int, frame: object) -> None:
        raise SystemExit(128 + signum)

    failed = False
    for index, entry in enumerate(entries):
        if not os.path.lexists(Path(entry["path"]) / DECLARATION):
            continue
        try:
            with _setup_signals(interrupt):
                _execute(manager, project, entry, automatic=True)
        except (SystemExit, KeyboardInterrupt):
            print("Registration completed. Worktree setup interrupted.", file=sys.stderr)
            for pending in entries[index:]:
                if os.path.lexists(Path(pending["path"]) / DECLARATION):
                    print(f"Retry with {_retry(project, pending)}", file=sys.stderr)
            raise
        except (ProjectError, OSError, ValueError, subprocess.TimeoutExpired) as error:
            failed = True
            print(f"{entry['id']} at {entry['path']}: {error}\nRetry with {_retry(project, entry)}",
                  file=sys.stderr, flush=True)
    if failed:
        raise ProjectError("Registration completed. Worktree setup failed.")


def run(manager: Any, args: argparse.Namespace) -> None:
    project = manager.project(args.selector)
    if project["state"] != "active" or project.get("pending_abandon"):
        raise ProjectError("Worktree setup requires an active project with no pending operation.")
    repos = {repo["id"]: repo for repo in project["repos"]}
    repo = repos.get(args.repo if args.canonical else manager.resolve_repo(args.repo))
    if not repo:
        raise ProjectError(f"Repository is not part of project: {args.repo}")
    entry = manager.member_for(repo, args.member)
    _execute(manager, project, entry, verify_only=args.setup_action == "verify")
