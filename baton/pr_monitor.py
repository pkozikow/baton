"""Observe one registered branch's pull request across bounded polling rounds."""

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re
import shlex
import subprocess
import time
from typing import Any

from .web import prs

IDENTITY = "id number state headRefName headRefOid baseRefName isCrossRepository"
DISCOVERY = """
query DiscoverPullRequests($owner: String!, $repo: String!, $branch: String!) {
  repository(owner: $owner, name: $repo) {
    nameWithOwner
    pullRequests(headRefName: $branch, first: 20, orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage }
      nodes { %s }
    }
  }
}
""" % IDENTITY
DETAIL = """
query ObservePullRequest($id: ID!) {
  node(id: $id) {
    ... on PullRequest {
      %s
      repository { nameWithOwner }
      reviewDecision
      mergeable
      reviews(last: 1, states: [APPROVED, CHANGES_REQUESTED, COMMENTED, DISMISSED]) {
        nodes { id submittedAt }
      }
      comments(last: 1) { nodes { id createdAt } }
      commits(last: 1) {
        nodes {
          commit {
            oid
            statusCheckRollup {
              contexts(first: 100) {
                pageInfo { hasNextPage }
                nodes {
                  __typename
                  ... on CheckRun { status conclusion isRequired(pullRequestId: $id) }
                  ... on StatusContext { state isRequired(pullRequestId: $id) }
                }
              }
            }
          }
        }
      }
    }
  }
}
""" % IDENTITY

RESULT_FIELDS = ("number", "url", "state", "head", "base", "checks", "check_failure", "conflict",
                 "review_decision", "review", "comment")
CHECK_FIELDS = ("checks", "check_failure")
FAILURE = {"FAILURE", "ERROR", "TIMED_OUT", "STARTUP_FAILURE", "ACTION_REQUIRED"}
SHA = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"github[.]com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Unavailable(ValueError):
    def __init__(self, message: str, *, rate_limited: bool = False) -> None:
        super().__init__(message)
        self.rate_limited = rate_limited


def _rate_limit(target: dict[str, Any]) -> None:
    event = target.get("cooldown_event")
    if event is not None:
        event.set()
    raise Unavailable("GitHub PR lookup rate limited", rate_limited=True)


def _http_payload(target: dict[str, Any], output: str) -> tuple[int, str, str]:
    headers, _, body = output.replace("\r\n", "\n").partition("\n\n")
    status = re.match(r"HTTP/[0-9.]+ (\d{3})\b", headers)
    if status is None:
        raise Unavailable("GitHub HTTP response is unavailable")
    code = int(status[1])
    if code == 429 or code == 403 and (
            "rate limit" in body.lower() or any(line.lower() == "x-ratelimit-remaining: 0"
                                                or line.lower().startswith("retry-after:")
                                                for line in headers.splitlines())):
        _rate_limit(target)
    return code, headers, body


@dataclass(frozen=True)
class Pull:
    id: str
    number: int
    state: str
    head: str
    base: str


def _graphql(target: dict[str, Any], query: str, deadline: float, **variables: str) -> dict[str, Any]:
    limited = target.get("cooldown_event")
    if limited is not None and limited.is_set():
        raise Unavailable("GitHub PR lookup rate limited", rate_limited=True)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Unavailable("PR lookup time budget exhausted")
    limit = target.get("output_limit")
    args = ["gh", "api", "graphql", "--hostname", "github.com"]
    if limit is not None:
        args.append("--include")
    args.extend(("-f", f"query={query}"))
    for name, value in variables.items():
        args.extend(("-f", f"{name}={value}"))
    try:
        kwargs = {"output_limit": limit} if limit is not None else {}
        code, output = prs._run(args, target["source"], min(prs.CALL_TIMEOUT, remaining), **kwargs)
        if limit is not None:
            status, _, output = _http_payload(target, output)
            if status != 200:
                raise Unavailable("GitHub PR lookup denied or unavailable")
        response = json.loads(output)
    except Unavailable:
        raise
    except FileNotFoundError:
        raise Unavailable("gh is not installed") from None
    except subprocess.TimeoutExpired:
        raise Unavailable("PR lookup timed out") from None
    except prs.ResponseTooLarge:
        raise Unavailable("GitHub response exceeds the byte limit") from None
    except (OSError, ValueError):
        raise Unavailable("PR lookup unavailable") from None
    response = _object(response)
    errors = response.get("errors")
    rate_limited = (
        isinstance(errors, list) and any(isinstance(error, dict) and error.get("type") == "RATE_LIMITED"
                                         for error in errors)
        or code != 0 and "rate limit" in str(response.get("message", "")).lower()
    )
    if rate_limited:
        _rate_limit(target)
    if code != 0 or errors:
        raise Unavailable("PR lookup unavailable")
    return _object(response.get("data"))


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise Unavailable("Malformed PR response")
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise Unavailable("Malformed PR response")
    return value


