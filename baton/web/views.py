"""Server-rendered pages of the read-only web UI.

Every page escapes the values it shows with html.escape. Markdown travels escaped inside
<pre data-markdown> and is rendered in the browser with raw HTML disabled.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
import html
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
from time import monotonic
from typing import Any, Iterable
from urllib.parse import quote

from blackboard import BlackboardError
from ..artifacts import open_artifact, read_artifact, unsafe_artifact_path
from ..blackboard_sqlite import entry_text
from ..errors import ProjectError
from ..gitutil import git
from ..manifest import (artifacts_branch_name, artifacts_final_path, entries, entry_stack_root,
                        member_name, subplan_directory)
from ..native import github_repository
from ..review_delta import display_text
from ..review_records import RECORD, run_rows, saved_runs_safely, unsaved_runs
from ..search import SEARCH_STATES
from ..slots import SLOT_NAMES
from . import attention, prs

UUID = re.compile(r"[0-9a-f]{32}")
TEXT_LIMIT = 2 * 1024 * 1024
BOARD_TAIL = 50
SEARCH_LIMIT = 50
ARCHIVE_PAGE_SIZE = 10
# Broader than markdown-it on purpose (any indentation, list markers, blockquotes, CRLF): over-matching only
# relaxes style-src on that page, while missing a fence would leave its diagram as code.
MERMAID_FENCE = re.compile(r"^(?:[ \t>]|[-*+][ \t]|\d+[.)][ \t])*(?:`{3,}|~{3,})[ \t]*mermaid(?:[ \t\r]|$)", re.MULTILINE)
SQLITE_MAGIC = b"SQLite format 3\x00"
# Hidden entries, live board files and SQLite databases with their sidecars are never listed or served.
HIDDEN_NAMES = re.compile(r"^(?:\..*|blackboard-lock\.md|blackboard\.sqlite.*|.+\.(?:sqlite3?|db)(?:-(?:wal|shm|journal))?)$",
                          re.IGNORECASE)
PULL_URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*")
ATTENTION_GROUPS = {
    "attention": "Needs attention",
    "follow_up": "Ready for follow-up",
    "working": "Working",
    "idle": "Idle",
}


@dataclass
class Page:
    title: str
    body: str
    status: int = 200
    mermaid: bool = False
    fragment: bool = False
    location: str | None = None


def e(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def link(href: str, text: Any) -> str:
    return f'<a href="{e(href)}">{e(text)}</a>'


def project_url(uuid: str, suffix: str = "") -> str:
    return f"/project/{uuid}{suffix}"


def file_url(uuid: str, relative: PurePosixPath | str) -> str:
    return project_url(uuid, "/files/" + quote(str(relative)))


def table(headers: Iterable[str], rows: Iterable[Iterable[str]], empty: str = "None.") -> str:
    """A table of already escaped cells."""
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    if not body:
        return f'<p class="muted">{e(empty)}</p>'
    return ("<table><thead><tr>" + "".join(f"<th>{e(header)}</th>" for header in headers)
            + f"</tr></thead><tbody>{body}</tbody></table>")


def markdown(text: str) -> str:
    return f'<pre class="markdown-source" data-markdown>{e(text)}</pre>'


def has_mermaid(text: str) -> bool:
    return bool(MERMAID_FENCE.search(text))


def error_page(status: int, title: str, message: str) -> Page:
    return Page(title, f"<h1>{e(title)}</h1><p class=\"error\">{e(message)}</p>", status=status)


def not_found(message: str = "Nothing is available at this address.") -> Page:
    return error_page(404, "Not found", message)


def not_initialized() -> Page:
    return error_page(503, "Baton is not initialized",
                      "No project registry is available. Run baton init with a trusted installation; "
                      "the web UI never creates or repairs the registry.")


def registry_ready(manager: Any) -> bool:
    """Whether the registry layout exists, checked before any call that could repair it."""
    try:
        return bool(manager.layout.is_dir())
    except (ProjectError, OSError):
        return False


def owner_label(project: dict[str, Any]) -> str:
    owner = project.get("owner")
    return str(owner.get("provider")) if isinstance(owner, dict) and owner.get("provider") else "unclaimed"


def repositories(project: dict[str, Any]) -> str:
    repos = project.get("repos")
    return ", ".join(str(repo.get("id")) for repo in repos if isinstance(repo, dict)) if isinstance(repos, list) else ""


def pending_command(manager: Any, project: dict[str, Any]) -> str | None:
    try:
        return manager.resume_command(project)
    except (KeyError, TypeError, AttributeError):
        return None


def archived_records(manager: Any) -> list[dict[str, Any]]:
    """Archived projects, newest first."""
    return list(reversed(list(manager.archived_projects())))


def overview(manager: Any, warnings: list[str], archive_page: int) -> Page:
    rows = []
    for slot in SLOT_NAMES:
        project = manager.state["projects"].get(slot)
        if project is None:
            label = "Unknown" if warnings else "Free slot"
            rows.append([e(slot), f'<span class="muted">{label}</span>', "", "", "", ""])
            continue
        command = pending_command(manager, project)
        rows.append([e(slot), link(project_url(project["uuid"]), project["name"]), e(project.get("state")),
                     e(repositories(project)), e(owner_label(project)),
                     f"<code>{e(command)}</code>" if command else ""])
    paused = sorted((project for project in manager.state["projects"].values()
                     if project.get("stable_coordinator") and project.get("slot") is None),
                    key=lambda project: (project["name"], project["uuid"]))
    paused_rows = []
    for project in paused:
        command = pending_command(manager, project)
        paused_rows.append([link(project_url(project["uuid"]), project["name"]), e(project["state"]),
                            e(project.get("last_slot")), e(str(project.get("paused_at") or "")[:10]),
                            f"<code>{e(command)}</code>" if command else ""])
    paused_section = (f"<h2>Paused projects ({len(paused)})</h2>"
                      + table(("Project", "State", "Previous slot", "Paused since", "Pending operation"),
                              paused_rows)) if paused_rows else ""
    archived = archived_records(manager)
    archive_pages = max(1, (len(archived) + ARCHIVE_PAGE_SIZE - 1) // ARCHIVE_PAGE_SIZE)
    archive_page = min(max(1, archive_page), archive_pages)
    start = (archive_page - 1) * ARCHIVE_PAGE_SIZE
    archived_rows = [[link(project_url(project["uuid"]), project["name"]), e(str(project.get("completed_at") or "")[:10]),
                      e(repositories(project))] for project in archived[start:start + ARCHIVE_PAGE_SIZE]]
    archive_navigation = ""
    if archive_pages > 1:
        previous_page = link(f"/?archive_page={archive_page - 1}#archived-projects", "Previous") if archive_page > 1 else ""
        next_page = link(f"/?archive_page={archive_page + 1}#archived-projects", "Next") if archive_page < archive_pages else ""
        archive_navigation = ('<nav class="archive-pagination" aria-label="Archived projects pagination">'
                              f'{previous_page}<span class="muted">Page {archive_page} of {archive_pages}</span>'
                              f'{next_page}</nav>')
    warning_items = "".join(f"<li>{e(warning)}</li>" for warning in warnings)
    coverage = f'<ul class="notice dashboard-warnings">{warning_items}</ul>' if warnings else ""
    body = ("<h1>Projects</h1>" + search_form("", "all")
            + '<h2 id="dashboard-title" tabindex="-1">Coordinator slots</h2>'
            + '<p id="dashboard-status" role="status"></p><div data-attention="/attention">'
            + coverage + table(("Slot", "Project", "State", "Repositories", "Owner", "Pending operation"), rows) + "</div>"
            + paused_section
            + f'<h2 id="archived-projects">Archived projects ({len(archived)})</h2>'
            + table(("Project", "Completed", "Repositories"), archived_rows, "No archived projects.")
            + archive_navigation)
    return Page("Projects", body)


def observed_time(value: Any, *, age: bool = False) -> str:
    if not value:
        return ""
    try:
        instant = datetime.fromisoformat(str(value)).astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return e(value)
    absolute = f'{instant:%Y-%m-%d %H:%M:%S} UTC'
    label = absolute
    if age:
        seconds = max(0, int((datetime.now(UTC) - instant).total_seconds()))
        for interval, unit in ((86400, "d"), (3600, "h"), (60, "m"), (1, "s")):
            if seconds >= interval or interval == 1:
                label = f"{seconds // interval}{unit} ago"
                break
    return f'<time datetime="{e(instant.isoformat())}" title="{absolute}">{label}</time>'


def review_delta_link(uuid: str, run_id: str) -> str:
    return link(project_url(uuid, "/reviews/delta/" + quote(run_id, safe="")), "Changes since review")


def review_snapshot(uuid: str, review: dict[str, Any]) -> str:
    target = " / ".join(str(review[key]) for key in ("repo", "branch") if review.get(key))
    status = review.get("status") or "unknown"
    bits = [e(status)]
    if review.get("legacy_objects"):
        bits.append("Recorded IDs only")
    if review.get("run_id"):
        run_id = str(review["run_id"])
        bits.append(link(project_url(uuid, "/reviews#review-" + quote(run_id, safe="")), run_id))
        if review.get("delta_available"):
            bits.append(review_delta_link(uuid, run_id))
    for label, key in (("Reviewed", "reviewed"), ("Current", "head")):
        if review.get(key):
            bits.append(f'{label} <code>{e(str(review[key])[:12])}</code>')
    if review.get("coverage"):
        bits.append(e(review["coverage"]))
    if review.get("time"):
        bits.append(observed_time(review["time"]))
    return f'<strong>{e(target or "Review")}</strong> · ' + " · ".join(bits)


def pr_signals(record: dict[str, Any]) -> list[tuple[str, str]]:
    if record.get("deferred") and not record.get("observed_at"):
        return [("working", "Scheduled for a later round")]
    if record.get("checking"):
        return [("working", "Checking pull requests…")]
    state, checks = record.get("state"), record.get("checks")
    latest = record.get("latest") or {}
    signals = []
    if state == "OPEN":
        if record.get("check_failure") or checks == "failed":
            signals.append(("attention", "CI failed"))
        if record.get("conflict"):
            signals.append(("attention", "Merge conflict"))
        if record.get("review_decision") == "CHANGES_REQUESTED":
            signals.append(("attention", "Changes requested"))
        if checks == "pending":
            signals.append(("working", "Required checks pending"))
    if state == "MERGED" and record.get("member"):
        signals.append(("follow_up", "Live member merged" if record.get("suggestion") else "Pull request merged"))
    if state == "CLOSED" and "state" in latest:
        signals.append(("follow_up", "Pull request closed"))
    if state == "MERGED" and "state" in latest and not record.get("member"):
        signals.append(("follow_up", "Pull request merged"))
    if checks == "passed" and not record.get("warning") and "checks" in latest:
        signals.append(("follow_up", "Reported required checks passed"))
    if "review" in latest:
        signals.append(("follow_up", "New review"))
    if "comment" in latest:
        signals.append(("follow_up", "New comment"))
    return signals


def event_value(value: Any) -> str:
    if isinstance(value, dict):
        return e(value.get("timestamp") or value.get("id") or "observed")
    if isinstance(value, bool):
        return "yes" if value else "no"
    return e(value if value is not None else "unavailable")


def pr_evidence(record: dict[str, Any], signals: list[tuple[str, str]]) -> str:
    target = " / ".join(str(record[key]) for key in ("repo", "branch") if record.get(key))
    number = f'#{record["number"]}' if record.get("number") else ""
    label = " ".join(part for part in (target, number) if part) or "Pull request"
    url = record.get("url")
    heading = link(url, label) if isinstance(url, str) and PULL_URL.fullmatch(url) else e(label)
    details = [e(text) for _, text in signals]
    if record.get("deferred") and record.get("observed_at"):
        details.append("Scheduled for a later round")
    if record.get("state"):
        details.insert(0, e(str(record["state"]).capitalize()))
    if record.get("checks") == "passed" and not record.get("warning") and "checks" not in (record.get("latest") or {}):
        details.append("Reported required checks passed")
    if record.get("warning"):
        details.append("<strong>Unknown</strong> · " + e(record["warning"]))
    if record.get("observed_at"):
        stale = "Last verified " if record.get("warning") else "Observed "
        details.append(stale + observed_time(record["observed_at"], age=True))
    changes = []
    for key, change in (record.get("latest") or {}).items():
        if isinstance(change, (list, tuple)) and len(change) == 2:
            name = e(key.replace("_", " ").capitalize())
            changes.append(f"{name} {event_value(change[0])} → {event_value(change[1])}")
    if changes:
        changed = "Latest change"
        if record.get("changed_at"):
            changed += " " + observed_time(record["changed_at"])
        details.append(changed + " · " + ", ".join(changes))
    if record.get("suggestion"):
        details.append(e(record["suggestion"]))
    return f"<li><strong>{heading}</strong>" + (" · " + " · ".join(details) if details else "") + "</li>"


def slot_summary(levels: dict[str, list[str]], group: str) -> str:
    signals = levels.get(group) or levels["unknown"]
    if not signals:
        return "No current signal"
    labels = Counter()
    for signal in signals:
        label, _, detail = signal.partition(" · ")
        if label.startswith("Unanswered question from "):
            label = "Unanswered question"
        elif label == "Review snapshot" and detail:
            label = detail.partition(" · ")[0].capitalize()
        labels[label] += 1
    items = [label if count == 1 else f"{label} ×{count}" for label, count in labels.items()]
    return " · ".join(items[:2]) + (f" +{len(items) - 2} more" if len(items) > 2 else "")


def attention_page(manager: Any, projects: list[dict[str, Any]], evidence: dict[str, dict[str, Any]],
                   observations: list[dict[str, Any]], registry_warnings: list[str],
                   monitor_warnings: list[str], observed_at: str) -> Page:
    slots = {project["slot"]: project for project in projects}
    by_project: dict[str, list[dict[str, Any]]] = {}
    for record in observations:
        by_project.setdefault(record.get("project", ""), []).append(record)
    totals = Counter()
    rows = []
    for slot in SLOT_NAMES:
        project = slots.get(slot)
        if project is None:
            empty = "Unknown · Slot assignment could not be verified" if registry_warnings else "Free slot"
            group = "attention" if registry_warnings else "idle"
            totals[group] += 1
            rows.append(f'<tbody data-slot="{slot}" class="dashboard-{group}"><tr>'
                        f'<th scope="row" title="{ATTENTION_GROUPS[group]}">{slot}</th>'
                        f'<td colspan="5" class="muted">{empty}</td></tr></tbody>')
            continue
        uuid = project["uuid"]
        local = evidence.get(uuid, {"unknown": ["Local scan deferred."]})
        if monitor_warnings and project.get("state") == "active" and project.get("repos") and uuid not in by_project:
            local = {**local, "unknown": [*local.get("unknown", []), "PR observations unavailable."]}
        levels = {key: list(local.get(key, [])) for key in ("attention", "follow_up", "working", "unknown", "info")}
        command = pending_command(manager, project)
        if command and "Pending operation" not in levels["attention"]:
            levels["attention"].append("Pending operation")
        pulls = []
        for record in by_project.get(uuid, []):
            signals = pr_signals(record)
            if signals or any(record.get(key) for key in ("warning", "state", "latest", "suggestion")):
                pulls.append(pr_evidence(record, signals))
            for key, text in signals:
                levels.setdefault(key, []).append(text)
            if record.get("warning"):
                levels["unknown"].append("PR status unavailable")
        group = next((key for key in ("attention", "follow_up", "working") if levels[key]),
                     "attention" if levels["unknown"] else "idle")
        totals[group] += 1
        action = ("Human" if local.get("human") else "Owner") if group in ("attention", "follow_up") else ""
        reasons = [(key, text) for key in ("attention", "follow_up", "working", "unknown", "info")
                   for text in dict.fromkeys(local.get(key, []))]
        reason_items = "".join(
            f'<li class="dashboard-reason-{key}">'
            + ("<strong>Unknown</strong> · " if key == "unknown" else "") + f"{e(text)}</li>"
            for key, text in reasons)
        reasons_html = f'<ul class="dashboard-reasons">{reason_items}</ul>' if reason_items else ""
        if command:
            reasons_html += f'<p class="dashboard-command">Pending operation <code>{e(command)}</code></p>'
        reviews = "".join(f"<li>{review_snapshot(uuid, review)}</li>" for review in local.get("reviews", []))
        counts = local.get("task_counts") or {}
        counts_label = " · ".join(f"{count} {state.replace('_', ' ')}" for state, count in counts.items())
        board = link(project_url(uuid, "/board#unanswered"), "Board")
        review_link = link(project_url(uuid, "/reviews"), "Reviews")
        if not counts_label and local.get("board_observed_at") and local.get("task_counts") is not None:
            counts_label = "0 tasks"
        activity = observed_time(local.get("last_activity"), age=True) or "—"
        metadata = e(f"{owner_label(project)} · {project.get('state')} · {repositories(project)}")
        entries_html = (f'<ul class="dashboard-pulls">{"".join(pulls)}</ul>' if pulls else "")
        entries_html += f'<ul class="dashboard-reviews">{reviews}</ul>' if reviews else ""
        badge = f'<span class="badge">{action}</span>' if action else ""
        summary = slot_summary(levels, group)
        status = ATTENTION_GROUPS[group]
        rows.append(
            f'<tbody data-slot="{slot}" class="dashboard-{group}"><tr>'
            f'<th scope="row" title="{status}">{slot}</th>'
            f'<td class="dashboard-project">{link(project_url(uuid), project["name"])}</td>'
            f'<td class="dashboard-status"><button type="button" aria-expanded="false" '
            f'aria-controls="evidence-{uuid}" title="{status} · {e(summary)}">'
            f'<span class="dashboard-label">{status} · </span>{badge}<span class="dashboard-summary">{e(summary)}</span>'
            f'</button></td>'
            f'<td class="dashboard-tasks">{e(counts_label) or "—"}</td>'
            f'<td class="dashboard-activity">{activity}</td>'
            f'<td class="dashboard-links">{board} {review_link}</td></tr>'
            f'<tr id="evidence-{uuid}" hidden><td colspan="6" class="dashboard-details">'
            f'<p class="muted">{metadata} · {e(counts_label) or "Tasks unknown"} · Last board activity {activity} (advisory)</p>'
            f'{reasons_html}{entries_html}</td></tr></tbody>')
    legend = "".join(f'<span class="dashboard-{key}">{title} <b>{totals[key]}</b></span>'
                     for key, title in ATTENTION_GROUPS.items())
    warnings = "".join(f"<li><strong>Unknown</strong> · {e(warning)}</li>"
                       for warning in [*registry_warnings, *monitor_warnings])
    clock = observed_time(observed_at).replace("<time ", "<time data-observed ", 1)
    heading = (f'<div class="dashboard-legend">{legend}'
               f'<span class="dashboard-updated muted">Local scan {clock}</span></div>')
    heading += f'<ul class="notice dashboard-warnings">{warnings}</ul>' if warnings else ""
    grid = ('<table class="dashboard-table" aria-labelledby="dashboard-title"><thead><tr>'
            '<th>Slot</th><th>Project</th><th>Status</th><th class="dashboard-tasks">Tasks</th>'
            '<th class="dashboard-activity">Board activity</th><th>Links</th></tr></thead>'
            + "".join(rows) + "</table>")
    return Page("Coordinator slots", heading + grid, fragment=True)


def find_project(manager: Any, uuid: str) -> dict[str, Any] | None:
    if not UUID.fullmatch(uuid):
        return None
    try:
        project = manager.artifact_project(uuid)
    except ProjectError:
        return None
    return project if project.get("uuid") == uuid else None


def project_nav(project: dict[str, Any], current: str) -> str:
    uuid = project["uuid"]
    items = [("Status", project_url(uuid)), ("Board", project_url(uuid, "/board")),
             ("Reviews", project_url(uuid, "/reviews")), ("Files", project_url(uuid, "/files/"))]
    links = [f'<span class="current">{e(label)}</span>' if label == current else link(href, label)
             for label, href in items]
    state = "archived" if project.get("_archived") else project.get("state")
    return (f'<p class="crumbs">{link("/", "Projects")} / {link(project_url(uuid), project["name"])} '
            f'<span class="badge">{e(state)}</span></p><nav class="tabs">{" ".join(links)}</nav>')


def artifact_root(manager: Any, project: dict[str, Any]) -> Path | None:
    try:
        directory = manager.artifact_directory(project)
    except (KeyError, TypeError):
        return None
    return None if unsafe_artifact_path(directory) or not directory.is_dir() else directory


def artifact_github_base(project: dict[str, Any], directory: Path | None) -> str | None:
    """Read local Git metadata once for all the artifact links for this project on the page."""
    if directory is None:
        return None
    try:
        branch = artifacts_branch_name(project, directory)
        record = project.get("artifacts_branch")
        if record and branch is None:
            checkout = Path(record["source"])
            directory = artifacts_final_path(project)
        else:
            checkout = directory
        toplevel = git(checkout, "rev-parse", "--show-toplevel", check=False)
        if not toplevel:
            return None
        root = Path(toplevel).resolve()
        relative = directory.resolve().relative_to(root)
        repository = github_repository(root)
        if repository is None:
            return None
        if branch is None:
            ref = git(root, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", check=False)
            branch = ref.removeprefix("refs/remotes/origin/") or "main"
        prefix = quote(relative.as_posix()) + "/" if relative.parts else ""
        return f"https://{repository}/blob/refs/heads/{quote(branch, safe='')}/{prefix}"
    except (KeyError, OSError, TypeError, ValueError):
        return None


def github_file_link(base: str | None, relative: PurePosixPath) -> str:
    return link(base + quote(relative.as_posix()), "GitHub") if base else ""


def artifact_link(href: str, label: Any, github_base: str | None, relative: PurePosixPath) -> str:
    github = github_file_link(github_base, relative)
    return link(href, label) + (f" · {github}" if github else "")


def artifact_links(project: dict[str, Any], directory: Path | None) -> str:
    if directory is None:
        return '<p class="muted">The artifact directory is unavailable.</p>'
    candidates = [("Architecture", PurePosixPath("architecture.md")), ("Plan", PurePosixPath("plan.md"))]
    for repo in project.get("repos", []):
        for entry in entries(repo, include_retired=True):
            if isinstance(entry.get("branch"), str):
                subplan = subplan_directory(directory, str(repo.get("id")), entry["branch"], project.get("branch_prefix")) / "plan.md"
                try:
                    candidates.append((f"Subplan {repo.get('id')} {entry['branch']}",
                                       PurePosixPath(subplan.relative_to(directory).as_posix())))
                except ValueError:
                    continue
    candidates += [("Retrospective", PurePosixPath("retro.md")), ("Follow-up context", PurePosixPath("follow-up.md"))]
    items = []
    seen = set()
    github_base = artifact_github_base(project, directory)
    for label, relative in candidates:
        path = directory / relative
        if relative not in seen and path.is_file() and not path.is_symlink():
            seen.add(relative)
            artifact = artifact_link(file_url(project["uuid"], relative), label, github_base, relative)
            items.append(f"<li>{artifact} <code>{e(relative)}</code></li>")
    items.append(f"<li>{link(project_url(project['uuid'], '/files/'), 'All artifacts')}</li>")
    return "<ul>" + "".join(items) + "</ul>"


def lineage(manager: Any, project: dict[str, Any]) -> list[tuple[str, str]]:
    rows = []
    known = {record.get("uuid"): record for record in [*manager.state["projects"].values(), *manager.archived_projects()]}
    predecessor = project.get("follow_up_from")
    if isinstance(predecessor, str):
        name = (known.get(predecessor) or {}).get("name", predecessor)
        rows.append(("Follow-up of", link(project_url(predecessor), name) if UUID.fullmatch(predecessor) else e(predecessor)))
    successors = [record for record in known.values() if record.get("follow_up_from") == project["uuid"]]
    if successors:
        rows.append(("Followed up by", ", ".join(link(project_url(record["uuid"]), record["name"]) for record in successors)))
    return rows


def recorded_entries(project: dict[str, Any]) -> tuple[list[list[str]], list[list[str]]]:
    current, retired = [], []
    for repo in project.get("repos", []):
        for entry in entries(repo, include_retired=True):
            member = member_name(entry) or "root"
            if entry.get("retirement_state") == "retired":
                retired.append([e(repo.get("id")), e(member), f"<code>{e(entry.get('branch'))}</code>",
                                e(entry.get("retirement_state")), f"<code>{e(entry.get('backup_ref') or '')}</code>"])
            else:
                current.append([e(repo.get("id")), e(member), f"<code>{e(entry.get('branch'))}</code>",
                                e("native stack" if entry_stack_root(repo, entry) else "independent"),
                                e(entry.get("step")), e(entry.get("retirement_state") or "")])
    return current, retired


def project_page(manager: Any, project: dict[str, Any]) -> Page:
    uuid = project["uuid"]
    archived = bool(project.get("_archived"))
    directory = artifact_root(manager, project)
    identity = [("Name", e(project["name"])), ("UUID", f"<code>{e(uuid)}</code>"),
                ("State", e("archived" if archived else project.get("state"))),
                ("Slot", e(project.get("slot") or "Unassigned")), ("Owner", e(owner_label(project)))]
    if not archived and project.get("stable_coordinator"):
        if project.get("last_slot"):
            identity.append(("Previous slot", e(project["last_slot"])))
        if project["state"] == "paused" and project.get("paused_at"):
            identity.append(("Paused since", e(project["paused_at"])))
    owner = project.get("owner")
    if isinstance(owner, dict) and owner.get("session_id"):
        identity.append(("Owner session", f"<code>{e(owner.get('session_id'))}</code>"))
    previous = project.get("previous_names")
    if isinstance(previous, list) and previous:
        identity.append(("Previous names", e(", ".join(map(str, previous)))))
    if archived and project.get("completed_at"):
        identity.append(("Completed", e(project["completed_at"])))
    identity += lineage(manager, project)
    sections = []
    data = error = None
    if not archived:
        try:
            data = manager.status_data(project)
        except (ProjectError, OSError, ValueError, KeyError, TypeError) as caught:
            error = str(caught)
    if data is not None:
        command_text = (data["pending_operation"] or {}).get("command")
    else:
        command_text = None if archived else pending_command(manager, project)
    if command_text:
        identity.append(("Pending operation", f"<code>{e(command_text)}</code>"))
    sections.append("<dl>" + "".join(f"<dt>{e(label)}</dt><dd>{value}</dd>" for label, value in identity) + "</dl>")
    if error is not None:
        sections.append(f'<p class="error">Status unavailable: {e(error)}. Showing the registry record.</p>')
    recorded, retired = recorded_entries(project)
    if data is not None:
        rows = [[e(entry["repo"]), e(entry["member"] or "root"), f"<code>{e(entry['branch'])}</code>",
                 e("native stack" if entry["workflow"] == "native_stack" else "independent"),
                 e(entry["pr_base"]) + ("" if entry["base_reliable"] else ' <span class="error">(unreliable)</span>'),
                 e(entry["step"]), e({True: "needs rebase", False: "", None: "unknown"}[entry["needs_rebase"]])]
                for entry in data["entries"]]
        sections.append("<h2>Branches</h2>" + table(("Repository", "Member", "Branch", "Workflow", "PR base", "Step", "Rebase"), rows))
        if data["errors"]:
            sections.append("<ul class=\"error\">" + "".join(f"<li>{e(item)}</li>" for item in data["errors"]) + "</ul>")
    else:
        sections.append("<h2>Branches</h2>" + table(("Repository", "Member", "Branch", "Workflow", "Step", "Retirement"), recorded))
    if retired:
        sections.append("<h2>Retired members</h2>" + table(("Repository", "Member", "Branch", "Retirement", "Archive ref"), retired))
    sections.append("<h2>Artifacts</h2>" + artifact_links(project, directory))
    prs_url = project_url(uuid, "/prs")
    sections.append(f'<h2>Pull requests</h2><div data-pull-requests="{e(prs_url)}?fragment=1">'
                    f'{link(prs_url, "Look up pull requests")}</div>')
    return Page(project["name"], project_nav(project, "Status") + "".join(sections))


def board_page(manager: Any, project: dict[str, Any]) -> Page:
    nav = project_nav(project, "Board")
    info = project.get("blackboard")
    if project.get("_archived") or not info:
        directory = artifact_root(manager, project)
        github_base = artifact_github_base(project, directory)
        items = []
        for name in ("overview.md", "history.md"):
            relative = PurePosixPath("coordination", name)
            if directory is not None and (directory / relative).is_file():
                label = "Coordination " + name.removesuffix(".md")
                artifact = artifact_link(file_url(project["uuid"], relative), label, github_base, relative)
                items.append(f"<li>{artifact}</li>")
        note = ("The live board was sealed when the project was cleaned up." if project.get("_archived")
                else "This project has no live board.")
        body = f"<p>{e(note)}</p>" + ("<ul>" + "".join(items) + "</ul>" if items else '<p class="muted">No saved coordination files.</p>')
        return Page(f"{project['name']} board", nav + body)
    from ..tasks import Tasks
    try:
        with attention.BOARD_LOCK:
            board = manager.board_for(project)
            snapshot = board.read(tail=BOARD_TAIL)
            tasks = Tasks(board, project).read()["tasks"]
            activity = board.agents(question_limit=200)
            agents = activity["agents"]
            unanswered = activity["questions"]
    except (BlackboardError, ProjectError, sqlite3.Error, OSError, ValueError) as error:
        return Page(f"{project['name']} board", nav + f'<p class="error">Board unavailable: {e(error)}</p>')
    titles = {task["id"]: task["title"] for task in tasks}
    task_rows = []
    for task in tasks:
        settlement = task.get("settlement") or {}
        blockers = ", ".join(f"{titles.get(blocker['id'], blocker['id'][:8])} ({blocker['state']})" for blocker in task["blockers"])
        task_rows.append([e(task["title"]), f"<code>{e(task['id'][:8])}</code>", e(task["state"]), e(task["assignee"] or ""),
                          e(task["priority"]), e(blockers), e("held" if task["held"] else ""),
                          e(f"{settlement.get('outcome')}: {settlement.get('summary')}" if settlement else "")])
    agent_rows = [[e(agent["agent"]), e(agent["verdict"]), e(f"{agent['idle_seconds']} s"), e(agent["last_write"]["time"]),
                   e(", ".join(task["title"] for task in agent["in_progress"])),
                   e(len(agent["unanswered_questions"]))] for agent in agents]
    questions = [[e(question["id"]), e(question["author"]), e(question["recipient"]),
                   observed_time(question["created_at"]), e(titles.get(question.get("task_id"), "")),
                   e(question.get("body"))] for question in unanswered]
    question_body = table(("ID", "From", "To", "Asked", "Task", "Question"), questions, "No unanswered questions.")
    if activity["more_questions"]:
        question_body += '<p class="notice">Showing up to 200 unanswered questions, with human questions first.</p>'
    posts = []
    texts = [snapshot["overview"]["body"]]
    for entry in reversed(snapshot["entries"]):
        text = entry_text(entry)
        texts.append(text)
        task = f" · task {titles.get(entry['task_id'], entry['task_id'])}" if entry["task_id"] else ""
        posts.append(f'<article class="post"><header>{e(entry["created_at"])} · <strong>{e(entry["author"])}</strong> → '
                     f'{e(entry["recipient"])} · {e(entry["kind"])}{e(task)} · <code>{e(entry["id"][:8])}</code></header>'
                     f"{markdown(text)}</article>")
    body = (nav + f'<p class="muted">Board sequence {e(snapshot["sequence"])}, status {e(snapshot["status"])}.</p>'
            + "<h2>Overview</h2>" + markdown(snapshot["overview"]["body"])
            + "<h2>Tasks</h2>" + table(("Task", "ID", "State", "Assignee", "Priority", "Blockers", "Held", "Settlement"), task_rows)
            + "<h2>Agents</h2>" + table(("Agent", "Verdict", "Idle", "Last write", "In progress", "Unanswered questions"), agent_rows)
            + '<h2 id="unanswered">Unanswered questions</h2>' + question_body
            + f"<h2>Recent posts (last {BOARD_TAIL}, newest first)</h2>" + ("".join(posts) or '<p class="muted">No posts.</p>'))
    return Page(f"{project['name']} board", body, mermaid=any(map(has_mermaid, texts)))


def reviewer_links(directory: Path, uuid: str, record: dict[str, Any], github_base: str | None) -> str:
    """Links to a saved run's record and each reviewer's saved output, by basename within the run's directory."""
    relative = PurePosixPath("reviews", record["id"])
    items = [artifact_link(file_url(uuid, relative / RECORD), "record", github_base, relative / RECORD)]
    for reviewer in record["reviewers"]:
        label = f"{reviewer.get('name', reviewer.get('provider'))}: {reviewer.get('status')}"
        outputs = []
        for key in ("review", "failed_output"):
            name = PurePosixPath(str(reviewer.get(key) or "")).name
            output = relative / name
            saved = directory / output
            if name and not name.startswith(".") and saved.is_file() and not saved.is_symlink():
                label_text = "review" if key == "review" else "failed output"
                outputs.append(artifact_link(file_url(uuid, output), label_text, github_base, output))
        items.append(e(label) + (" (" + ", ".join(outputs) + ")" if outputs else ""))
    return "<br>".join(items)


