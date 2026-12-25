# Branches, publication, and lifecycle

This reference owns branch operations and publication. For multi-branch planning,
read the [plan reference](../../baton-plan/references/multi-branch.md), which owns
plan layout, branch assignments and separate review gates. Read unchanged required
references once per task; links back here do not require repeated reads.

`branch prune`, `abandon`, `create` into an occupied slot, and any retirement or
cleanup that reports warnings require confirmation in an interactive terminal.
Agents run the command with `--dry-run` where available, then give the user the
exact command to run.


## Worktree setup

When a repository has an approved `baton.toml`, `create`, `add` and `branch add`
can run its setup and verification scripts after registration. Never grant or
renew setup trust without explicit user authorization for that repository
and those scripts. A request to create a worktree grants no such permission.
If setup fails after registration, check `baton status --json` and report the
failure. Use the printed `baton setup run` command for an authorized retry in
the existing worktree. Use `baton setup verify REPO [--member NAME]` to run a
declared check alone.

## Member retirement

During a read-only [catch-up](../../baton-catch-up/SKILL.md), report pending
retirement and defer this procedure until regular project work resumes.

Whenever a member's PR is merged, the parent agent must run
`baton branch cleanup <repo> <member>` as the normal follow-up, without waiting
for a separate cleanup request or project
closure. The readiness, integration and safety requirements below still apply.
If checks block cleanup, report the blocker and keep it pending until resolved;
do not automatically override checks or discard work just because the PR merged.

