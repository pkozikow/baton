# Projects

## Lifecycle

`baton init` creates the coordinator, its ten slots, the code-worktrees root and the
default artifact repository. A project is assigned to a slot with `baton create`.
It receives a stable coordinator and a worktree per participating repository.
Repository names and relative paths resolve under the configured
[source-repository root](configuration.md#storage-roots).
Agents plan, implement and review in those worktrees, coordinating through the
blackboard. When the work is merged, `baton cleanup` seals the coordination history
and releases the slot; `baton abandon` closes the project's PRs first. A
[follow-up project](#follow-up-projects) can then continue from the archive. The
[Quick start](../README.md#quick-start) shows the commands. Paths from
`baton status --json` are authoritative, especially `master_path`, `current_entry`,
and per-entry `subplan_path` and PR bases. Never reconstruct registered paths from
branch names.

## Worktree setup

A repository can prepare each new code worktree automatically. Commit a
`baton.toml` at the repository root along with executable scripts that start
with a shebang. For example, setup could install dependencies and verify
could check that a local build works.

```toml
[worktree]
setup = "./scripts/setup-worktree.sh"
verify = "./scripts/check-worktree.sh"
```

Only `setup` is required. Each value must name a regular executable file
inside the checkout. Shell commands, arguments, symlinks, parent traversal
and paths into `.git` are unsupported. The file limits are 64 KiB for
`baton.toml` and 1 MiB per script.

**Review the repository and its dependencies before granting trust.** Scripts
run with your permissions and can invoke other code, access credentials and
use the network. Baton checks the declaration and declared scripts only.
Changes to other files, including imported code, do not invalidate trust.

```sh
baton setup trust /path/to/example-repo
baton create example --repos example-repo --selector p1
baton setup verify example-repo --selector example
baton setup run example-repo --selector example --member second
baton setup revoke /path/to/example-repo
```

Use an exact Git checkout root for trust and revoke. Neither command runs a
script. Baton keeps one approval per Git common directory in the local
coordinator registry. Trust also creates a random identifier in the Git
common directory (`baton-setup-id`). It carries no approval on its own and
remains after revocation. Linked worktrees share it. A separate clone needs its
own approval. If the declaration or either script changes, review the new
files, trust that checkout and retry. This replaces the previous approval.
Revoking applies to future checks, even if the declaration has been removed.

Use a private local coordinator registry. For setup, Baton requires a
user-owned approval directory with no group or other permissions. Its
ancestors must belong to you or root and prevent other users from replacing
entries. Group or world write access requires the sticky bit. On macOS,
check ACLs as well as Unix permissions. Use a registered Git checkout,
since copying a linked worktree's files does not register another worktree.
If the primary checkout uses `git init --separate-git-dir`, grant or revoke
trust from a registered linked worktree instead.

After registration, `create` (including follow-ups), `add` and `branch add`
run setup and then any declared verifier for newly created code worktrees.
An absent declaration does nothing. An unapproved repository gets a notice
and is skipped. A changed declaration or script, a failed step or a timeout
returns a nonzero exit. Other newly added repositories still get their turn.
**The project is already active.** Fix the problem and use the printed
`baton setup run` command to retry in place. You can also run it to prepare
an existing worktree. `baton setup verify` runs just the verifier and requires
one. Both commands accept `--selector` and `--member` as for `baton path`.
Use `--canonical` to bypass repository aliases, as printed in retry commands.
There is no background retry or record of successful runs.

Write idempotent, noninteractive scripts. Each step has 15 minutes, closed
input and inherited output. Baton runs a private copy of the approved bytes.
Use the working directory or `BATON_WORKTREE` for repository files because
`$0` and `BASH_SOURCE` point to the temporary copy. The environment also
includes `BATON_PROJECT_UUID`, `BATON_SLOT`, `BATON_REPO_ID` and
`BATON_BRANCH`. Baton removes Git-local overrides, provider session identifiers
and its runtime write override. `BATON_REPO` retains its coordinator meaning.

Leave tracked files unchanged and keep generated files Git-ignored so that
later operations can pass clean-worktree checks. Avoid printing secrets and
starting daemons. Baton kills remaining processes in the script's process
group when the step ends. Do not run nested project mutations. They will
wait on the slot lock held by the parent command until setup times out.

## Portable project briefings

Use `baton brief` to recover context or share it with a reviewer. From a project
checkout, omit the selector. Elsewhere, select a project by name, UUID or slot.
Paused projects remain available by name or UUID.

```sh
baton brief --selector example
baton brief --selector example --repo example-repo --max-bytes 8000
```

The command reads local records without claiming a session, assigning work,
fetching Git refs or contacting a provider. Review the text before sharing it.
It can include private board content, local paths and validation references.
It grants no authority. Use `baton handoff` for worker instructions.

- Pending human questions come first. Held and blocked tasks precede ordinary
  work. The overview supplies the recorded objective, constraints and phase.
  Keep it up to date with `baton blackboard edit`. Record decisions and their
  reasons with `baton blackboard post --kind decision`.
- The repository filter uses current task assignments and retains the shared
  overview, unscoped tasks and project-wide questions and decisions. It skips
  replies with uncertain scope. Shared prose may mention other repositories.
- Branches show local commits or retirement commits. The newest observed saved
  implementation review per checkout and branch describes a past snapshot.
  Reviewer counts indicate execution coverage. Verify the commit and read the
  findings before relying on it. Current task settlements supply outcomes and
  report references. Baton never reads session transcripts or report bodies.
- The default limit is 32,000 UTF-8 bytes including the newline. The minimum
  is 512. An ellipsis marks shortened fields or omitted records. Section limits
  apply even with larger budgets. Missing or busy sources yield labeled partial
  output. Use `baton status --selector PROJECT --json` for plan paths and
  authoritative linked Docs, `baton blackboard read` for context,
  `baton task list` for work and `baton review list` for review history.

## Watching pull requests

```sh
baton watch --selector PROJECT
baton watch --all --notify
baton watch --selector PROJECT --wait --timeout 300 --json
```

Choose one active project by name, UUID or slot, or follow all active projects.
A selector stays tied to the original UUID across renames and slot changes.
Each invocation reports a baseline, then changes for up to 600 seconds. Set
`--timeout` to a positive duration up to 3600 seconds. With `--wait`, an existing
failure appears in the baseline. The command returns after the first round
with a subsequent PR change. Check the baseline if you need to act immediately.
A newly available source establishes its own baseline. Lookup errors and
recoveries alone never satisfy a wait.

`--json` writes one versioned JSON object per line. Read `type` for baseline,
change, degraded, recovered, warning or summary. Branch records include the
project UUID, repository, member and branch. Changes map fields to pairs of
previous and new values. Inspect warnings and the final summary for incomplete
coverage. Exit 0 means ordinary completion or a matching change, 1 means no
usable observations or loss of the selected project, 2 means invalid arguments
and 3 means a wait expired without a change.

Both web and terminal use authenticated `gh` reads on GitHub.com. Each process
starts at most one monitoring round per minute, spending up to 15 seconds and
30 GitHub calls per round, five seconds per call. Larger sets rotate across
rounds. Failed targets retry in normal rotation. An explicit rate-limit error
pauses remote polling for five minutes. Check the PR directly if coverage is
incomplete or the reported status is stale.

Baton follows one same-repository PR per live code branch. Discovery considers
up to 20 candidates for the branch. It checks PR state, head, base, conflict,
review decision, latest submitted review and conversation comment, CI failures
and up to 100 check contexts on the verified head. Passing means the reported
required checks all succeeded. Additional checks may still appear. A push or
retarget resets check comparisons. Polling can miss short-lived changes.

Add `--notify` to either command to request at most one native desktop summary
per changed round. macOS uses `osascript` and Linux uses `notify-send` when
available. A desktop session and permission to display alerts are needed.
A detected delivery failure disables further attempts in that process.
Independent processes can duplicate notifications. No state survives restart.
No agent wakes automatically. Inspect the evidence and follow existing approval,
publication and member retirement rules.

## PR status and wait

```sh
baton pr status --selector PROJECT --cursor-file "/printed/physical/path/pr-cursor.json" --json
baton pr wait --selector PROJECT --until any-change --timeout 300 --cursor-file "/printed/physical/path/pr-cursor.json" --json
baton pr wait --selector PROJECT --repo REPO --member MEMBER --until ready --json
```

From a registered checkout or project coordinator, omit `--selector` to select
its active project. Use `--repo` and optionally `--member` to narrow the selection.
Status takes one bounded sample round of up to four branches. If the selection
needs additional rounds, repeat status with the same `--cursor-file` path to
rotate into deferred rows. The first verified observation sets a baseline for
each branch. Refreshing status keeps existing baselines so the next wait can
report intervening changes. Wait defaults to `any-change` and 600 seconds.
The maximum timeout is 3600 seconds. Use narrower filters when the selection
cannot be sampled twice in the time available.

Both commands create the cursor file if absent and update it if it holds a
valid cursor for the same project and filters. Use a physical path in an
existing directory that you own and that only you can write. Baton creates the
file with mode `0600` and rejects symlinks, hardlinks and noncursor files.
Print a physical filename to paste in the examples above, including from a
fresh shell.

```sh
cursor_dir=$(mktemp -d) &&
  (cd "$cursor_dir" && printf '%s/pr-cursor.json\n' "$(pwd -P)")
```

Each command holds an exclusive lock from before it reads the file through its
final update. A second command with the same file exits immediately with
`cursor_busy`. Status with another cursor or without a cursor file can still
run concurrently. Baton keeps the lock files in `.baton-pr-cursor-locks`
beside the cursor.

File mode keeps comparison state out of the invocation and JSON response, with
`cursor: null` in the response. Both commands also accept an inline JSON
response token via `--since "$cursor"`.

- `any-change` returns on a verified PR transition, including CI, review,
  comments, thread resolution, bot feedback, retargeting or closure.
- `green` needs two complete passing sweeps with samples at least a minute
  apart on identical PR heads, base commits and effective policy. Checks must
  match every configured required context and App binding. When GitHub has
  reported checks on a verified test merge commit, Baton evaluates those checks.
  It uses head checks when the test merge commit has no reported status.
  When the base has required checks, optional checks are advisory. When the
  base has no required checks, active jobs and failed, errored or timed-out
  checks block green. Cancelled and skipped checks are advisory. Both
  `status` and `wait` accept repeatable `--advisory-check NAME` flags to
  exempt exact check names on bases with no required checks. Required checks
  always apply. Use the same flags across status and wait for consistent
  comparisons. Wait starts with zero trusted samples.
- `ready` also needs open non-draft PRs, expected bases, matching local tips,
  verified mergeability, satisfied reviews and [configured review bots](configuration.md#review-bots),
  resolved threads, verified clearance of predecessor and file-overlap checks,
  and complete feedback coverage across issue and inline comments.

Check access and coverage on each row. The authenticated GitHub reads for
classic protection need Administration read access for fine-grained credentials.
Effective rules use Metadata read access. Review, check and compare evidence
also needs visibility into the PR and commits. A missing required check is
pending. An unreadable policy or incomplete check page leaves the check
decision unknown. The `optional_failures` list reports completed nonpassing
optional checks, including advisory results. Baton uses GitHub's review
decision to verify effective approval requirements, including attribution-dependent approvals
when the policy requires a nonzero number of approvals. Overlap comparisons
include both names in a rename and hold known overlap through later base
advances until GitHub ancestry verifies base
incorporation. A cold start reports uncertainty about earlier base movements.
A GitHub rate-limit response pauses remote polling for five minutes.

JSON mode emits one versioned object with `reason`, `warnings`, `partial`,
`cursor`, `changes` and `rows`. Each row includes its UUID, repository,
member and branch, PR identity, observed commits, nested gate evidence,
blockers and observation age. `checks.revision` is an opaque comparison digest
for verified CI evidence. It changes when the evaluated commit, applicable
policy or gate-relevant runs change and is null when verification is unavailable.
Changes in advisory failures are reported separately.
Rows with `coverage` of `deferred` were outside this round's batch. Inline
tokens appear only in JSON and can hold up to 64 KiB. Cursor files can hold up
to 8 MiB. Both formats support up to 100 targets and require the same project
and filters when resuming. Short-lived events can fall between polls.

| Exit | Reason |
| --- | --- |
| 0 | `status` has usable evidence or `matched` means the requested wait condition was observed. |
| 1 | `unavailable`, `cursor_busy`, `duplicate_waiter`, `selection_changed`, or `closed` or `merged` during a green/ready wait. |
| 2 | `invalid_input` or `invalid_cursor`. |
| 3 | `timeout` with the latest available rows and cursor. |
| 130 | `interrupted`. |

On `selection_changed`, take a new baseline. One wait per project can run
at a time. Wait for it to finish before reusing its cursor file. To check
status in parallel, omit `--cursor-file` or use a different file. Treat the
output as evidence and follow the existing approval, publication and retirement rules.

## Project discovery

See [Find and revisit projects](../README.md#find-and-revisit-projects) for
examples. Run search from any directory, including outside Git and without an active
project. It scans the configured project registry and saved archives. `--state`
is `all` by default. `active` selects projects assigned to a slot, including
pending operations. `paused` selects unassigned projects, including pending
abandonment. `archived` selects closed projects. Results retain their actual
lifecycle state.

The query is one string of literal, case-insensitive keywords and double-quoted
phrases. All terms must occur within the same project, possibly in different
sources. A phrase stays within one source, with whitespace normalized across
wrapped lines. There is no regex, stemming, or semantic search. Empty queries and
unmatched quotes are errors. No matches returns exit 0 with an empty JSON `results` array.

Search covers project names/previous names, UUIDs, repository IDs, branch/member
names (including retired members), and selected saved `.md`/`.txt` artifacts such
as plans, subplans, retrospectives and archived notes. Saved `coordination/overview.md` and `coordination/history.md` are included.
Coverage and exclusions are reported in output.
Provider conversations, source code, Git history, unsaved worktree notes, live
SQLite boards and hidden export duplicates are excluded. Search never exports or
repairs a board, follows symlinks, or visits historical worktree/slot paths.
Missing or unsafe files and ambiguous artifact directories produce coverage
warnings. Use the returned artifact directory for direct inspection of excluded
saved evidence. Search neither claims ownership nor launches a provider.

One result is returned per UUID. Rank favors terms found in metadata, then distinct
matching artifacts, with UUID as a stable tie-breaker; repeated text in one file
does not increase that file's rank. Text and versioned JSON output provide bounded
excerpts and source references, identity, owner information and artifact/plan
paths. `--limit` defaults to 20 and must be positive. The entire corpus is searched
before limiting results; totals and truncation are reported. JSON stays on stdout,
with diagnostics on stderr. Review warnings before treating no matches as complete
coverage.

Search scans saved text directly without an index or service. For performance
measurement, see the [developer benchmark](../README.md#development).

An agent can refine queries and read matching artifacts to identify the intended
project. If several candidates remain plausible, ask the user to clarify. Follow-up
commands should use the selected UUID. A current project name or previous name
takes precedence over an archived name. Slots select current occupants, and
ambiguous archived names require a full UUID. Finding a project does not reopen it or authorize new work.

## Project selectors

Project-scoped commands accept `--selector PROJECT` from any directory. Selectors
use a project name, full UUID, or current slot (`p1` through `p10`); commands retain
their lifecycle eligibility rules. Without a selector, commands infer the
current project as before. `status`, `path`, `rename`, `cleanup`, and `abandon` also
retain their positional project forms; do not combine a positional project with
`--selector`.

Use `baton add --selector PROJECT REPO...` to add repositories to a selected
project. Use `baton path --selector PROJECT [REPO] [--member NAME]` for its registered
paths: with `--selector`, a single positional argument is the repository. The old
`baton path [PROJECT] [REPO] [--member NAME]` form remains accepted.

Use `baton path --artifacts` for the current project's artifact directory, or
`baton path --selector PROJECT --artifacts` from anywhere. The positional form
`baton path PROJECT --artifacts` is also accepted; in artifacts mode the positional
argument is strictly a project selector, without repository-name fallback.
`--artifacts` cannot be combined with a repository argument or `--member`.
Paused and archived projects are selectable by full UUID or an unambiguous
name. A current project name takes precedence over an archived name, and slots
select only their current occupants. The command
prints the recorded absolute `artifacts_path`, which stays stable through renames.

Creation instead selects a target slot: `baton create NAME --selector p1 --repos REPO...`
works from anywhere. Only `p1` through `p10` are accepted here; omitting
`--selector` still uses the current coordinator slot. This also applies to
`create follow-up --from UUID`.

Existing project-scoped commands retain their `--selector` support. Global
`list`, `init`, `search`, and `doctor`, and aggregate `retro pending` and
`retro summarize`, do not select a project.

## Coordinator slots

Coordinator slots and their idle branches are `p1` through `p10`. An occupied
slot uses the project name as its local branch and has a Git-ignored `project`
symlink to the assigned project's coordinator. Terminal tabs can stay in their
slot directories. `main`, `baton-coordinator`, and the slot names are reserved.
`baton list` shows the ten slots and unassigned projects.

New projects have a UUID-keyed coordinator worktree at
`<slots_root>/coordinators/<project-uuid>`. It holds the manifest and managed
repository links. Its path stays fixed across slot assignments, and
`baton status --json` reports it as `coordinator`. Code changes belong in
the participating worktrees. `baton handoff` supplies authoritative paths and
worker rules. Existing slot-based coordinators stay in place until their
projects are paused or closed.

## Pause and reassign

Finish any pending project operation and exit the owner session, including its
workers. Then run:

```sh
baton pause --selector p1
```

Baton refuses to pause while a tracked owner holds its lease, even with
`--confirm-stopped`. An unowned project or one with a recorded clean exit from
`baton session start` or `baton session resume` needs no flag. If Baton cannot
verify the exit, wait for the owner and workers to stop, then retry with
`--confirm-stopped`.

Always use Baton to resume the owner so it can track the launch. If you launch
the owner directly in its provider, run `baton session claim` again before
working so Baton won't rely on an earlier exit.

If the project still uses a slot-based coordinator, the first pause migrates
its clean coordinator checkout to a stable worktree. Move any local
ignored files out of a legacy coordinator before pausing, since Git cannot carry
them into the new checkout. A failed preflight leaves the project active.
Pausing preserves the project UUID, owner session ID, code worktrees,
uncommitted code, blackboard, artifact paths, and PRs.

The slot returns to its idle branch. A paused project can be inspected by name or
UUID, and Baton refuses new work until the project is reassigned. The remaining
worktrees stay on disk, so leave them alone while the project is paused.

To reactivate the project, choose a free slot:

```sh
baton resume --selector PROJECT --slot p7
baton session resume --selector p7
```

`baton resume` assigns the slot. `baton session resume` launches the same owner
in the stable coordinator and tracks its lifetime. For migrated Antigravity
projects whose owner started in the original slot directory, owner resume is
blocked because Antigravity retains the conversation's old workspace. Projects
whose owner already started in the stable coordinator can resume there.

Use `baton abandon --selector PROJECT` to abandon a paused project directly.
The usual PR confirmations and archival safeguards apply, with no free slot
required. Use a Baton version that supports stable coordinators while any
such project remains in the registry.

## Artifact directories

New projects store artifacts in
`<artifacts_root>/<creation-name>-<first-eight-UUID-hex-characters>/`. The exact
absolute `artifacts_path` is persisted in the project manifest and remains stable
through project renames. `master_path` and each entry's `subplan_path` from status
remain authoritative.

Reusing a completed project's name creates a separate artifact directory; an actual
UUID-prefix/path collision is refused, including a directory whose tracked files were
deleted without a commit. The full UUID remains the identity.

Artifact commits use
`baton artifacts commit --selector NAME -m MESSAGE /absolute/path...`. Full UUID
selectors are accepted. When the artifact checkout has an `origin` remote, the
command syncs with it and pushes the commit; `--no-push` commits locally only. Shared blackboard files are ignored coordination state; use
`baton blackboard` commands and never commit them.

With [`dedicated_artifacts_branch`](configuration.md#dedicated-artifacts-branch)
on, a new project's `artifacts_path` is inside its own artifacts worktree, on its
own branch (status reports `artifacts_branch` with `branch`, `path` and
`base_ref`), and artifact commits are pushed to that branch instead of the default
branch. Cleanup merges the branch and switches `artifacts_path` to
`<artifacts_root>/<creation-name>-<uuid8>` in the shared checkout. Commits without
a project branch, such as those of archived projects, are published through
pull requests that Baton merges.

A Markdown artifact can be linked to a Google Doc with `baton gdoc link`; the Doc
then owns its text and `baton gdoc pull` commits it back as an archive.
`baton status --json` lists such links as `gdoc_links`. See
[Google Doc archives](gdoc.md).

## Branches and coordinator links

New projects use `<branch-prefix>/<project>` branches in participating repositories (see
[Branch prefix](configuration.md#branch-prefix)); existing source checkouts stay on
their current branches. Only the project parent changes branch topology or publishes native
stacks; use the bundled planning skill's multi-branch reference for coordination
details.

Independent `baton branch add` operations allow uncommitted changes in existing
members because they create a separate worktree from the default branch.
Stacked additions (`--after`) still require clean registered worktrees. Member
name, branch, and destination-path conflicts remain errors.

| Command | Purpose |
| --- | --- |
| `baton add REPO... [--selector PROJECT]` | Add repositories to a project |
| `baton rename NAME [PROJECT]` | Rename a project; the previous name stays selectable |
| `baton path [PROJECT] [REPO] [--member NAME]` | Print a registered checkout path |
| `baton list` | List the coordinator slots and their projects |
| `baton branch init REPO MEMBER` | Name the first checkout of a repository |
| `baton branch add REPO MEMBER [--after MEMBER]` | Add an independent branch, or extend a native stack |
| `baton branch register REPO MEMBER [--after MEMBER]` | Register a branch created directly with `gh stack` |
| `baton branch cleanup REPO MEMBER` / `branch prune [REPO]` | Retire one member, or all eligible members |
| `baton branch abandon REPO MEMBER` | Close matching open PRs and retire one member, even without a PR |
| `baton stack status REPO [--member NAME]` | Inspect a native stack group |
| `baton status --all` | Also show retired members in text output |

Coordinator links use `repos/<repo>--<member>` for every named checkout, including a
named first member. An unnamed first checkout uses `repos/<repo>`. Retiring the
first member does not create a plain link to another member. Status reports each
checkout's canonical link. Unexpected targets and regular files block reconciliation;
in-progress operations track the exact links they are authorized to change.

## Member retirement

Use `baton branch abandon REPO MEMBER --dry-run` to preview the worktree
and PRs affected. Omit `--dry-run` to abandon the member and keep the project
active. Use `--selector PROJECT` to target a project from elsewhere.
This works even if the branch has unpublished commits or never had a PR.

After local safety checks, Baton automatically closes all open PRs from that
branch in the same GitHub repository, even if the local tip has moved. It skips
forks and leaves remote branches intact. If PR discovery or closure fails, the
local worktree stays in place. Retry after resolving the error. Some PRs may
already have closed.

`branch cleanup` and `branch prune` leave PRs open. Each accepts an integrated tip (verified through Git ancestry or
merged-PR evidence), or an abandoned tip whose closed, unmerged PR matches the exact
local commit. Any open PR for the branch blocks these commands, including when the tip
is already integrated. GitHub PR lookup failures block retirement; pending operations
recheck PR state before removing worktrees or changing native tracking.

For an explicitly selected stack child, `branch cleanup` can also verify a
remote rebase after its predecessor was integrated. The PR merge commit must
be on the default branch. Both linear histories must start from identical
trees and match commit by commit, including messages and every resulting tree.
Baton prints both tips and archives the original local commit without resetting
the branch. This recovery requires a clean worktree and does not apply to
`branch prune` or whole-project cleanup.

If the merged head is missing locally, cleanup fetches the PR head without
updating local branches. A dry run only prints the fetch command to run before
retrying.

Additional local commits after a merged or closed PR need their own integration or
abandonment evidence.

Retirement preserves the tip in an archive ref and records `integrated` or `abandoned`
in its history. Dirty files and unarchived notes retain their existing safeguards.
Abandoned native stack members must retire as a whole group: partial removal would
leave native tracking referencing an unmerged missing branch. Use `branch prune` once
all live group members are eligible; unsafe groups are skipped without affecting
unrelated eligible members. Native tracking is removed locally only for the completed
group. No retirement command deletes a remote branch.

## Sessions and ownership

After creating a project, run `baton session start --provider NAME` from its
slot. Baton starts an agent in the project's coordinator and tracks the session's
lifetime. The first top-level agent claims its real runtime session with
`baton session claim --provider NAME`. For stable-coordinator projects, that
first claim must come from the coordinator. Every registered provider can own a
project. Session variables and claim guidance are described in
[Providers](configuration.md#providers). Ownership is permanent. Exploratory and
retrospective forks inherit history but never ownership. Exit the owner before
[closing a stable-coordinator project](#notes-and-cleanup).

`baton session start|show|resume|fork` and `baton retro` infer the project from
its assigned slot, coordinator, or registered branch. Otherwise pass
`--selector`. Resume and fork launch the owner's CLI. For providers without a native fork, `session fork` starts a fresh session
whose prompt says no owner history is available; Baton never resumes the real owner
session to emulate a fork. Use `baton open-plan` to open the
current project's existing branch subplan or master plan in `$VISUAL`, then
`$EDITOR`, falling back to `vim`; the value is split like a shell command, so
`EDITOR="code -w"` works.

`session show` and `session fork` also accept a closed project's unambiguous name
or full UUID. `claim`, `resume` and implicit branch inference remain active-only.
A closed-project fork uses the first repository's recorded source checkout. A missing/replaced
source or absent owner fails clearly; Baton does not create a worktree, switch
branches, reopen the project, or fall back to its old coordinator slot. The source
checkout may have changed since closure. [OpenCode](configuration.md#opencode)
starts fresh here because its forks keep the original coordinator location.
Use saved artifacts and any inherited owner
history as historical evidence. The fork prompt includes the frozen identity and
artifact paths, and grants no ownership or authority to direct workers. Native
provider/session failures propagate without resuming the owner as a substitute.


## Notes and cleanup

For a stable-coordinator project, `baton cleanup` (including `--force`) and
`baton abandon` refuse while a Baton-managed owner session is running. The owner
can run the retrospective, join all workers and reviews, stop services, and
preview ordinary cleanup with `baton cleanup --selector PROJECT --dry-run`.
After the owner hands back the command, exit the agent and wait for
`baton session start` or `baton session resume` to return to the shell. Then run
`baton cleanup --selector PROJECT` from your terminal and respond to any prompts.
Use the exact command from `baton status --selector PROJECT` for pending operations.
Cleanup and abandonment list local files in a stable coordinator, including
ignored files, and save them in a local Git stash after confirmation.

Cleanup fetches each repository's default branch before checking whether project
branches are merged, including squash merges verified through GitHub PRs.
`baton cleanup --dry-run` also refreshes these remote-tracking refs; it preserves
project state, local branches, and worktrees. If fetching fails, cleanup stops
without using stale merge evidence. `--allow-unmerged REPO[:MEMBER]` (repeatable)
skips the merged-PR check for a whole repository or one member (`root` names an
unnamed first checkout), preserving unmerged tips under archive refs before
removing the worktrees.

Archive relevant ignored repository notes before cleanup. `BATON_NOTE_DIRS` is a
path-separated list of relative note directories; the default includes both `notes`
and `thoughts`. An explicit override replaces that list.

Cleanup and retirement check each ignored note for an identical archived
copy or a deliberate omission in the project's `archive-skipped.txt`.
Each line is a JSON array of four strings, in order — repository ID, full
registered branch name, checkout-relative path and lowercase SHA-256 hex
digest of the reviewed contents. A path alone no longer exempts any file.
Recheck the note before recording a skip, including after a branch rename.
Keep sensitive contents out of artifacts. Deliberately excluded private notes
normally use the same skip record. Withhold it for revealing paths, prohibited
metadata or a file containing just a short secret such as a PIN. In those
cases, or if the note still needs preservation, secure it outside the worktree,
remove the original when ready and repeat the cleanup or retirement dry run.
See [note archival](../agent-skills/baton-retro/SKILL.md#archive-repository-notes).

Cleanup seals the coordination history before removing worktrees; see
[Blackboard and tasks](blackboard-and-tasks.md#cleanup-and-sealed-archives).

### Projects with an artifacts branch

For a project created with
[`dedicated_artifacts_branch`](configuration.md#dedicated-artifacts-branch) on,
cleanup merges the project's artifacts branch through one pull request using the
configured artifacts merge method:

1. **Inspect** (also on `--dry-run` and on every resume), before anything changes.
   Cleanup refuses when `gh` is unavailable or not authenticated; the artifacts
   worktree is not on its branch; a pull request for the branch was closed without
   merging; the branch changes files outside the project's own directory since its
   merge base with the default branch; the artifacts worktree has modified or
   untracked files (except the `coordination/` evidence an interrupted seal left);
   or the shared checkout cannot take the merge: it is not on its default branch, it
   has unpublished commits outside the artifacts root, a local file collides with an
   upstream change, the repository disallows the configured merge method, or the
   final directory exists locally outside the tracked project history. Ignored
   files in the artifacts worktree, other than board files, are deleted with it
   after confirmation.
2. **Seal**: the project becomes `cleaning`, and the sealed `coordination/` is
   committed and pushed to the branch. Its manifest names the final directory.
3. **Publish**: a pull request for the sealed commit is opened (or an open one for
   that commit reused) and merged with its head pinned to that commit.
4. **Verify**: the sealed commit or the verified result of its squash PR is
   reachable from `origin/<default>`. The local artifacts branch is still at
   the sealed commit.
5. **Shared checkout**: its pending artifact commits are published, then it is
   fast-forwarded to include the project's published commit.
6. The code worktrees are removed as usual.
7. **Archive**: one save switches the artifact, board, coordination archive and
   follow-up paths to the final directory and archives the project.
8. **Tidy**: the artifacts worktree, local branch and remote branch are removed,
   best-effort; anything left is printed as a leftover, already merged.

A failure before step 7 leaves the project `cleaning` with every worktree intact,
and rerunning `baton cleanup` resumes by observation: a merged pull request is not
merged again. A branch that moved after sealing is refused at step 4.


### Force cleanup

Use `baton cleanup [PROJECT] --force` for last-resort local cleanup when ordinary
cleanup cannot finish. It reports discovered blockers and the removal scope,
then always requires interactive confirmation, even when no warnings were found.
Declining or running without an interactive terminal leaves the project in place.
`--force --dry-run` reports the plan and warnings without confirmation or cleanup.
Force cleanup works without assigning a slot, including when abandonment of a
paused project is interrupted. It does not close pull requests.

Force cleanup attempts tip preservation, coordination archival and resource
removal independently. Missing source repositories, broken worktree metadata,
dirty or unmerged code, unarchived notes, failed exports and native-stack problems
become warnings. Dirty/untracked/ignored worktree contents may be discarded after
confirmation. Resources that cannot be safely identified or removed can remain
on disk or in Git; warnings identify those leftovers and preservation failures.
Busy source repositories are skipped instead of waiting for another project's lock.
Shared artifact directories are retained even if coordination archival fails.

The required outcome is to release the project's registry record. If it occupies a
slot, the slot must belong to the framework, be clean on its idle branch, and have
no project links or manifest conflicts. Failure to accomplish that safely remains
an error. Force cleanup does not delete primary checkouts,
other projects' resources or symlink targets. It does not grant permission to
modify a coordinator belonging to another repository.

For a project with an artifacts branch, force cleanup opens and merges no pull
request. It still pushes the preservation commit to the branch, keeps the
artifacts worktree and branch, reports them as leftovers, and archives the project
pointing at the worktree, which takes no new artifacts. The sealed coordination
names the final directory, where the artifacts belong once the user merges the
branch by hand.

Force cleanup is local only and does not close PRs. With pending abandonment it
warns that PR closures may be incomplete and releases local resources instead of
resuming `baton abandon`. Ordinary cleanup continues to resume pending abandonment.


## Abandoning a project

After the retrospective and final handoffs, exit the owner session as for
[regular cleanup](#notes-and-cleanup), then run `baton abandon --selector PROJECT`
from your terminal. Abandonment has no dry run.
Baton inspects local work and discovers every open GitHub PR for recorded branches,
including retired members and exact pre-rename branch names recorded in this
project UUID's coordinator manifests. Naming the first member can also rename its
original root branch; that earlier recorded branch remains in PR discovery. Repository identity is matched for each
historical record: a repository added after a rename does not inherit guessed
old-name branches. Missing required rename history blocks abandonment with restore
guidance. Unsupported remotes are explicitly reported as local cleanup only, and
lookup failures stop the operation. Supported PRs have both their head and base
in the GitHub repository recorded by `origin`; fork-origin PRs targeting a separate
upstream repository are outside this integration.

The summary identifies the project, worktrees, local branches, PR numbers/URLs,
unmerged work and cleanup warnings. `Abandon this project? [y/N]` requires an
interactive terminal and explicit `y` or `yes`; no, empty input and EOF cancel.
After approval Baton closes the listed PRs without comments or remote branch deletion,
then runs ordinary cleanup, which for a project with an artifacts branch publishes
and merges that branch's pull request (the summary says so). Creating a project
in an occupied slot also requires exiting its managed owner first and prompts
before cleaning up the slot's existing project.
Dirty files, ignored notes and unmerged work can require
a second cleanup confirmation; archive refs and coordination safeguards still apply.

PR closures can succeed even if later closure or cleanup fails. Resume with the
exact `baton abandon FULL_UUID` command printed by status. Intent survives partial
closure, worktree removal and coordinator parking. The confirmed historical branch
inventory stays in pending intent, so recovery still checks old PRs after the
coordinator project branch has been deleted. Retries recheck PRs; changed
local scope or new/reopened PRs require a fresh summary and approval. Cleanup without `--force`
cannot bypass pending abandonment. If a recorded `origin` URL changes, restore the
original URL printed by Baton before resuming. Both successful cleanup and abandonment produce ordinary archived projects. GitHub changes and local deletion are separate systems;
Baton rechecks before cleanup but cannot lock remote PR state throughout deletion.

## Follow-up projects

From a coordinator slot, use a closed project's full UUID:

```sh
baton create follow-up --from 0123456789abcdef0123456789abcdef
```

Only archived projects qualify, whether cleaned or abandoned; source ownership is
not required. Ordinary `create NAME --repos ...` remains unchanged, including a
project literally named `follow-up`. Repository inputs and `--from` are exclusive.

Names are automatic: `example` produces `example-followup`; creating from that
closed follow-up produces `example-followup2`, then `example-followup3`. The
lineage survives renaming a follow-up.
A regular project naturally named `example-followup2` starts a separate lineage as
`example-followup2-followup`. Repeating from the same predecessor derives the same
name. Active names and previous names block creation actionably; Baton never skips
a sequence number. Reusing an archived name follows ordinary creation rules and
gets a fresh UUID and artifact directory.

The source repository set includes added repositories and those with all members
retired. Missing or replaced recorded checkouts block creation; current alias
mappings cannot substitute another repository. New worktrees use freshly fetched current defaults and
current configuration, with a new identity, unclaimed owner and fresh blackboard.
Old members, stacks, code branches, archive refs, owners and tasks are not copied.
Occupied-slot replacement uses normal confirmation and cleanup safeguards.

Before activation, Baton generates and locally commits `follow-up.md`. No artifact
remote fetch or push is needed. Applicable local artifact checkout, conflict,
identity and ignore checks run before replacing an occupied slot. Interrupted
creation resumes with the exact `create follow-up --from UUID` command in status,
retaining the reserved identity and refusing unexpected context files or symlinks.

Status JSON exposes `follow_up_from`, `follow_up_path`, `follow_up_root_name` and
`follow_up_number`; human status and ownership claims point to the context file.
Claim stdout remains JSON, with reading guidance on stderr. Read this context when
taking ownership. It links the immediate predecessor's saved plan, optional retro
and coordination overview/history, reporting missing evidence as unavailable.
A predecessor's earlier context is linked for manual backward discovery: C points
to B, and B still points to A. Historical plans, tasks, instructions, paths and
ownership are evidence to reconsider against the new task and current code,
never live authority. Old slots, code worktrees and live boards are not context links.
