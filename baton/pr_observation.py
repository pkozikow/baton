"""Detailed GitHub observations for PR status and wait."""

from concurrent.futures import Future, ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import time
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from .errors import ProjectError
from .manifest import entries, entry_stack_root, member_name
from .native import registered_stacks
from .pr_monitor import (DISCOVERY, IDENTITY, SHA, Pull, Tracker, Unavailable, _graphql, _http_payload, _matches_origin,
                         _more, _nodes, _object, _pull, _pull_candidates, _text, _timestamp, fingerprint)
from .pr_policy import Policy, _bool, _list, check_results, effective_policy
from .web import prs
from .web.attention import _base_status, _git as local_git, _head, read_stack_catalog

FAILED = object()
UNPROTECTED = object()
PAGE = 100
COMPARE_FILE_LIMIT = 300
REST_LIMIT = 4 * 1024 * 1024
Record = dict[str, Any]
HEAD_AND_BASE = "baseRefOid baseRef { target { oid } }"
DETAILED_DISCOVERY = DISCOVERY.replace(IDENTITY, f"{IDENTITY} {HEAD_AND_BASE}")
DETAILED_QUERY = """
query ObserveDetailedPullRequest($id: ID!) {
  node(id: $id) {
    ... on PullRequest {
      %s %s
      repository { nameWithOwner }
      isDraft
      mergeable
      reviewDecision
      changedFiles
      reviews(last: 100) {
        pageInfo { hasPreviousPage hasNextPage }
        nodes { id author { __typename login } state submittedAt commit { oid } }
      }
      comments(last: 100) {
        pageInfo { hasPreviousPage hasNextPage }
        nodes { id createdAt }
      }
      reviewThreads(first: 100) {
        pageInfo { hasNextPage }
        nodes { id isResolved }
      }
      commits(last: 1) { nodes { commit { ...MonitorCheckCommit } } }
      potentialMergeCommit {
        ...MonitorCheckCommit
        parents(first: 3) { nodes { oid } pageInfo { hasNextPage } }
      }
    }
  }
}
fragment MonitorCheckCommit on Commit {
  oid
  statusCheckRollup {
    contexts(first: 100) {
      pageInfo { hasNextPage }
      nodes {
        __typename
        ... on CheckRun {
          id name status conclusion startedAt completedAt
          checkSuite { app { databaseId } commit { oid } }
        }
        ... on StatusContext { id context state createdAt updatedAt }
      }
    }
  }
}
""" % (IDENTITY, HEAD_AND_BASE)
RECHECK_DEPENDENCIES = """
query RecheckPullRequestPredecessors {
  nodes(ids: IDS) {
    ... on PullRequest {
      %s %s mergeCommit { oid }
      repository { nameWithOwner }
    }
  }
}
""" % (IDENTITY, HEAD_AND_BASE)


def _sha(value: Any) -> str:
    text = _text(value)
    if not SHA.fullmatch(text):
        raise Unavailable("GitHub commit identity is unavailable")
    return text


def _base_oid(node: Record) -> str:
    # An open PR's baseRefOid can lag its live target branch.
    return _sha(_object(_object(node.get("baseRef")).get("target")).get("oid"))


def _rest(target: Record, suffix: str, deadline: float, *, unprotected: bool = False
          ) -> tuple[Any, bool]:
    limited = target.get("cooldown_event")
    if limited is not None and limited.is_set():
        raise Unavailable("GitHub PR lookup rate limited", rate_limited=True)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Unavailable("PR lookup time budget exhausted")
    repository = target["repository"].removeprefix("github.com/")
    args = ["gh", "api", "--hostname", "github.com", "--include", "-H", "Accept: application/vnd.github+json",
            f"repos/{repository}/{suffix}"]
    try:
        code, output = prs._run(args, target["source"], min(prs.CALL_TIMEOUT, remaining), output_limit=REST_LIMIT)
        status, headers, body = _http_payload(target, output)
        data = json.loads(body)
    except Unavailable:
        raise
    except prs.ResponseTooLarge:
        raise Unavailable("GitHub response exceeds the byte limit") from None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise Unavailable("GitHub REST lookup unavailable") from None
    if unprotected and status == 404 and isinstance(data, dict) and data.get("message") == "Branch not protected":
        return UNPROTECTED, False
    if code or status != 200:
        raise Unavailable("GitHub REST lookup denied or unavailable")
    more = any(line.lower().startswith("link:") and 'rel="next"' in line for line in headers.splitlines())
    return data, more


