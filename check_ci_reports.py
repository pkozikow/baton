"""Require CI reports and execution of dependency-sensitive integration coverage."""

import argparse
import json
from pathlib import Path
import sys
from typing import Any


REQUIRED_CORE_TESTS = frozenset({
    "test_build_provenance.BuildProvenanceTest.test_wheel_contains_runtime_and_working_entrypoints",
    "test_build_provenance.BuildProvenanceTest.test_sdist_contains_focus_guidance",
    "test_build_provenance.BuildProvenanceTest.test_sdist_stamp_survives_when_git_is_unavailable",
    "test_build_provenance.BuildProvenanceTest.test_missing_or_invalid_stamp_is_unverifiable_without_git",
    "test_build_provenance.BuildProvenanceTest.test_real_checkout_overrides_a_preserved_stamp",
    "test_native_retirement_compat.NativeRetirementCompatibilityTest.test_missing_merged_members_have_native_position_constraints",
    "test_native_retirement_compat.NativeRetirementCompatibilityTest.test_local_unstack_preserves_sibling_group_with_missing_merged_root",
    "test_native_retirement_compat.NativeRetirementCompatibilityTest.test_normal_rebase_supports_missing_merged_root_after_local_default_fetch",
})


def check_reports(directory: Path, core_shards: int = 1) -> list[str]:
    errors: list[str] = []
    core = ["core"] if core_shards == 1 else [f"core-{i}" for i in range(1, core_shards + 1)]
    outcomes: dict[str, list[str]] = {}
    discovered = None
    for name in [*core, "skills"]:
        path = directory / f"{name}.json"
        try:
            report: dict[str, Any] = json.loads(path.read_text())
            tests = report["tests"]
            if not report["successful"] or report["tests_run"] <= 0:
                errors.append(f"{path}: no successful test run")
            if report["selected_tests"] != report["tests_run"] or len(tests) != report["tests_run"]:
                errors.append(f"{path}: selected/executed test counts differ")
            if not any(test['status'] == 'passed' for test in tests):
                errors.append(f"{path}: no passing tests")
            if name in core:
                if core_shards > 1:
                    ids = sorted(report["discovered_ids"])
                    if discovered is not None and discovered != ids:
                        errors.append(f"{path}: core shards discovered different tests")
                    discovered = ids
                for test in tests:
                    outcomes.setdefault(test["id"], []).append(test["status"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"{path}: invalid or missing report: {exc}")
    if discovered is not None and (sorted(outcomes) != discovered or any(len(v) != 1 for v in outcomes.values())):
        errors.append("core shards must execute every discovered test exactly once")
    for test_id in sorted(REQUIRED_CORE_TESTS):
        if outcomes.get(test_id) != ["passed"]:
            errors.append(f"required test {test_id} must pass exactly once; got {outcomes.get(test_id, [])}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--core-shards", type=int, default=1)
    args = parser.parse_args()
    errors = check_reports(args.directory, args.core_shards)
    for error in errors:
        print(error, file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