Use `baton branch cleanup <repo> <member>` to retire one integrated or abandoned member,
or `baton branch prune [<repo>]` to preview and confirm all eligible members;
both accept `--dry-run` and `--selector`. Only the parent performs retirement,
after affected workers/reviews have returned and services have stopped. Archive
needed ignored notes before removing their checkout, following
[Archive Repository Notes](../../baton-retro/SKILL.md#archive-repository-notes)
and its [artifact commit](../../baton-retro/SKILL.md#verify-commit-and-report) step. Retirement leaves the slot,
plans and blackboard active; status JSON always includes `retired_entries`, and
`status --all` adds them to text output. Do not hand work to retired paths or reuse their member names. When a
native predecessor is retired, use normal `gh stack rebase`, not `--no-trunk`.
If a group's native top is retired, start a new independent member/group instead
of attempting to extend it from an earlier member. Resume pending retirement
using the exact command printed by `status`; whole-project cleanup stays separate.

When the user explicitly asks to abandon one member, preview
`baton branch abandon <repo> <member> --dry-run` first. Running it without
`--dry-run` automatically closes open PRs from that branch in the same repository
and archives the local tip, even if unpublished. The project stays active.

For cleanup and prune, a closed, unmerged PR is evidence only when its head matches the exact
local tip. Any open PR for the branch blocks cleanup and prune. Preserve and report new
local commits rather than treating an older closed PR as abandonment of that work.
Abandoned native stack members retire only as a whole group through `branch prune`
once every live member is eligible; do not remove one member from native tracking
or mark it merged to bypass that requirement. The project remains active.

## Stack readiness and operations

Use native `gh stack` for dependent PRs; never stack branches manually.
Project membership is separate from PR topology: a single repository may have
standalone PRs and several native stacks in one project. Use
`baton branch init <repo> <first-member>` to name the first checkout without
native tracking. `baton branch add <repo> <name>` always starts from the
freshly fetched default branch, even if invoked from a stack checkout; its PR
must target that default. Add `--after <member>` only to explicitly extend that
member through native stacking; it must be the stack top, or an independent
branch with real changes that becomes a new native stack root.
The manifest's `stack_root` per entry and `stacks` inventory identify actual
groups; do not infer dependencies from branch prefixes.
Use `baton status` to inspect expected PR bases and group membership.
Use `baton stack status <repo> --member <name>` to inspect a specific group. Implement and commit the first real change in the first worktree
before adding a child; never leave an empty project branch beneath the real
PRs. The first PR must target the repo default (`main`/`master`), and later PRs
target their native predecessor. Empty commits do not satisfy the layer guard.
Run native `gh stack rebase`, `sync`, `push`, and `submit` from a member
checkout of the same native stack group, never from the coordinator or another
group's worktree; keep affected worktrees idle during history rewrites. If you
add a branch directly through `gh stack`, restore the initiating worktree's
registered branch and use `baton branch register <repo> <member> --after <predecessor>` before
cleanup. Do not use native `sync --prune`: project cleanup owns branch deletion.

Only the project's parent (never a branch worker) runs `baton add|branch|rename`
and native `gh stack rebase|sync|push|submit`, or prepares whole-project cleanup
and abandonment. Workers may run `baton stack status`. A worker that needs a
topology change or a rebase (including a review stopped by `needs_rebase`) posts the
request on the blackboard, sends the parent a direct runtime message when
supported, then stops and returns it in its final report. The board wakes no
one, and the parent waits for the worker to return before rewriting history.
The parent rewrites a stack's history only after the workers in its checkouts
have returned, including all reviews and other launched processes. A first
real commit makes a predecessor eligible for a child; by default, wait until
the interfaces and code the child consumes are stable, tested, and committed.
The predecessor's worker hands off that readiness checkpoint, the parent runs
`branch add --after`, then the child's implementation worker starts in the new
worktree. Child planning can proceed earlier using planned names and paths,
even if the predecessor needs a rebase:
commit the planned subplan from the coordinator with the planned handoff's
command, never from the predecessor's inspection worktree. After creating the
child, the parent issues a new `--member` handoff for the implementation task.
The old refresh command is only for planning before registration.
Name known first members with `branch init` before writing the master
worktree table, subplans, or spawning workers; never while agents work in that
checkout, because it moves the worktree. When a single-branch project grows,
wait for or stop the active worker first and give any replacement the new path.

## Publishing PRs

Publish draft PRs only within authorized implementation work. Use the PR state
alone to indicate draft status so the description stays accurate when the PR
is marked ready for review. If execution validation is pending, label it clearly.
Merge readiness requires applicable independent validation evidence, with
material failures and required coverage gaps resolved.

Follow explicit repository conventions. When available, sample a few recent
merged PR titles from the same repository for style. Prefer a title that names
an observable outcome supported by the change, even when title history is
unavailable. Include the issue link when available. Give each PR, including
each stack member, its own problem, solution and verification relative to its
base. Replace plan shorthand such as “passed Gate 2” with the behavior
checked and the result. Leave out internal review terminology and process
details that do not help readers assess the change.

Before creating or editing a PR or [replying to PR feedback](#replying-to-pr-feedback),
check the outgoing title, body, quotes and attachments. Remove credentials
and secrets. Redact private links, internal material and personal or customer
data the intended readers are not authorized to access. Before uploading or
linking an attachment, inspect its contents and verify its sharing settings.
Omit an attachment if you cannot check either. Recheck the outgoing material
after redacting or omitting anything. If a specific exposure risk persists,
stop that write and describe the risk without repeating the sensitive material.
Keep that material out of the handoff.

Only the project parent dispatches PR creation. For each independent branch,
it assigns a PR subagent the committed candidate and entry's `pr_base`.
Outside Baton projects, the main agent dispatches the PR subagent using the
agreed base. Give every PR subagent this reference and require it to follow
this publication section and check the exact outgoing content before
creating or editing the PR. When publishing an independent PR includes a
branch push, apply the same privacy check to the branch name and the full
messages of the commits being pushed. Branch implementers end at candidate
handoff.

For native stacks, the parent publishes the group from a member checkout.
After rebasing any child with `needs_rebase`, identify the members that
`gh stack submit --auto` will push or whose PRs it can create or update.
In each affected member's own checkout, verify its base and head and inspect
the branch name and full commit messages in `base_ref..HEAD`. Apply the same
privacy check to any PR template available in the submission checkout. Use
the [stack history rules](#stack-readiness-and-operations) if sanitizing
commit text requires a rewrite. Recheck any changed inputs before submission.

For each affected member, run the repository's pre-push checks in its own
checkout against its final base and head, including repository-required
note/archive guards. Repeat affected checks if the base or head changes.
Once the input and pre-push checks pass, `gh stack submit --auto` pushes the
branches and opens draft PRs on the right bases. Read back each actual draft's
title and body against the writing and privacy guidance above. For any draft
that needs changes, check the revised text before editing. Verify the final
text before reporting publication complete.

A PR subagent may only set stack PR titles and descriptions with `gh pr edit`.
Give it the entry's `pr_base` and prohibit repo ship/PR workflows, rebases,
merges, pushes and `gh pr create`. Never run a repo's own PR/ship workflow
on a stack child.

## Replying to PR feedback

Verify the feedback against the code and available test evidence. Lead the reply
with the conclusion, followed by the concrete code, commit or test result that
supports it. Include attribution only when supplied by the user or repository
instructions. Check the final reply, including quotes and attachments, against
the same privacy rules as a PR description.

With explicit authorization to reply, post once to the intended review thread.
Read back the reply using its returned ID when available and verify the exact
content and intended thread ID. If delivery is uncertain, inspect that thread
for a new reply attributable to this attempt. If verification fails, stop and
report the gap without retrying. Resolve the thread only after matching
read-back and separate explicit authorization to resolve it.

## Whole-project cleanup

On the user's request to close a project, run `baton retro [--selector <project>]` and await the retrospective session completely (a fork or a fresh session). It reads the complete sibling [baton-retro skill](../../baton-retro/SKILL.md), writes `retro.md`, and archives relevant repository notes. The retro agent owns the final artifact and decides whether to delegate sections; it never claims ownership. For an unowned project or work outside the framework, read that skill completely and invoke it directly rather than inventing an owner session. Collect final handoffs and stop or join all workers, reviews, and services before handing off cleanup. Never return with a launched review pending.

`baton session start` and `baton session resume` keep the owner lease until the
session exits. For a stable-coordinator project, destructive cleanup (including
`--force`) and abandonment cannot run while that lease is held. The owner can
preview ordinary cleanup with `baton cleanup --selector <project> --dry-run`.
Report any blockers or warnings and give the user the exact command to run,
using `baton cleanup --selector <full-project-uuid>` or, for authorized
abandonment, `baton abandon --selector <full-project-uuid>`. Ask the user to exit
the owner agent, wait for `baton session start` or `baton session resume` to
return, and run the command from the terminal. Do not try to bypass the lease.
Abandonment has no dry run and shows its own confirmation summary. If cleanup or
abandonment is already pending, hand off the exact command printed by `baton status`.
Member retirement remains a separate, immediate follow-up.

Cleanup seals a verified archive (`board.sqlite`, `overview.md`, `history.md`,
`manifest.json`) under project `coordination/` before deleting worktrees. Archive
failure blocks cleanup; repair and resume without editing or thawing sealed state.
Sealing does not complete unfinished tasks.

For a project with an `artifacts_branch` in status, cleanup also opens and merges
the artifacts PR for that branch, pinned to the sealed commit, then archives the
project in the shared checkout and removes the artifacts worktree and branch.
Abandonment and replacing a slot's project do the same. Never merge that PR
yourself. Cleanup refuses before sealing when the branch touches files outside
the project directory, the artifacts worktree has uncommitted files, a PR for
it was closed unmerged, `gh`
is unavailable, or the shared checkout cannot take the merge; report the blocker
to the user. A failure after sealing leaves every worktree in place; resume with
`baton cleanup`, which does not merge again. Report printed leftovers. Force
cleanup merges nothing and keeps the artifacts worktree and branch for the user
to merge by hand.

`baton cleanup [PROJECT] --force` is last-resort local slot release. It reports
blockers and always asks for interactive confirmation; `--force --dry-run` only
previews. Preservation/removal failures become warnings when the coordinator can
still be safely reset and the active slot record released. Unsafe or unremovable
resources can remain; report every leftover and preservation gap. Keep primary
checkouts, other projects and symlink targets protected. Force cleanup never
closes PRs, including pending abandonment PRs. Use it only within the user's
explicitly authorized cleanup scope, and preserve needed evidence first when
possible.

Cleanup deletes ignored files in code worktrees and flags configured note files
(default `notes/` and `thoughts/`) not archived under the project. An explicit
`BATON_NOTE_DIRS` overrides that list. Include every participating repository's
note directories.


For authorized abandonment, follow the same handoff. The user reviews the
state and PR summary and confirms in a terminal. Baton closes all supported open
project PRs (including retired branches), then invokes ordinary cleanup.
Warnings may need a second confirmation. It never deletes remote branches. Lookup or close failures
leave resumable intent and existing worktrees; cleanup failures can leave partial
local progress after PRs have closed. Resume with status's exact `baton abandon`
command, including after coordinator parking. Changed local scope and newly
opened/reopened PRs require renewed confirmation. Cleanup without `--force` must resume pending intent; do not use another
topology command to bypass it. Explicit force cleanup instead reports incomplete
PR closures and releases only the local slot. Completed abandonment is ordinary
archival and can be the source of an explicitly authorized follow-up project.