def _policy_page(target: Record, branch: str, deadline: float, classic: bool) -> Any:
    encoded = quote(branch, safe="")
    endpoint = f"branches/{encoded}/protection" if classic else f"rules/branches/{encoded}?per_page={PAGE}"
    data, more = _rest(target, endpoint, deadline, unprotected=classic)
    if more:
        raise Unavailable("GitHub policy is paginated")
    if not classic:
        return _list(data)
    if data is UNPROTECTED:
        return {}
    protection = _object(data)
    url = urlsplit(_text(protection.get("url")))
    repository = target["repository"].removeprefix("github.com/")
    expected = f"/repos/{repository}/branches/"
    prefix, separator, suffix = unquote(url.path).partition("/branches/")
    recognized = protection.keys() & {
        "required_status_checks", "required_pull_request_reviews", "required_signatures", "enforce_admins",
        "restrictions", "required_linear_history", "allow_force_pushes", "allow_deletions",
        "required_conversation_resolution", "lock_branch", "block_creations", "allow_fork_syncing",
    }
    if (url.scheme != "https" or url.netloc != "api.github.com" or not separator
            or prefix.casefold() + separator != expected.casefold()
            or suffix != f"{branch}/protection" or not recognized):
        raise Unavailable("Classic protection response lacks policy evidence")
    for name in recognized - {"required_status_checks", "required_pull_request_reviews", "restrictions"}:
        if type(_object(protection[name]).get("enabled")) is not bool:
            raise Unavailable("Classic protection flags are malformed")
    return protection


def _file_paths(data: list[Any]) -> set[str]:
    names = set()
    for value in data:
        file = _object(value)
        filename = _text(file.get("filename"))
        names.add(filename)
        if _text(file.get("status")) == "renamed":
            names.add(_text(file.get("previous_filename")))
    return names


def _files(target: Record, number: int, deadline: float) -> tuple[set[str], int]:
    data, more = _rest(target, f"pulls/{number}/files?per_page={PAGE}", deadline)
    if more:
        raise Unavailable("PR files are paginated")
    files = _list(data)
    return _file_paths(files), len(files)


def _compare_histories(target: Record, left: str, right: str, deadline: float
                       ) -> tuple[str, set[str]]:
    if left == right:
        return right, set()
    payload, more = _rest(target, f"compare/{left}...{right}?per_page={PAGE}", deadline)
    data = _object(payload)
    merge_base = _sha(_object(data.get("merge_base_commit")).get("sha"))
    commits = _list(data.get("commits"))
    files = _list(data.get("files"), COMPARE_FILE_LIMIT)
    if (more or _object(data.get("base_commit")).get("sha") != left
            or len(commits) != data.get("total_commits") or len(files) >= COMPARE_FILE_LIMIT):
        raise Unavailable("GitHub comparison is incomplete")
    if (commits and _object(commits[-1]).get("sha") != right) or (not commits and merge_base != right):
        raise Unavailable("GitHub comparison did not match the requested commits")
    return merge_base, _file_paths(files)


def _activity(nodes: list[Any], timestamp_field: str) -> dict[str, str]:
    result = {}
    for item in nodes:
        row = _object(item)
        event_id = _text(row.get("id"))
        timestamp = _text(row.get(timestamp_field))
        result[event_id] = _timestamp(timestamp).isoformat()
    if len(result) != len(nodes):
        raise Unavailable("Duplicate GitHub activity identities")
    return result