def _nodes(connection: Any, limit: int) -> list[dict[str, Any]]:
    values = _object(connection).get("nodes")
    if not isinstance(values, list) or len(values) > limit:
        raise Unavailable("Malformed PR response")
    return [_object(value) for value in values]


def _more(connection: dict[str, Any]) -> bool:
    value = _object(connection.get("pageInfo")).get("hasNextPage")
    if type(value) is not bool:
        raise Unavailable("Malformed PR response")
    return value


def _matches_origin(value: Any, repository: str) -> bool:
    return _text(_object(value).get("nameWithOwner")).casefold() == repository.casefold()


def _pull(node: dict[str, Any], branch: str) -> Pull | None:
    fork = node.get("isCrossRepository")
    if type(fork) is not bool:
        raise Unavailable("Malformed PR response")
    if fork or _text(node.get("headRefName")) != branch:
        return None
    number = node.get("number")
    state = _text(node.get("state"))
    head = _text(node.get("headRefOid"))
    if type(number) is not int or number < 1 or state not in prs.STATES or not SHA.fullmatch(head):
        raise Unavailable("Malformed PR response")
    return Pull(_text(node.get("id")), number, state, head, _text(node.get("baseRefName")))


def _check_outcome(node: dict[str, Any]) -> str:
    kind = node.get("__typename")
    if kind == "StatusContext":
        state = _text(node.get("state"))
        if state in {"SUCCESS", "PENDING", "EXPECTED", "ERROR", "FAILURE"}:
            return state
    if kind == "CheckRun" and "conclusion" in node:
        status = _text(node.get("status"))
        conclusion = node["conclusion"]
        if status == "COMPLETED" and conclusion in (
            "SUCCESS", "FAILURE", "ERROR", "TIMED_OUT", "STARTUP_FAILURE", "ACTION_REQUIRED",
            "CANCELLED", "SKIPPED", "NEUTRAL", "STALE",
        ):
            return conclusion
        if conclusion is None and status in ("EXPECTED", "IN_PROGRESS", "PENDING", "QUEUED", "REQUESTED", "WAITING"):
            return "PENDING"
    raise Unavailable("Malformed PR check response")


def _checks(node: dict[str, Any], head: str) -> tuple[dict[str, Any], str | None]:
    commits = _nodes(node.get("commits"), 1)
    if not commits or _object(commits[0].get("commit")).get("oid") != head:
        raise Unavailable("PR head checks could not be verified")
    commit = commits[0]["commit"]
    if "statusCheckRollup" in commit and commit["statusCheckRollup"] is None:
        return {"checks": "unknown", "check_failure": False}, None
    contexts = _object(_object(commit.get("statusCheckRollup")).get("contexts"))
    required = set()
    failure = False
    for check in _nodes(contexts, 100):
        outcome = _check_outcome(check)
        is_required = check.get("isRequired")
        if type(is_required) is not bool:
            raise Unavailable("Malformed PR check response")
        failure |= outcome in FAILURE
        if is_required:
            required.add(outcome)
    if _more(contexts):
        return ({"check_failure": True} if failure else {}), "PR check results are incomplete"
    if required & FAILURE:
        result = "failed"
    elif required & {"PENDING", "EXPECTED"}:
        result = "pending"
    elif required == {"SUCCESS"}:
        result = "passed"
    else:
        result = "unknown"
    return {"checks": result, "check_failure": failure}, None


def _timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is not None:
            return parsed
    except ValueError:
        pass
    raise Unavailable("Malformed PR activity timestamp")


def _activity(connection: Any, field: str) -> dict[str, str] | None:
    nodes = _nodes(connection, 1)
    if not nodes:
        return None
    timestamp = _text(nodes[0].get(field))
    _timestamp(timestamp)
    return {"id": _text(nodes[0].get("id")), "timestamp": timestamp}