def reviews_page(manager: Any, project: dict[str, Any]) -> Page:
    directory = artifact_root(manager, project)
    errors: list[Path] = []
    saved = [] if directory is None else saved_runs_safely(directory, errors=errors)
    github_base = artifact_github_base(project, directory) if saved else None
    rows = []
    unsaved = unsaved_runs(project, errors=errors)
    records = {record["id"]: record for _, record in [*unsaved, *saved]}
    available = set()
    if records and not project.get("_archived") and project.get("state") in ("active", "paused"):
        deadline = monotonic() + 5
        for repo in project["repos"]:
            if attention.history_available(Path(repo["common_dir"]), deadline):
                available.update((entry["path"], entry["branch"]) for entry in entries(repo))
    for row in reversed(run_rows(saved, unsaved)):
        kind = str(row["kind"]) + (f"/{row['focus']}" if row["focus"] else "")
        is_saved = row["saved"]
        run = f'<code id="review-{e(row["id"])}">{e(row["id"])}</code>'
        record = records[row["id"]]
        if (row["kind"] == "implementation" and row["status"] == "completed"
                and record.get("base_sha") and record.get("finished") and attention.recorded_branch(record)
                and isinstance(record.get("repository"), str) and isinstance(record.get("branch"), str)
                and (record["repository"], record["branch"]) in available
                and record.get("diff_root", record.get("cwd")) == record["repository"]
                and any(r.get("status") == "succeeded" for r in record["reviewers"])):
            run += "<br>" + review_delta_link(project["uuid"], row["id"])
        rows.append([run, e(kind), e(row["started"]), e(row["coverage"]), e(row["status"]),
                     "saved" if is_saved else f'unsaved<br><code class="muted">{e(row["path"])}</code>',
                     reviewer_links(directory, project["uuid"], records[row["id"]], github_base)
                     if is_saved and directory else ""])
    summary = ""
    if not project.get("_archived") and project.get("state") == "active" and project.get("slot") in SLOT_NAMES:
        review_data = attention._empty_summary(datetime.now(UTC).isoformat())
        try:
            runs = [attention.review_metadata(record) for record in records.values()]
        except ValueError:
            runs = []
        matching = [r for r in runs if r["uuid"] in (None, project["uuid"])]
        partial = directory is None or bool(errors) or len(matching) != len(records)
        attention.add_reviews(project, review_data, matching, monotonic() + 5, partial)
        reviews = "".join(f"<li>{review_snapshot(project['uuid'], review)}</li>" for review in review_data.get("reviews", []))
        summary = ('<h2>Committed review snapshots</h2>' + (f"<ul>{reviews}</ul>" if reviews else
                   '<p class="muted">No branch snapshot available.</p>'))
    if errors:
        summary += '<p class="notice">Review scan incomplete. Some records could not be read.</p>'
    body = (project_nav(project, "Reviews") + summary
            + table(("Run", "Kind", "Started", "Reviewers", "Status", "Saved", "Outputs"), rows, "No review runs found."))
    return Page(f"{project['name']} reviews", body)