def _inline(target: Record, number: int, deadline: float) -> tuple[dict[str, str], bool]:
    data, more = _rest(target, f"pulls/{number}/comments?per_page={PAGE}&sort=created&direction=desc", deadline)
    comments = []
    for item in _list(data):
        row = _object(item)
        identity = row.get("node_id") or row.get("id")
        if type(identity) is int and identity > 0:
            identity = str(identity)
        comments.append(dict(row, id=identity))
    return _activity(comments, "created_at"), more


def _connection(node: Record, key: str, *, last: bool = False) -> tuple[list[Record], bool]:
    page = _object(node.get(key))
    more = _more(page) or last and _bool(_object(page.get("pageInfo")), "hasPreviousPage", True)
    return _nodes(page, PAGE), more


def _reviews(node: Record, head: str, logins: list[str], policy: Policy | None
             ) -> tuple[Record, Record, Record, list[str]]:
    decision = node["reviewDecision"]
    if decision not in (None, "APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED"):
        raise Unavailable("PR review decision is unavailable")
    reviews, more_reviews = _connection(node, "reviews", last=True)
    threads, more_threads = _connection(node, "reviewThreads")
    submitted = [review for review in reviews if review.get("state") != "PENDING"]
    review_activity = _activity(submitted, "submittedAt")
    thread_states = {_text(thread.get("id")): _bool(thread, "isResolved") if "isResolved" in thread else None
                     for thread in threads}
    if None in thread_states.values() or len(thread_states) != len(threads):
        raise Unavailable("PR review thread evidence is incomplete")
    unresolved = sum(state is False for state in thread_states.values())
    approvals = {}
    bots = set()
    for review in sorted(submitted, key=lambda row: review_activity[row["id"]]):
        state = review["state"]
        if state not in ("APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED"):
            raise Unavailable("GitHub review state is unavailable")
        author = review["author"]
        if author is None:
            continue
        actor = _object(author)
        login = _text(actor.get("login")).casefold()
        if state in ("APPROVED", "CHANGES_REQUESTED"):
            approvals[login] = state
        commit = review.get("commit")
        if (actor.get("__typename") == "Bot" and state != "DISMISSED" and commit is not None
                and _object(commit).get("oid") == head):
            name = login.removesuffix("[bot]")
            bots.update((name, f"{name}[bot]"))
    done = sorted(bots.intersection(logins))
    pending = [] if more_reviews else sorted(set(logins) - bots)
    satisfied = None
    if policy is not None and not policy.unsupported_reviews and not more_reviews and not more_threads:
        approvals_count = sum(state == "APPROVED" for state in approvals.values())
        satisfied = (not unresolved and decision not in ("CHANGES_REQUESTED", "REVIEW_REQUIRED")
                     and "CHANGES_REQUESTED" not in approvals.values() and approvals_count >= policy.review_count)
        if satisfied and policy.review_required:
            satisfied = True if decision == "APPROVED" else None
    warnings = []
    if more_reviews:
        warnings.append("Review history is incomplete")
    if more_threads:
        warnings.append("Review thread history is incomplete")
    if policy and policy.unsupported_reviews:
        warnings.append("GitHub reports a review requirement that cannot be verified")
    return (dict(decision=decision, required_count=policy.review_count if policy else None,
                 unresolved_threads=unresolved if unresolved or not more_threads else None, satisfied=satisfied),
            dict(required=logins, complete=done, pending=pending,
                 satisfied=False if pending else None if more_reviews and len(done) < len(logins) else True),
            dict(review=review_activity, thread_resolution=thread_states), warnings)


def registered_tip(repo: Record, entry: Record, deadline: float) -> str | None:
    if entry.get("retirement_state") == "retired":
        return entry.get("cleanup_sha")
    return _head(repo, entry, deadline)