def _details(node: dict[str, Any], head: str, warnings: list[str]) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    decision = node.get("reviewDecision")
    if "reviewDecision" in node and decision in (None, "APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED"):
        snapshot["review_decision"] = decision
    else:
        warnings.append("PR review decision unavailable")
    mergeable = node.get("mergeable")
    if mergeable in ("MERGEABLE", "CONFLICTING"):
        snapshot["conflict"] = mergeable == "CONFLICTING"
    elif mergeable != "UNKNOWN":
        warnings.append("PR mergeability unavailable")
    for key, connection, field in (("review", "reviews", "submittedAt"), ("comment", "comments", "createdAt")):
        try:
            snapshot[key] = _activity(node.get(connection), field)
        except Unavailable:
            warnings.append(f"PR {key} activity unavailable")
    try:
        checks, warning = _checks(node, head)
        snapshot.update(checks)
        if warning:
            warnings.append(warning)
    except Unavailable as error:
        warnings.append(str(error))
    return snapshot


def _pull_candidates(connection: dict[str, Any], branch: str, warnings: list[str]
                     ) -> tuple[list[Pull], list[Pull], bool, list[dict[str, Any]]]:
    complete = not _more(connection)
    if not complete:
        warnings.append("PR discovery is incomplete")
    nodes = _nodes(connection, 20)
    pulls = [pull for node in nodes if (pull := _pull(node, branch)) is not None]
    if len({p.id for p in pulls}) != len(pulls) or len({p.number for p in pulls}) != len(pulls):
        raise Unavailable("Malformed PR discovery response")
    open_pulls = [p for p in pulls if p.state == "OPEN"]
    return pulls, open_pulls, complete, nodes

