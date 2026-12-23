# Web UI

`baton web` serves a local, read-only web UI for exploring active, paused and
archived projects, including their status, saved artifacts, boards, review runs
and pull requests.

```sh
baton web                 # http://127.0.0.1:8742/ until Ctrl-C
baton web --port 0        # pick a free port; the URL is printed
baton web --open          # also open the default browser
```

The server runs in the foreground and stops with Ctrl-C (or SIGTERM). It binds
`127.0.0.1` only; there is no option to listen on other interfaces. A port that
is already in use is reported and the command exits with status 1.

## Dashboard

The home page loads a local slot list without contacting GitHub. With JavaScript
enabled, the live slot area refreshes every 15 seconds while visible and once a
minute when hidden. Browsers can throttle or suspend hidden tabs. Return to the
page to refresh immediately. Search, paused and archived lists and other pages
still refresh on reload. Tabs share local scans and one PR monitor per server.
The first live request waits for a local scan. Up to four branches are checked
in parallel within a shared five-second budget. After 15 seconds, the next
request returns the previous scan and starts a background refresh. The new
results appear on the next poll. The local scan timestamp identifies the
snapshot on display.

Slots stay in p1–p10 order. The colored marks match the legend above the table.
Select a status to expand its board signals, PR changes and review snapshots.
Open rows stay expanded for the same project across automatic refreshes.

- **Needs attention** highlights unanswered questions, held failures, cancelled
  prerequisites, interrupted reviews, pending operations, branch problems and PR
  failures or conflicts. **Human** indicates an unanswered question addressed
  exactly to `human`. Other follow-up goes to the owner. Board activity is advisory.
- **Ready for follow-up** includes review drift, a merged live member and recent
  review, comment or check changes. The latest change stays until superseded.
- **Working** shows running reviews, in-progress tasks and pending checks.
- **Idle** distinguishes free slots from projects with no current signal.

Unknown or stale evidence can mean a busy board, missing registry data, an
incomplete scan or an unavailable lookup. Board links include unanswered questions
older than the recent post list, up to 200 questions with human questions first.
The Reviews page compares local committed HEAD and merge base with the latest
completed general implementation review covering the whole branch with at least
one successful reviewer. For older runs without a recorded diff root, only runs
launched at the checkout root qualify. Check coverage separately.
No fetch occurs. A matching snapshot says nothing about uncommitted files or approval.
Select **Changes since review** in a dashboard snapshot or on the Reviews page
to compare that run with the current committed branch. The comparison runs
when opened and shows the reviewed and current commit, base and merge base
alongside the review's focus and coverage. When the snapshots can be compared
incrementally, it shows commit and line totals and the changed files, including
renames and binary files. The run must include its base commit. If the base or
history changed, or evidence is unavailable, the page explains why it cannot
report incremental changes.