def _predecessor_records(target: Record, branches: list[str], deadline: float) -> Record:
    owner, repo = target["repository"].removeprefix("github.com/").split("/")
    names = {f"branch{index}": branch for index, branch in enumerate(branches)}
    variables = ", ".join(f"${name}: String!" for name in names)
    fields = " ".join(
        f"{name}: pullRequests(headRefName: ${name}, first: 20, "
        f"orderBy: {{field: UPDATED_AT, direction: DESC}}) "
        f"{{ pageInfo {{ hasNextPage }} nodes {{ {IDENTITY} {HEAD_AND_BASE} mergeCommit {{ oid }} }} }}"
        for name in names
    )
    query = (f"query DiscoverStackPredecessors($owner: String!, $repo: String!, {variables}) "
             f"{{ repository(owner: $owner, name: $repo) {{ nameWithOwner {fields} }} }}")
    repository = _object(_graphql(target, query, deadline, owner=owner, repo=repo, **names).get("repository"))
    if not _matches_origin(repository, f"{owner}/{repo}"):
        raise Unavailable("GitHub predecessor repository did not match the registered origin")
    return {branch: _object(repository.get(name)) for name, branch in names.items()}


def registered_predecessors(repo: Record, branches: set[str], deadline: float) -> dict[str, tuple[str, ...]]:
    roots = {entry["branch"]: entry_stack_root(repo, entry) for entry in entries(repo) if entry["branch"] in branches}
    result = {branch: () for branch, root in roots.items() if root is None}
    if len(result) == len(branches):
        return result
    for record, _, view in registered_stacks(repo, read=lambda path: read_stack_catalog(path, deadline)):
        earlier = []
        for member in _object(view)["branches"]:
            branch = member["branch"]
            if branch in branches and roots.get(branch) == record["root"]:
                result[branch] = tuple(earlier)
            earlier.append(branch)
    if len(result) != len(branches):
        raise Unavailable("Registered predecessor order is unavailable")
    return result


def _predecessors(target: Record, pull: Pull, base_sha: str | None, deadline: float) -> list[Record]:
    repo = target["manifest"]
    members = {entry["branch"]: entry for entry in entries(repo, include_retired=True)}
    branch = target["branch"]
    earlier = registered_predecessors(repo, {branch}, deadline)[branch]
    if not earlier:
        return []
    if len(earlier) > PAGE:
        raise Unavailable("Too many registered predecessor layers to verify")
    connections = _predecessor_records(target, list(earlier), deadline)
    bases = _base_status(repo, deadline, check_ancestry=False)
    results = []
    for prior_branch, connection in connections.items():
        prior = members[prior_branch]
        retired = prior.get("retirement_state") == "retired"
        tip = registered_tip(repo, prior, deadline)
        metadata = bases.get(prior_branch, {})
        base = metadata.get("pr_base")
        warnings: list[str] = []
        candidates, open_pulls, complete, nodes = _pull_candidates(connection, prior_branch, warnings)
        choice = Tracker()._select(candidates, open_pulls, complete, dict(
            target, branch=prior_branch, tip=tip,
            base=base or repo["base_ref"].removeprefix("refs/remotes/origin/")), warnings, allow_wrong_base=True)
        if (not complete or len(open_pulls) > 1 or not tip or choice is None
                or (retired and (choice.head != tip or choice.state != "MERGED"))):
            raise Unavailable("Registered predecessor PR identity is unavailable")
        node = next(item for item in nodes if item.get("id") == choice.id)
        merge_commit = _sha(_object(node.get("mergeCommit")).get("oid")) if choice.state == "MERGED" else None
        results.append(dict(branch=prior_branch, member=member_name(prior), id=choice.id,
                            state=choice.state, head=choice.head, number=choice.number, base=choice.base,
                            base_sha=_base_oid(node) if choice.state == "OPEN" else None, local_tip=tip,
                            merge_commit=merge_commit, expected_base=base, repository=target["repository"],
                            url=f"https://{target['repository']}/pull/{choice.number}"))

    checkout = Path(members[branch]["path"])
    downstream = dict(head=pull.head, base=pull.base, base_sha=base_sha)
    for dependency in reversed(results):
        dependency["stale"] = _dependency_stale(dependency, downstream, checkout, deadline)
        if dependency["state"] == "OPEN":
            downstream = dependency
    return results


