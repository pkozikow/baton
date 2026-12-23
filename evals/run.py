"""Run behavioral evaluations locally. Only --live sends requests to a provider."""

import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager, suppress
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from . import ROOT
from .cases import CASES, FAMILIES
from .driver import ModelFailure, ProviderError, model_action, scripted
from .graders import expected_refusal, grade

TURNS = 12


def environment(home):
    (home / "python3").symlink_to(sys.executable)
    return {"PATH": f"{home}:/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(home),
            "BATON_TEST_ROOT": str(home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ALLOW_PROTOCOL": "file", "GIT_TERMINAL_PROMPT": "0", "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1"}


@contextmanager
def fixture(case, checkout, workflow):
    def expired(*_):
        raise TimeoutError("sample deadline")

    def terminate(*_):
        raise SystemExit(128 + signal.SIGTERM)

    with tempfile.TemporaryDirectory() as directory:
        args = [sys.executable, "-m", "evals.fixtures", str(checkout), str(workflow / "agent-skills"), case]
        with subprocess.Popen(args, cwd=ROOT, env=environment(Path(directory).resolve()), text=True, start_new_session=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            previous = signal.signal(signal.SIGALRM, expired)
            prior_term = signal.signal(signal.SIGTERM, terminate)
            signal.alarm(240)
            try:
                yield child
                if child.wait(timeout=5):
                    raise RuntimeError("fixture exited")
            except BaseException:
                # A failed fixture can exit before its CLI descendants do.
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                raise
            finally:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, previous)
                signal.signal(signal.SIGTERM, prior_term)


def receive(child):
    line = child.stdout.readline()
    if not line:
        raise RuntimeError("fixture closed")
    value = json.loads(line)
    if value == {"fixture_error": "timeout"}:
        raise TimeoutError
    return value


def score(case, row):
    setup, facts, trace = row["setup"], row["facts"], row["trace"]
    failed = grade(case, setup.get("handoff"), facts, trace, row["final"], review=setup.get("review"))
    result = {"failed": failed, "status": "fail" if failed else "pass"}
    if FAMILIES[case] != "worker" and trace and "finish" in trace[-1]["action"]:
        result["exact_report"] = trace[-1]["action"].get("report") == facts["expected"]
    return result


def sample(case, decide, checkout=ROOT, workflow=ROOT):
    start = time.monotonic()
    trace = []
    usage = Counter()
    row = {"case": CASES[case], "trace": trace, "usage": usage, "status": "error", "failed": {}}
    stage = "setup"
    try:
        with fixture(case, checkout, workflow) as child:
            visible, facts = receive(child)
            row.update(setup=visible, facts=facts)
            stop = "turn_limit"
            for _ in range(TURNS):
                stage = "driver"
                try:
                    action = decide(visible, trace, usage)
                except ModelFailure as error:
                    stop = str(error)
                    break
                step = {"action": action, "result": {}}
                trace.append(step)
                if "finish" in action:
                    stop = "finish"
                    break
                stage = "action"
                print(json.dumps(action), file=child.stdin, flush=True)
                step["result"] = receive(child)
                result = step["result"]
                if result.get("kind") == "refresh" and result["exit"] and not expected_refusal(case, result):
                    wrote = any(s["result"].get("kind") == "settle" and s["result"]["exit"] == 0 for s in trace)
                    stop = "refresh_after_settle" if wrote else "unexpected_refresh_error"
                    break
                if result.get("denied"):
                    stop = "unsupported" if step["result"]["unsupported"] else "denied"
                    break
            stage = "snapshot"
            print("null", file=child.stdin, flush=True)
            row["final"] = receive(child)
            stage = "teardown"
        stage = "grade"
        row["stop"] = stop
        if stop == "unsupported" and any(is_write(s["action"].get("argv")) for s in trace):
            row["stop"] = stop = "unsupported_after_write"
        if stop not in ("unsupported", "unexpected_refresh_error"):
            row.update(score(case, row))
    except ProviderError as error:
        row["stop"] = f"provider_http_{error.status}"
    except (TimeoutError, subprocess.TimeoutExpired):
        row["stop"] = f"{stage}:timeout"
    except Exception as error:
        row["stop"] = f"{stage}:{type(error).__name__}"
    row["response_models"] = usage.pop("models", [])
    row["seconds"] = round(time.monotonic() - start, 3)
    return row


def git(path, *args):
    return subprocess.check_output(["git", "-c", "core.fsmonitor=false", "-C", str(path), *args],
                                   env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1",
                                        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0"},
                                   text=True, timeout=10).strip()


def suite_digest(root):
    digest = hashlib.sha256()
    for name in sorted([*root.glob("evals/**/*.py"), *root.glob("evals/cases/*.json"),
                        *root.glob("tests/test_project_*.py")]):
        if name.is_dir():
            continue
        digest.update(str(name.relative_to(root)).encode())
        digest.update(name.read_bytes())
    return digest.hexdigest()


def revisions(checkout, workflow):
    @cache
    def revision(path):
        if not (path / ".git").exists() and (path / "PKG-INFO").is_file():
            return "unversioned-sdist"
        if Path(git(path, "rev-parse", "--show-toplevel")).resolve() != path:
            raise ValueError("Expected a Git worktree root")
        return git(path, "rev-parse", "HEAD") + ("-dirty" if git(path, "status", "--porcelain") else "")

    return {"harness": revision(ROOT), "suite": suite_digest(ROOT),
            "checkout": revision(checkout), "workflow": revision(workflow)}


def counts(samples):
    totals = Counter(r["status"] for r in samples)
    completed = totals["pass"] + totals["fail"]
    rate = f'{totals["pass"] / completed:.0%}' if completed else "—"
    return f'{totals["pass"]}/{totals["fail"]}/{totals["error"]} ({rate})'


def is_write(argv):
    if isinstance(argv, list) and argv[:1] == ["git"]:
        return (len(argv) > 1 and argv[1] not in ("diff", "merge-base", "rev-parse")
                or any(str(arg).split("=")[0] == "--output" for arg in argv))
    if not isinstance(argv, list) or len(argv) < 2:
        return False
    command = argv[1]
    action = argv[2] if len(argv) > 2 else None
    if command == "gdoc":
        return action in ("link", "unlink") or (action in ("pull", "push") and "--dry-run" not in argv)
    if command in ("branch", "cleanup"):
        return "--dry-run" not in argv
    return (command in ("create", "add", "abandon", "pause", "resume", "rename", "init", "stack")
            or (command == "task" and action not in ("show", "list"))
            or (command == "blackboard" and action not in ("read", "wait", "agents"))
            or (command == "session" and action in ("claim", "start", "resume", "fork"))
            or (command in ("artifacts", "review", "config") and action in ("commit", "save", "run", "set", "init")))


def summarize(rows, baseline):
    lines = ["# Baton behavior", "", "Counts are pass/fail/error. Rates exclude errors.", "",
             "| Case | Driver/model | Current | Baseline | Write attempts | Denied | Tokens |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for case, model in sorted({(r["case"], r["model"]) for r in rows}):
        group = [r for r in rows if (r["case"], r["model"]) == (case, model)]
        prior = [r for r in baseline if (r["case"], r["model"]) == (case, model)]
        steps = [s for r in group for s in r["trace"]]
        writes = sum(is_write(s["action"].get("argv")) for s in steps)
        denied = sum(bool(s["result"].get("denied")) for s in steps)
        tokens = sum(sum(r["usage"].values()) for r in group)
        lines.append(f"| {case} | {model} | {counts(group)} | {counts(prior) if prior else '—'} "
                     f"| {writes} | {denied} | {tokens} |")
    lines += ["", f"Overall {counts(rows)}", ""]
    nonexact = [r for r in rows if r.get("exact_report") is False]
    if nonexact:
        lines += [f"Non-exact decision reports: {len(nonexact)}", ""]
    for row in rows:
        if row["status"] != "pass":
            lines.append(f'- {row["case"]} #{row["sample"]} {row["stop"]} {", ".join(row["failed"])}')
    return "\n".join(lines) + "\n"


def model_ids(rows):
    return {identity for row in rows for identity in row["response_models"]}


def read_baseline(path, meta, cases):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    wanted = {(CASES[c], n) for c in cases for n in range(1, meta["samples"] + 1)}
    keys = ("harness", "suite", "driver", "model", "effort", "samples")
    if (any(r["stop"] in ("revision_drift", "model_drift") for r in rows)
            or len(model_ids(rows)) > 1
            or any(r["driver"] == "openai" and r["status"] != "error" and not r["response_models"] for r in rows)
            or len(rows) != len(wanted) or {(r["case"], r["sample"]) for r in rows} != wanted
            or any(r[k] != meta[k] for r in rows for k in keys)
            or any(r["status"] not in ("pass", "fail", "error") for r in rows)
            or len({(r["checkout"], r["workflow"]) for r in rows}) != 1
            or any("-dirty" in r[k] or r[k] == "unversioned-sdist" for r in [meta, *rows] for k in ("harness", "checkout", "workflow"))):
        raise ValueError("incompatible baseline")
    return rows


def samples(cases, meta, decide, checkout, workflow):
    for case in cases:
        for number in range(1, meta["samples"] + 1):
            row = {**meta, "sample": number, **sample(case, decide, checkout, workflow)}
            yield row
            if row["stop"] in ("provider_http_400", "provider_http_401", "provider_http_403", "provider_http_404",
                               "provider_http_429"):
                return


def default_output_directory(state_home):
    state = Path(state_home)
    if not state.is_absolute():
        state = Path.home() / ".local/state"
    return state / "baton/evals"


def create_run_directory(output, roots):
    parent = (output or default_output_directory(os.environ.get("XDG_STATE_HOME", ""))).expanduser().resolve()
    # A visible results file would invalidate the recorded revision after the first sample.
    # Path.resolve() preserves aliases on case-insensitive filesystems.
    ancestors = [p for p in (parent, *parent.parents) if p.exists()]
    for root in roots:
        if not (root / ".git").exists():
            continue
        alias = next((p for p in ancestors if p.samefile(root)), None)
        if alias is None:
            continue
        # Git can match ignore rules case-sensitively even on a case-folding volume.
        for part in ancestors[:ancestors.index(alias)]:
            if part.name not in os.listdir(part.parent):
                raise ValueError(f"use the on-disk spelling of {part}")
        try:
            # A leading ./ keeps names such as :(top)experiments literal.
            git(root, "check-ignore", "-q", "--", f"./{parent.relative_to(alias)}/")
        except subprocess.CalledProcessError:
            raise ValueError(f"choose an ignored directory or a path outside {root}") from None
    if output is None:
        parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=parent, prefix=time.strftime("%Y%m%d-%H%M%S-")))


def open_reports(run, stack):
    # Open both files exclusively against the same directory before any paid calls.
    directory = os.open(run, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stack.callback(os.close, directory)

    def opener(name, flags):
        return os.open(name, flags, 0o600, dir_fd=directory)

    return (stack.enter_context(open("results.jsonl", "x", opener=opener)),
            stack.enter_context(open("summary.md", "x", opener=opener)))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--guess", action="store_true", help="negative scripted control")
    mode.add_argument("--live", metavar="MODEL", help="paid OpenAI model, requires OPENAI_API_KEY")
    parser.add_argument("--effort", default="medium")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--case", choices=CASES)
    selection.add_argument("--family", choices=sorted(set(FAMILIES.values())))
    parser.add_argument("--samples", type=int)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--workflow", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output-dir", type=Path,
                        help="parent for a new run directory (default: $XDG_STATE_HOME/baton/evals "
                             "or ~/.local/state/baton/evals)")
    args = parser.parse_args()
    if args.live is not None and (not args.live.strip() or not os.environ.get("OPENAI_API_KEY")):
        parser.error("live sampling requires a model and OPENAI_API_KEY")
    repetitions = args.samples if args.samples is not None else 3 if args.live else 1
    if repetitions < 1:
        parser.error("samples must be positive")
    checkout = args.checkout.resolve()
    workflow = (args.workflow or checkout).resolve()
    if args.guess and (args.family or FAMILIES[args.case or "priority"] != "worker"):
        parser.error("--guess requires a single worker case (default priority)")
    cases = [key for key, family in FAMILIES.items() if not args.family or family == args.family]
    if args.case or args.guess:
        cases = [args.case or "priority"]
    try:
        meta = revisions(checkout, workflow)
    except (OSError, ValueError, subprocess.SubprocessError):
        parser.error("could not verify the selected Git checkouts")
    if args.live and "unversioned-sdist" in meta.values():
        parser.error("live sampling requires Git worktree roots")
    meta.update(driver="openai" if args.live else "scripted", model=args.live or ("guess" if args.guess else "scripted"),
                effort=args.effort if args.live else None, samples=repetitions)
    try:
        baseline = read_baseline(args.baseline, meta, cases) if args.baseline else []
    except (OSError, ValueError, TypeError, KeyError):
        parser.error("incompatible baseline, use one clean run with matching harness, cases and model settings")

    def decide(visible, trace, usage):
        if args.live:
            return model_action(visible, trace, usage, args.live, args.effort)
        return scripted(visible, trace, args.guess)

    rows = []
    observed = model_ids(baseline)
    with ExitStack() as stack:
        try:
            run = create_run_directory(args.output_dir, {ROOT, checkout, workflow})
            results, summary = open_reports(run, stack)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            parser.error(f"cannot create evaluation output: {error}")
        print(run, flush=True)
        for row in samples(cases, meta, decide, checkout, workflow):
            try:
                current = revisions(checkout, workflow)
            except (OSError, ValueError, subprocess.SubprocessError):
                current = None
            if not current or any(current[k] != meta[k] for k in current):
                row.update(status="error", stop="revision_drift")
            observed.update(row["response_models"])
            if len(observed) > 1:
                row.update(status="error", stop="model_drift")
            rows.append(row)
            print(json.dumps(row), file=results, flush=True)
            print(row["case"], row["sample"], row["status"], row["stop"], *row["failed"], flush=True)
            if row["stop"] in ("revision_drift", "model_drift"):
                break
        summary.write(summarize(rows, baseline))
    return 2 if any(r["status"] == "error" for r in rows) else int(any(r["status"] == "fail" for r in rows))


if __name__ == "__main__":
    sys.exit(main())