def _delta_code(value: str | None) -> str:
    return f"<code>{e(display_text(value))}</code>" if value is not None else '<span class="muted">Unavailable</span>'


def _delta_count(value: int | None) -> str:
    return f"{value:,}" if value is not None else "—"


def review_delta_page(project: dict[str, Any], delta: dict[str, Any]) -> Page:
    run = link(project_url(project["uuid"], "/reviews#review-" + quote(delta["run_id"], safe="")), "Back to review run")
    status = e(delta["status"].capitalize())
    reason = e(display_text(delta["reason"]))
    files = delta["files"]
    stats = ""
    if files is not None:
        counts = ((delta["commits"], "commit"), (len(files), "file"),
                  (delta["additions"], "addition"), (delta["deletions"], "deletion"))
        stats = '<p class="delta-counts">' + "".join(
            f"<span><strong>{_delta_count(count)}</strong> {noun}{'' if count == 1 else 's'}</span>"
            for count, noun in counts) + "</p>"
    body = (project_nav(project, "Reviews") + '<div class="review-delta">'
            + f"<p>{run}</p><h1>Changes since review</h1>"
            + f'<div class="notice"><strong>{status}</strong><p>{reason}</p>{stats}</div>'
            + f'<dl><dt>Run</dt><dd>{_delta_code(delta["run_id"])}</dd>'
            + f'<dt>Repository</dt><dd>{_delta_code(delta["repo"])}</dd>'
            + f'<dt>Branch</dt><dd>{_delta_code(delta["branch"])}</dd>'
            + f'<dt>Reviewers succeeded</dt><dd>{e(delta["coverage"])}</dd>'
            + f'<dt>Focus</dt><dd>{e(display_text(delta["focus"] or "General"))}</dd></dl>'
            + table(("Snapshot", "Commit", "Base ref", "Merge base"), (
                ("Reviewed", _delta_code(delta["reviewed"]), _delta_code(delta["reviewed_base_ref"]),
                 _delta_code(delta["reviewed_merge_base"])),
                ("Current", _delta_code(delta["head"]), _delta_code(delta["base_ref"]), _delta_code(delta["merge_base"])),
            )))
    if files is not None:
        rows = []
        has_binary = False
        for entry in files:
            path = _delta_code(entry["path"])
            if entry["old_path"] is not None:
                path = _delta_code(entry["old_path"]) + " → " + path
            if entry["additions"] is None and entry["deletions"] is None:
                has_binary = True
                path += ' <span class="badge">Binary</span>'
            rows.append((path, _delta_count(entry["additions"]), _delta_count(entry["deletions"])))
        body += "<h2>Changed files</h2>"
        if has_binary:
            body += '<p class="muted">Line totals exclude binary files.</p>'
        body += table(("File", "Additions", "Deletions"), rows, "No changed files.")
    return Page(f"{project['name']} review delta", body + "</div>")