def _dependency_stale(dependency: Record, downstream: Record, checkout: Path, deadline: float) -> bool | None:
    opened = dependency["state"] == "OPEN"
    branch, tip = dependency["branch"], dependency["head"]
    if (tip != dependency["local_tip"] or dependency["state"] == "CLOSED"
            or opened and (dependency["expected_base"] != dependency["base"] or downstream["base"] != branch
                           or downstream["base_sha"] != tip)
            or not opened and downstream["base"] == branch):
        return True
    base = downstream["base_sha"]
    if base is None:
        return None
    merge = dependency["merge_commit"]
    required = merge or base
    args = ("--no-replace-objects", "merge-base", "--is-ancestor")
    contained = local_git(checkout, deadline, *args, required, downstream["head"])[0]
    integrated = local_git(checkout, deadline, *args, merge, base)[0] if merge is not None else 0
    if 1 in (contained, integrated):
        return True
    return False if contained == integrated == 0 else None


def recheck_dependencies(target: Record, predecessors: list[Record], deadline: float) -> set[str]:
    """Return identities with a fresh GitHub result matching the sampled predecessor."""
    ids = list(dict.fromkeys(item["id"] for item in predecessors))
    if not ids:
        return set()
    if len(ids) > PAGE:
        raise Unavailable("Too many predecessor PR identities to recheck")
    response = _graphql(dict(target, output_limit=REST_LIMIT), RECHECK_DEPENDENCIES.replace("nodes(ids: IDS)",
                        f"nodes(ids: {json.dumps(ids)})"), deadline)
    nodes = _list(response.get("nodes"))
    if len(nodes) != len(ids):
        raise Unavailable("GitHub predecessor evidence is incomplete")
    verified = {}
    for raw in nodes:
        if raw is None:
            continue
        node = _object(raw)
        repo = _text(_object(node.get("repository")).get("nameWithOwner")).casefold()
        merge = node.get("mergeCommit")
        merged_sha = _sha(_object(merge).get("oid")) if merge is not None else None
        pull = _pull(node, _text(node.get("headRefName")))
        base = _base_oid(node) if pull is not None and pull.state == "OPEN" else None
        verified[_text(node.get("id"))] = (repo, pull, merged_sha, base)
    matches = set()
    for item in predecessors:
        repo, pull, merged_sha, base = verified.get(item["id"], (None, None, None, None))
        expected = Pull(item["id"], item["number"], item["state"], item["head"], item["base"])
        if (repo == item["repository"].removeprefix("github.com/").casefold()
                and pull == expected and merged_sha == item["merge_commit"] and base == item["base_sha"]):
            matches.add(fingerprint(item))
    return matches


def _overlap(paths: tuple[set[str], int], changed_files: int, current: tuple[str, set[str]], base: str,
             previous: str | None, outstanding: str | None, follow_up: tuple[str, set[str]] | None,
             history_uncertain: bool = False
             ) -> tuple[Record, str | None]:
    if paths[1] != changed_files:
        raise Unavailable("PR file count does not match the verified PR")
    merge_base, changes = current
    touched = paths[0] & changes
    uncertain = history_uncertain or previous is None
    if merge_base == base:
        return dict(state="clear", paths=[], history_uncertain=False, base_in_head=True), None
    if previous is not None and previous != base:
        if follow_up is None or follow_up[0] != previous:
            return dict(state="overlap" if outstanding or touched else "unknown", paths=sorted(touched),
                        history_uncertain=True, base_in_head=False), outstanding or (base if touched else None)
        touched.update(paths[0] & follow_up[1])
    state = "overlap" if outstanding or touched else "unknown" if uncertain else "clear"
    return dict(state=state, paths=sorted(touched),
                history_uncertain=uncertain, base_in_head=False), outstanding or (base if touched else None)