class Tracker:
    """Store the last verified observation and health for one live branch."""

    def __init__(self) -> None:
        self._pull: Pull | None = None
        self._previous_ids: set[str] | None = None
        self._fields: dict[str, Any] = {}
        self._activity_ids: dict[str, set[str]] = {}

    def sample(self, target: dict[str, Any], deadline: float) -> dict[str, Any]:
        changes: dict[str, list[Any]] = {}
        warnings: list[str] = []
        suggestion = None
        current = self._fields
        usable = False
        rate_limited = False
        try:
            changes, suggestion, current = self._sample(target, deadline, warnings)
            usable = True
        except Unavailable as error:
            warnings.append(str(error))
            rate_limited = error.rate_limited
        degraded = bool(warnings)
        result = {
            **dict.fromkeys(RESULT_FIELDS),
            **current,
            "changes": changes,
            "warning": "; ".join(warnings) if warnings else None,
            "usable": usable,
            "suggestion": suggestion,
            "rate_limited": rate_limited,
            "stale": bool(self._fields) and degraded,
        }
        return result

    def _select(self, pulls: list[Pull], open_pulls: list[Pull], complete: bool,
                target: dict[str, Any], warnings: list[str], *, allow_wrong_base: bool = False) -> Pull | None:
        previous = self._pull
        known = next((p for p in pulls if previous and p.id == previous.id), None)
        expected = [p for p in open_pulls if p.base == target["base"]]
        if len(open_pulls) > 1:
            warnings.append("Multiple open PRs for this branch")
        if any(p.base != target["base"] for p in open_pulls):
            warnings.append("Open PR targets an unexpected base")
        if (allow_wrong_base and complete and known and known.state != "OPEN"
                and len(open_pulls) == 1 and open_pulls[0].head == target["tip"]):
            return open_pulls[0]
        if previous and known and (previous.state == "OPEN" or known.state == "OPEN"):
            return known
        if complete and len(expected) == 1:
            return expected[0]
        if complete and allow_wrong_base and len(open_pulls) == 1:
            return open_pulls[0]
        terminal = [p for p in pulls if p.state != "OPEN" and p.head == target["tip"]]
        if known:
            if complete and not open_pulls and target["base"] is not None:
                if len(terminal) > 1:
                    raise Unavailable("Multiple terminal PRs match the local tip")
                if terminal and terminal[0].number > known.number:
                    return terminal[0]
            return known
        if self._pull:
            raise Unavailable("Previously observed PR missing from discovery")
        if target["base"] is None:
            raise Unavailable("Expected PR base unavailable")
        if not complete or open_pulls:
            raise Unavailable("PR selection could not be verified")
        if len(terminal) > 1:
            raise Unavailable("Multiple terminal PRs match the local tip")
        return terminal[0] if terminal else None

    def _discover(self, target: dict[str, Any], deadline: float, warnings: list[str],
                  query: str = DISCOVERY) -> tuple[str, list[Pull], list[Pull], bool, list[dict[str, Any]]]:
        match = REPOSITORY.fullmatch(target["repository"])
        if not match:
            raise Unavailable("PR repository unavailable")
        owner, repo = match.groups()
        repository = f"{owner}/{repo}"
        branch = target["branch"]
        data = _graphql(target, query, deadline, owner=owner, repo=repo, branch=branch)
        remote = _object(data.get("repository"))
        if not _matches_origin(remote, repository):
            raise Unavailable("PR repository did not match the registered origin")
        return repository, *_pull_candidates(_object(remote.get("pullRequests")), branch, warnings)

    def _sample(self, target: dict[str, Any], deadline: float,
                warnings: list[str]) -> tuple[dict[str, list[Any]], str | None, dict[str, Any]]:
        repository, pulls, open_pulls, complete, _ = self._discover(target, deadline, warnings)
        branch = target["branch"]
        chosen = self._select(pulls, open_pulls, complete, target, warnings)
        if chosen is None:
            self._previous_ids = {p.id for p in pulls}
            return {}, None, {}

        data = _graphql(target, DETAIL, deadline, id=chosen.id)
        node = _object(data.get("node"))
        if not _matches_origin(node.get("repository"), repository) or _pull(node, branch) != chosen:
            raise Unavailable("PR changed during lookup")
        if chosen.base != target["base"] and "Open PR targets an unexpected base" not in warnings:
            warnings.append("PR targets an unexpected base")

        previous = self._pull
        new_pr = previous is None or previous.id != chosen.id
        retargeted = previous is not None and not new_pr and previous.base != chosen.base
        reset_checks = previous is not None and not new_pr and (retargeted or previous.head != chosen.head)
        fields = _details(node, chosen.head, warnings)
        fields.update(number=chosen.number, url=f"https://github.com/{repository}/pull/{chosen.number}",
                      state=chosen.state, head=chosen.head, base=chosen.base)
        changes = self._compare(fields, new_pr=new_pr, reset_checks=reset_checks, pull_id=chosen.id)
        self._pull = chosen
        self._previous_ids = {p.id for p in pulls} if complete else None
        suggestion = None
        if (complete and not open_pulls and not retargeted and chosen.state == "MERGED"
                and chosen.head == target["tip"] and chosen.base == target["base"] and target["member"]):
            suggestion = shlex.join(["baton", "branch", "cleanup", target["repo"], target["member"],
                                     "--selector", target["project"], "--dry-run"])
        return changes, suggestion, {key: self._fields[key] for key in fields}

    def _compare(self, fields: dict[str, Any], *, new_pr: bool, reset_checks: bool, pull_id: str) -> dict[str, list[Any]]:
        changes: dict[str, list[Any]] = {}
        if new_pr:
            if ((self._previous_ids is not None and pull_id not in self._previous_ids)
                    or (self._pull is not None and fields["state"] == "OPEN")):
                changes["state"] = [None, fields["state"]]
            self._activity_ids = {key: {fields[key]["id"]} for key in ("review", "comment") if fields.get(key)}
            self._fields = fields
            return changes
        if reset_checks:
            for field in (*CHECK_FIELDS, "conflict"):
                self._fields.pop(field, None)
        for field, value in fields.items():
            old = self._fields.get(field)
            if field in ("review", "comment") and value is not None:
                boundary = _timestamp(old["timestamp"]) if old else None
                when = _timestamp(value["timestamp"])
                if old and (value["id"] == old["id"] or when < boundary):
                    continue
                if not boundary or when > boundary:
                    self._activity_ids[field] = set()
                ids = self._activity_ids[field]
                if value["id"] in ids or len(ids) >= 100:
                    continue
                ids.add(value["id"])
            elif field in ("review", "comment") and old is not None:
                continue
            if field in self._fields and old != value:
                changes[field] = [old, value]
            self._fields[field] = value
        return changes