def safe_relative(path: str) -> PurePosixPath | None:
    """The artifact-relative path of a decoded URL path, or None when any segment is unsafe or hidden."""
    if path == "":
        return PurePosixPath()
    parts = path.removesuffix("/").split("/")
    if any(part in ("", ".", "..") or "\0" in part or "\\" in part or HIDDEN_NAMES.fullmatch(part) for part in parts):
        return None
    return PurePosixPath(*parts)


def crumbs(project: dict[str, Any], relative: PurePosixPath) -> str:
    items = [link(project_url(project["uuid"], "/files/"), "files")]
    for index, part in enumerate(relative.parts):
        prefix = PurePosixPath(*relative.parts[:index + 1])
        items.append(link(file_url(project["uuid"], prefix) + ("/" if index < len(relative.parts) - 1 else ""), part))
    return '<p class="crumbs">' + " / ".join(items) + "</p>"


def listing(project: dict[str, Any], relative: PurePosixPath, descriptor: int, github_base: str | None) -> str:
    folders, files = [], []
    with os.scandir(descriptor) as scan:
        for item in scan:
            if HIDDEN_NAMES.fullmatch(item.name) or item.is_symlink():
                continue
            if item.is_dir(follow_symlinks=False):
                folders.append(item.name)
            elif item.is_file(follow_symlinks=False):
                files.append((item.name, item.stat(follow_symlinks=False).st_size))
    rows = [[link(quote(name) + "/", name + "/"), ""] for name in sorted(folders)]
    rows += [[artifact_link(quote(name), name, github_base, relative / name), e(f"{size:,} B")]
             for name, size in sorted(files)]
    return crumbs(project, relative) + table(("Name", "Size"), rows, "Empty directory.")