def empty_evidence() -> Record:
    return dict(number=None, url=None, state=None, head=None, base=None, base_sha=None, draft=None, conflicts=None,
                checks=dict(state="unknown", required=[], optional_failures=[], stable=False, revision=None),
                reviews=dict(decision=None, required_count=None, unresolved_threads=None, satisfied=None),
                bot=dict(required=[], complete=[], pending=[], satisfied=None),
                overlap=dict(state="unknown", paths=[], history_uncertain=True), dependencies=[])


class DetailedTracker(Tracker):
    """Keep overlap history with the verified PR while the command owns scheduling and cursors."""

    def __init__(self, history: Record, bots: list[str], advisory_checks: frozenset[str] = frozenset()) -> None:
        super().__init__()
        # A resume hint can keep a known blocker. Only a live sample supplies a comparison base.
        self.history = {key: history[key] for key in ("identity", "overlap_base") if key in history}
        self.bots = bots
        self.advisory_checks = advisory_checks
        self.comparison: tuple[tuple[str, str, str], int, Record, bool] | None = None

    def _sample(self, target: Record, deadline: float, warnings: list[str]
                ) -> tuple[dict[str, list[Any]], str | None, Record]:
        target = dict(target, output_limit=REST_LIMIT)
        repository, pulls, open_pulls, complete, nodes = self._discover(target, deadline, warnings, DETAILED_DISCOVERY)
        branch = target["branch"]
        chosen = self._select(pulls, open_pulls, complete, target, warnings, allow_wrong_base=True)
        evidence = empty_evidence()
        if chosen is None:
            evidence.update(expected_base=target["base"], local_tip=target["tip"], blockers=["missing_pr"])
            self._fields = dict(evidence, activity={}, sample_time=time.monotonic(),
                                identity=fingerprint([repository, None]), overlap_base=None)
            self.history = {}
            return {}, None, self._fields

        identity = fingerprint([repository.casefold(), chosen.id])
        prior = self.history if self.history.get("identity") == identity else {}
        previous_base = prior.get("overlap_observed_base")
        outstanding = prior.get("overlap_base")
        discovery = next(node for node in nodes if node["id"] == chosen.id)
        base_sha = None
        if chosen.state == "OPEN":
            try:
                base_sha = _base_oid(discovery)
            except Unavailable as error:
                warnings.append(str(error))

        evidence.update(number=chosen.number, url=f"https://github.com/{repository}/pull/{chosen.number}",
                        state=chosen.state, head=chosen.head, base=chosen.base, expected_base=target["base"], local_tip=target["tip"])
        activity = {}
        policy = None
        read = {}
        comparison_key = (chosen.id, chosen.head, base_sha) if base_sha is not None else None
        cached = self.comparison if self.comparison and self.comparison[0] == comparison_key else None
        if chosen.state == "OPEN" and base_sha:
            with ThreadPoolExecutor(max_workers=7) as pool:
                futures = dict(
                    classic=pool.submit(_policy_page, target, chosen.base, deadline, True),
                    rules=pool.submit(_policy_page, target, chosen.base, deadline, False),
                    inline=pool.submit(_inline, target, chosen.number, deadline),
                    predecessor=pool.submit(_predecessors, target, chosen, base_sha, deadline),
                )
                if not cached:
                    # Leave time for the head and base recheck even when the files request is slow.
                    files_until = deadline - min(prs.CALL_TIMEOUT, max(0.0, deadline - time.monotonic()) / 2)
                    files = pool.submit(_files, target, chosen.number, files_until)
                    futures["current"] = pool.submit(_compare_histories, target, chosen.head, base_sha, deadline)
                    if previous_base and previous_base != base_sha:
                        futures["follow_up"] = pool.submit(_compare_histories, target, previous_base, base_sha, deadline)
                    # The files endpoint cannot pin a head; bracket its request with verified identities.
                    read["files"] = self._result(files, warnings, "PR files")
                    if read["files"] is FAILED:
                        read["files"] = None
                error = None
                try:
                    node = _object(_graphql(target, DETAILED_QUERY, deadline, id=chosen.id).get("node"))
                except Unavailable as caught:
                    error = caught
                for name, future in futures.items():
                    read[name] = self._result(future, warnings, name)
                    if read[name] is FAILED:
                        read[name] = None
                        read[name + "_error"] = True
                if error is not None:
                    raise error
        else:
            with ThreadPoolExecutor(max_workers=1) as pool:
                inline = pool.submit(_inline, target, chosen.number, deadline)
                node = _object(_graphql(target, DETAILED_QUERY, deadline, id=chosen.id).get("node"))
                value = self._result(inline, warnings, "inline")
                if value is not FAILED:
                    read["inline"] = value
        sample_time = time.monotonic()
        if not _matches_origin(node.get("repository"), repository) or _pull(node, branch) != chosen:
            raise Unavailable("PR changed during lookup")
        if base_sha is not None and _base_oid(node) != base_sha:
            raise Unavailable("PR base changed during lookup")

        if chosen.state != "OPEN" and SHA.fullmatch(str(node.get("baseRefOid", ""))):
            base_sha = node["baseRefOid"]
        evidence["base_sha"] = base_sha
        draft = _bool(node, "isDraft", True)
        evidence["draft"] = draft
        mergeable = node.get("mergeable")
        if mergeable in ("MERGEABLE", "CONFLICTING"):
            evidence["conflicts"] = mergeable == "CONFLICTING"
        elif chosen.state == "OPEN":
            warnings.append("PR mergeability is unavailable")
        blockers = self._identity_blockers(target, chosen, draft, evidence["conflicts"], complete, open_pulls)

        overlap_observed_base = previous_base
        overlap_history_uncertain = prior.get("overlap_history_uncertain", False)
        if chosen.state == "OPEN":
            if read.get("classic") is not None and read.get("rules") is not None:
                try:
                    policy = effective_policy(read["classic"], read["rules"])
                except Unavailable as error:
                    warnings.append(str(error))
            try:
                checks, checks_complete = check_results(node, chosen.head, base_sha, policy, self.advisory_checks)
                evidence["checks"] = checks
                if not checks_complete:
                    warnings.append("GitHub check results are incomplete or ambiguous")
            except (KeyError, Unavailable) as error:
                warnings.append(str(error) if isinstance(error, Unavailable) else "GitHub checks are unavailable")
            if evidence["checks"]["state"] not in ("passed", "not_required"):
                blockers.append("checks_" + evidence["checks"]["state"])
            touches_base = None
            if cached:
                if node.get("changedFiles") == cached[1]:
                    evidence["overlap"], touches_base = cached[2:]
                else:
                    self.comparison = None
            elif read.get("files") is not None and read.get("current") is not None and comparison_key is not None:
                try:
                    count = node.get("changedFiles")
                    if type(count) is not int or count < 0:
                        raise Unavailable("PR file count is unavailable")
                    overlap, outstanding = _overlap(read["files"], count, read["current"], base_sha,
                                                    previous_base, outstanding, read.get("follow_up"),
                                                    overlap_history_uncertain)
                    touches_base = overlap.pop("base_in_head")
                    evidence["overlap"] = overlap
                    delayed_base = (previous_base is not None and previous_base != base_sha
                                    and (read.get("follow_up") is None or read["follow_up"][0] != previous_base))
                    if touches_base or not delayed_base:
                        overlap_observed_base = base_sha
                        overlap_history_uncertain = overlap["history_uncertain"]
                        self.comparison = (comparison_key, count, overlap, touches_base)
                except Unavailable as error:
                    warnings.append(str(error))
            if evidence["overlap"]["history_uncertain"]:
                warnings.append("Earlier base overlap history could not be verified")
            if policy and policy.up_to_date and touches_base is False:
                blockers.append("base_update_required")
            overlap_state = evidence["overlap"]["state"]
            if overlap_state != "clear":
                blockers.append("overlap" if overlap_state == "overlap" else "overlap_unknown")
            if read.get("predecessor"):
                evidence["dependencies"] = read["predecessor"]
                stale = {dependency["stale"] for dependency in read["predecessor"]}
                if True in stale:
                    blockers.append("dependency_stale")
                elif None in stale:
                    blockers.append("dependency_unknown")
            elif read.get("predecessor_error"):
                blockers.append("dependency_unknown")
            elif any(entry_stack_root(target["manifest"], e) for e in entries(target["manifest"])
                     if e["branch"] == branch) and not base_sha:
                blockers.append("dependency_unknown")
        try:
            reviews, bot, activity, review_warnings = _reviews(node, chosen.head, self.bots, policy)
            evidence["reviews"], evidence["bot"] = reviews, bot
            warnings.extend(review_warnings)
        except (KeyError, Unavailable) as error:
            warnings.append(str(error) if isinstance(error, Unavailable) else "GitHub reviews are unavailable")
            evidence["bot"]["required"] = self.bots
        if chosen.state == "OPEN":
            if not evidence["reviews"]["satisfied"]:
                blockers.append("reviews_pending" if evidence["reviews"]["satisfied"] is False else "reviews_unknown")
            if not evidence["bot"]["satisfied"]:
                blockers.append("bot_pending" if evidence["bot"]["satisfied"] is False else "bot_unknown")
        self._comments(node, read, activity, warnings)

        evidence["blockers"] = blockers
        self._pull = chosen
        self._previous_ids = {p.id for p in pulls} if complete else None
        self.history = dict(identity=identity, overlap_observed_base=overlap_observed_base,
                            overlap_base=outstanding, overlap_history_uncertain=overlap_history_uncertain)
        self._fields = dict(evidence, **self.history, activity=activity, sample_time=sample_time,
                            identity_verified=complete
                            and len(open_pulls) <= 1)
        return {}, None, self._fields

    @staticmethod
    def _result(future: Future, warnings: list[str], name: str) -> Any:
        try:
            return future.result()
        except Unavailable as error:
            if error.rate_limited:
                raise
            warnings.append(f"{name}: {error}")
        except (OSError, ProjectError, KeyError, StopIteration, TypeError, ValueError, RecursionError):
            warnings.append(f"{name}: evidence unavailable")
        return FAILED

    @staticmethod
    def _identity_blockers(target: Record, chosen: Pull, draft: bool, conflict: bool | None,
                           complete: bool, open_pulls: list[Pull]) -> list[str]:
        blockers = []
        if chosen.state != "OPEN":
            blockers.append(chosen.state.lower())
        if draft:
            blockers.append("draft")
        if target["base"] != chosen.base:
            blockers.append("unexpected_base")
        if target["tip"] != chosen.head:
            blockers.append("local_head_mismatch")
        if conflict is not False:
            blockers.append("conflict" if conflict else "mergeability_unknown")
        if not complete or len(open_pulls) > 1:
            blockers.append("pr_identity_unknown")
        return blockers

    @staticmethod
    def _comments(node: Record, read: Record, activity: Record, warnings: list[str]) -> None:
        try:
            comments, more = _connection(node, "comments", last=True)
            activity["issue_comment"] = _activity(comments, "createdAt")
            if more:
                warnings.append("Issue-comment history is incomplete")
        except Unavailable as error:
            warnings.append(str(error))
        if read.get("inline") is not None:
            activity["inline_comment"], more = read["inline"]
            if more:
                warnings.append("Inline-comment history is incomplete")
