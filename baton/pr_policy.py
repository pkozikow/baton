"""Evaluate verified PR checks against explicit effective GitHub policy."""

from dataclasses import dataclass
from typing import Any

from .pr_monitor import (_check_outcome, _more, _nodes, _object, _text,
                         fingerprint, SHA, Unavailable)

PASSING = {"SUCCESS", "NEUTRAL", "SKIPPED"}
PENDING = {"EXPECTED", "PENDING"}
OPTIONAL_BLOCKING_FAILURES = {"FAILURE", "ERROR", "TIMED_OUT"}
OPTIONAL_RELEVANT = OPTIONAL_BLOCKING_FAILURES | PENDING | {"SUCCESS"}
CHECK_LIMIT = 100
NON_STATUS_RULES = {
    "creation", "update", "deletion", "required_linear_history", "non_fast_forward", "merge_queue",
    "required_deployments", "required_signatures", "pull_request", "commit_message_pattern",
    "commit_author_email_pattern", "committer_email_pattern", "commit_subject_pattern",
    "branch_name_pattern", "tag_name_pattern", "code_scanning", "copilot_code_review",
    "file_path_restriction", "max_file_path_length", "file_extension_restriction", "max_file_size",
}


@dataclass(frozen=True)
class Policy:
    checks: tuple[tuple[str, int | None], ...]
    review_count: int
    review_required: bool
    unsupported_reviews: bool
    up_to_date: bool
    revision: str


def _app(value: Any) -> int | None:
    if value is None or type(value) is int and value == -1:
        return None
    if type(value) is int and value > 0:
        return value
    raise Unavailable("GitHub check source is unavailable")


def _list(value: Any, limit: int = CHECK_LIMIT) -> list[Any]:
    if not isinstance(value, list) or len(value) > limit:
        raise Unavailable("GitHub evidence is incomplete or malformed")
    return value


def _bool(data: dict[str, Any], name: str, default: bool | None = False) -> bool:
    value = data.get(name, default)
    if type(value) is not bool:
        raise Unavailable("GitHub evidence is malformed")
    return value


def _review_requirements(value: Any, code_owner: str) -> tuple[int, bool, bool]:
    review = _object(value)
    count = review.get("required_approving_review_count")
    if type(count) is not int or not 0 <= count <= 100:
        raise Unavailable("GitHub required review count is unavailable")
    # GitHub's review decision includes any extra attribution approval when the count is nonzero.
    _bool(review, "require_extra_approval_for_unattributed_changes")
    unsupported = bool(_list(review.get("required_reviewers", [])))
    required = count > 0 or _bool(review, code_owner) or _bool(review, "require_last_push_approval")
    return count, required, unsupported


def effective_policy(classic: dict[str, Any], rules: list[Any]) -> Policy:
    requirements = set()
    reviewed = []
    strict = False
    status = classic.get("required_status_checks")
    if status is not None:
        status = _object(status)
        strict = _bool(status, "strict", None)
        contexts = {_text(name) for name in _list(status.get("contexts"))}
        for value in _list(status.get("checks", [])):
            check = _object(value)
            if "app_id" not in check:
                raise Unavailable("Classic check source is unavailable")
            requirements.add((_text(check.get("context")), _app(check["app_id"])))
        if contexts - {name for name, _ in requirements}:
            raise Unavailable("Classic protection does not identify every required check source")
    if classic.get("required_pull_request_reviews") is not None:
        reviewed.append(_review_requirements(classic["required_pull_request_reviews"],
                                             "require_code_owner_reviews"))
    for item in _list(rules):
        rule = _object(item)
        kind = _text(rule.get("type"))
        if kind == "required_status_checks":
            params = _object(rule.get("parameters"))
            strict |= _bool(params, "strict_required_status_checks_policy", None)
            for value in _list(params.get("required_status_checks")):
                check = _object(value)
                requirements.add((_text(check.get("context")), _app(check.get("integration_id"))))
        elif kind == "pull_request":
            reviewed.append(_review_requirements(rule.get("parameters"), "require_code_owner_review"))
        elif kind not in NON_STATUS_RULES:
            raise Unavailable("GitHub reports an unsupported required-check rule")
    if len(requirements) > CHECK_LIMIT:
        raise Unavailable("Too many required check contexts to verify")
    requirements = tuple(sorted(requirements, key=lambda pair: (pair[0], pair[1] or 0)))
    return Policy(requirements, max((count for count, _, _ in reviewed), default=0),
                  any(required for _, required, _ in reviewed),
                  any(unsupported for _, _, unsupported in reviewed), strict,
                  fingerprint([classic, sorted(fingerprint(rule) for rule in rules)]))