def files_page(manager: Any, project: dict[str, Any], path: str) -> Page:
    directory = artifact_root(manager, project)
    relative = safe_relative(path)
    if directory is None or relative is None:
        return not_found()
    try:
        descriptor = open_artifact(directory, relative)
    except (OSError, ValueError):
        return not_found()
    nav = project_nav(project, "Files")
    title = f"{project['name']}: {relative}" if relative.parts else f"{project['name']} files"
    try:
        mode = os.fstat(descriptor).st_mode
        if stat.S_ISDIR(mode):
            if path and not path.endswith("/"):
                return Page(title, "", status=301, location=file_url(project["uuid"], relative) + "/")
            github_base = artifact_github_base(project, directory)
            return Page(title, nav + listing(project, relative, descriptor, github_base))
        if not stat.S_ISREG(mode):
            return not_found()
        if path.endswith("/"):
            # Served under a trailing slash, the file's relative links would resolve beneath it.
            return Page(title, "", status=301, location=file_url(project["uuid"], relative))
        size = os.fstat(descriptor).st_size
    finally:
        os.close(descriptor)
    try:
        data = read_artifact(directory, relative, limit=TEXT_LIMIT)
    except (OSError, ValueError):
        return not_found()
    if data.startswith(SQLITE_MAGIC):
        return not_found()
    head = nav + crumbs(project, relative)
    github = github_file_link(artifact_github_base(project, directory), relative)
    if github:
        head += f"<p>{github}</p>"
    if len(data) > TEXT_LIMIT:
        return Page(title, head + f'<p class="notice">This file has {size:,} bytes, more than the '
                                  f'{TEXT_LIMIT // (1024 * 1024)} MiB view limit; it is not shown.</p>')
    try:
        text = data.decode("utf-8")
        if "\0" in text:
            raise UnicodeError("NUL byte")
    except UnicodeError:
        return Page(title, head + f'<p class="notice">This file has {size:,} bytes of binary or non-UTF-8 content; it is not shown.</p>')
    if relative.suffix.lower() in (".md", ".markdown"):
        return Page(title, head + markdown(text), mermaid=has_mermaid(text))
    return Page(title, head + f'<pre class="text">{e(text)}</pre>')