Run `baton web --open --notify` to get desktop summaries without running a second
command. Only dashboard refreshes request new rounds. The server finishes any
round in progress when the last tab closes. For unattended waits, see
[Watching pull requests](projects.md#watching-pull-requests).

## Views

- **Projects** (`/`): the ten coordinator slots with their active project, state,
  repositories, owner provider and any pending operation. Paused projects appear
  separately, followed by archived projects, newest first and ten per page.
  A search box is on every page.
- **Project** (`/project/UUID`): identity (name, previous names, slot, owner,
  follow-up lineage), the branch table that `baton status` reports, retired
  members, status errors, and links to the architecture brief, plan, subplans,
  retrospective and follow-up context. Paused projects have no assigned slot and
  keep the same page URL when reassigned. Archived projects show their archived
  record. Projects are addressed by full UUID, so reused names never collide.
- **Board** (`/project/UUID/board`): for an active or paused project, the overview, tasks
  (state, assignee, blockers, held, settlement), per-agent activity and the most
  recent 50 posts. For an archived project, links to the sealed
  `coordination/overview.md` and `coordination/history.md`.
- **Reviews** (`/project/UUID/reviews`): review runs with kind and focus, start
  time, reviewer coverage and status. Saved runs link to each reviewer's saved
  output. Completed implementation runs can link to **Changes since review**,
  which shows the committed delta summary and file list for a qualifying run.
  Unsaved runs list the temporary directory. Review deltas are computed locally
  and exclude uncommitted changes and patch text.
- **Files** (`/project/UUID/files/...`): the artifact directory. Markdown is
  rendered, other UTF-8 text is shown as is, and anything else gets a size notice.
  File URLs mirror the directory layout, so relative links between artifacts work.
- **Search** (`/search?q=...&state=all|active|paused|archived`): the same literal search
  as `baton search`, with excerpts linking to the matching artifact.
- **Pull requests**: the project page looks up each recorded branch's pull
  requests with `gh pr list` after it loads. Each call has 5 seconds, the whole
  lookup 15 seconds, and successful results remain visible alongside failures. A missing source
  checkout, a non-GitHub remote, a missing `gh` or a failed call shows
  "unavailable"; the rest of the page does not depend on the network.

Artifact files have a GitHub link when the artifacts checkout has a GitHub
origin. Copy it to share the file with anyone who has access to the repository.
The link points to the project's dedicated artifacts branch as long as the
artifacts live in that branch's worktree. This includes archives that retain their
worktree after force cleanup. Artifacts in the shared checkout link to the default
branch (usually `main`). A file becomes accessible on GitHub once it is published
to the linked branch.

Markdown and Mermaid diagrams render in the browser. Select a rendered diagram
to open it full screen. Use **+** and **−** to zoom, scroll in either direction to
explore, and use **Fit to screen** to reset the view. Press **Esc** or select
**Close** to return to the page. A diagram that fails to parse stays visible as
its source with the error beneath it.

## Read-only guarantees

The UI changes nothing: not the registry, artifacts, boards, Git state or GitHub.
Only GET and HEAD are accepted. If the registry has not been initialized, pages say
so instead of creating or repairing it, even from a trusted installation. Board
reads use the same shared lock and read-only SQLite connection as `baton blackboard
read`, serialized within the server, so SQLite may touch a live board's `-wal` and
`-shm` sidecars as CLI reads already do. Because `baton web` writes nothing, it is
not subject to [runtime write protection](installation.md#runtime-write-protection).

## Safety model

Use the dashboard only on a trusted single-user host. It has no authentication.
Other local users can read project files, questions and PR details that the
launching user's GitHub account can access.

- Requests whose `Host` header is not `127.0.0.1:PORT` are refused, which stops
  DNS rebinding. When a browser sends `Sec-Fetch-Site`, only `same-origin` and
  `none` (typed or bookmarked URLs) are accepted, so pages on other sites or other
  local ports cannot make the UI run lookups. No CORS headers are sent.
- Every response carries a restrictive Content Security Policy: scripts, styles,
  images and connections only from the server itself, no inline scripts, no
  framing. Pages that contain Mermaid diagrams also allow inline styles, which
  Mermaid's SVG output needs; nothing else is relaxed.
- Artifact text, board posts and saved reviews are untrusted. Markdown is sent
  escaped and rendered with raw HTML disabled; only relative, `http(s)` and
  `mailto` links are kept, and images become links. Mermaid runs at its `strict`
  security level with HTML labels off, so labels are plain text and click
  directives are ignored.
- File views open each path component without following symlinks and refuse
  hidden entries, `..`, live board files (`blackboard.sqlite*`,
  `blackboard-lock.md`) and SQLite databases. Raw artifact bytes are never sent;
  text over 2 MiB, binary and non-UTF-8 files get a notice instead.

## Limits

- Only the dashboard slot area refreshes automatically. No project actions are available.
- Code worktrees, provider transcripts, unsaved worktree notes, sealed board
  databases and the output files of unsaved review runs are not browsable.
- Relative links work between artifact files. A relative link inside a board
  post or the board overview resolves against the board page and does not
  reach the artifact.

## Vendored browser libraries

The Python runtime stays standard-library only. The UI ships two browser
libraries, vendored unmodified with their license texts under
`baton/web/static/vendor/`: markdown-it 15.0.3 and Mermaid 11.17.2, both MIT,
with permissively licensed bundled packages. `VENDORED.json` records each file's
version, source URL and SHA-256, and [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)
summarizes the licenses. Mermaid is pinned to the 11.x line because every 12.x
release bundles elkjs (EPL-2.0 OR GPL-3.0-or-later); any version bump must repeat
the bundled-license check against the release's source map.