def _contexts(commit: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    rollup = commit["statusCheckRollup"]
    if rollup is None:
        return [], True
    contexts = _object(_object(rollup).get("contexts"))
    return _nodes(contexts, CHECK_LIMIT), not _more(contexts)


def check_results(node: dict[str, Any], head: str, base: str | None, policy: Policy | None,
                  advisory_checks: frozenset[str] = frozenset()
                  ) -> tuple[dict[str, Any], bool]:
    commits = _nodes(node.get("commits"), 1)
    if not commits or _object(commits[0].get("commit")).get("oid") != head:
        raise Unavailable("PR head checks could not be verified")
    commit_oid = head
    alternate = None
    merge = node["potentialMergeCommit"]
    if merge is not None:
        merge = _object(merge)
        merge_oid = _text(merge.get("oid"))
        if not SHA.fullmatch(merge_oid) or merge_oid in (base, head):
            raise Unavailable("PR test merge commit identity is unavailable")
        observations, complete = _contexts(merge)
        # GitHub considers the head when the test merge commit has no reported status.
        if observations or not complete:
            parents = _object(merge.get("parents"))
            if base is None or _more(parents) or [parent.get("oid") for parent in _nodes(parents, 3)] != [base, head]:
                raise Unavailable("PR test merge commit does not match the current base and head")
            commit_oid = merge_oid
            alternate = observations, complete
    observations, complete = alternate or _contexts(commits[0]["commit"])
    runs = []
    for item in observations:
        identity = _text(item.get("id"))
        outcome = _check_outcome(item)
        if item["__typename"] == "CheckRun":
            context = _text(item.get("name"))
            suite = _object(item.get("checkSuite"))
            if _object(suite.get("commit")).get("oid") != commit_oid:
                raise Unavailable("GitHub check run does not match the verified commit")
            app = suite["app"]
            app_id = None if app is None else _app(_object(app)["databaseId"])
            timing = (item.get("startedAt"), item.get("completedAt"))
        else:
            context = _text(item.get("context"))
            app_id = None
            timing = (item.get("createdAt"), item.get("updatedAt"))
        runs.append((context, app_id, outcome, identity, timing))
    if len({run[3] for run in runs}) != len(runs):
        raise Unavailable("GitHub returned duplicate check identities")
    required = []
    possibly_required = set()
    ambiguous = False
    for name, app_id in policy.checks if policy else ():
        same_name = [run for run in runs if run[0] == name]
        candidates = [run for run in same_name if app_id is None or run[1] == app_id]
        unknown_source = [run for run in same_name if app_id is not None and run[1] is None]
        possibly_required.update(run[3] for run in candidates + unknown_source)
        if unknown_source or len(candidates) > 1:
            outcome = "unknown"
            ambiguous = True
        elif candidates:
            match, = candidates
            outcome = match[2]
        else:
            outcome = "PENDING"
        required.append(dict(context=name, app_id=app_id, outcome=outcome))
    optional_failures = [dict(context=name, app_id=app_id, outcome=outcome)
                         for name, app_id, outcome, identity, _ in runs
                         if policy is not None and identity not in possibly_required and outcome not in PASSING | PENDING]
    if required:
        effective_runs = [run for run in runs if run[3] in possibly_required]
        outcomes = {check["outcome"] for check in required}
        failures = outcomes - PASSING - PENDING
    else:
        effective_runs = [run for run in runs if run[0] not in advisory_checks and run[2] in OPTIONAL_RELEVANT]
        outcomes = {run[2] for run in effective_runs}
        failures = outcomes & OPTIONAL_BLOCKING_FAILURES
    if not complete or not policy or ambiguous:
        state = "unknown"
    elif failures:
        state = "failed"
    elif outcomes & PENDING:
        state = "pending"
    else:
        state = "passed" if required else "not_required"
    revision = None
    if policy is not None and state != "unknown":
        evidence = [commit_oid, policy.revision, sorted(effective_runs, key=lambda run: run[3])]
        if not required and advisory_checks:
            evidence.append(sorted(advisory_checks))
        revision = fingerprint(evidence)
    return dict(state=state, required=required, optional_failures=optional_failures, stable=False,
                revision=revision), complete and not ambiguous