def search_form(query: str, state: str) -> str:
    options = "".join(f'<option value="{value}"{" selected" if value == state else ""}>{value}</option>'
                      for value in SEARCH_STATES)
    return (f'<form class="search" action="/search" method="get"><input type="search" name="q" value="{e(query)}" '
            f'placeholder="Keywords or &quot;exact phrase&quot;" aria-label="Search projects">'
            f'<select name="state" aria-label="Project state">{options}</select><button type="submit">Search</button></form>')


def search_page(manager: Any, query: str, state: str) -> Page:
    form = "<h1>Search</h1>" + search_form(query, state if state in SEARCH_STATES else "all")
    try:
        result = manager.search_projects(query, state=state, limit=SEARCH_LIMIT)
    except ProjectError as error:
        return Page("Search", form + f'<p class="error">{e(error)}</p>', status=400)
    items = []
    for project in result["results"]:
        uuid = project["uuid"]
        root = Path(project["artifacts_path"])
        github_base = None
        if any(match["kind"] == "artifact" for match in project["matches"]):
            record = find_project(manager, uuid)
            if record is not None:
                github_base = artifact_github_base(record, artifact_root(manager, record))
        evidence = []
        for match in project["matches"]:
            source = e(match["source"])
            github = ""
            if match["kind"] == "artifact" and UUID.fullmatch(uuid):
                try:
                    relative = PurePosixPath(Path(match["source"]).relative_to(root).as_posix())
                    source = link(file_url(uuid, relative), relative)
                    github = github_file_link(github_base, relative)
                except ValueError:
                    pass
            location = f"{source}:{e(match['line'])}" + (f" · {github}" if github else "")
            evidence.append(f"<li>{location} — {e(match['excerpt'])}</li>")
        name = link(project_url(uuid), project["name"]) if UUID.fullmatch(uuid) else e(project["name"])
        items.append(f'<li class="result">{name} <span class="badge">{e(project["state"])}</span> '
                     f'<code>{e(uuid)}</code> <span class="muted">{e(", ".join(project["repository_ids"]))}</span>'
                     f'<ul>{"".join(evidence)}</ul></li>')
    summary = f"<p>{e(result['total_matches'])} matching projects" + (f", showing {SEARCH_LIMIT}" if result["truncated"] else "") + ".</p>"
    warnings = "".join(f"<li>{e(warning)}</li>" for warning in result["coverage_warnings"])
    body = (form + summary + ("<ul class=\"results\">" + "".join(items) + "</ul>" if items else "")
            + f'<p class="muted">Not searched: {e(", ".join(result["coverage"]["excluded"]))}.</p>'
            + (f'<details><summary>Coverage warnings</summary><ul>{warnings}</ul></details>' if warnings else ""))
    return Page("Search", body)


def pull_requests_page(project: dict[str, Any], fragment: bool) -> Page:
    rows = []
    for pulls in prs.lookup(project):
        for branch, found in pulls.branches.items():
            if not found:
                rows.append([e(pulls.repo), f"<code>{e(branch)}</code>", '<span class="muted">no pull request</span>', "", ""])
            for pr in found:
                url = pr["url"]
                number = link(url, f"#{pr['number']}") if url.startswith("https://") else e(f"#{pr['number']}")
                rows.append([e(pulls.repo), f"<code>{e(branch)}</code>", number, e(pr["title"]), e(pr["state"].lower())])
        if pulls.unavailable is not None:
            rows.append([e(pulls.repo), "", f'<span class="muted">unavailable ({e(pulls.unavailable)})</span>', "", ""])
    content = table(("Repository", "Branch", "Pull request", "Title", "State"), rows, "No recorded branches.")
    if fragment:
        return Page("Pull requests", content, fragment=True)
    return Page(f"{project['name']} pull requests", project_nav(project, "") + "<h2>Pull requests</h2>" + content)
