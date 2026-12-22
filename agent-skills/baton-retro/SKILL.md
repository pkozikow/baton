---
name: baton-retro
description: >-
  Conduct an evidence-based project retrospective, writing or updating retro.md
  with framework, local environment, and per-repository lessons, and archive
  relevant repository notes before cleanup.
argument-hint: "[project-name | UUID | plan-path]"
disable-model-invocation: true
---

# Project Retrospective

Resolve sibling skills and scripts relative to this skill after resolving its symlink. When delegating, supply the resolved absolute `SKILL.md` path and require a complete read. Explicit invocation includes routing or delegation by another skill.

## Establish Scope

Never claim or replace the owner, change repository code or topology, run
cleanup, or direct implementation workers. Recommend follow-up work instead.
A fork inherits owner history without ownership. A fresh session has no owner
history. Both follow the same access rules below.

- **When `baton retro` launches this skill**, use the full UUID in the prompt. Interactive
  runs verify the UUID, owner and artifact path against
  `baton retro show --selector <full-uuid> --json` before writing. Unattended
  runs use the supplied `identity.json` and never run framework metadata commands.
- **When invoked directly**, resolve an explicit name or UUID with
  `baton retro show --selector PROJECT --json` first. Pin the returned `uuid`,
  `owner`, `artifacts_path`, `retro_path` and `archived` flag. Use a supplied plan
  path or project directory directly. Only when no target was supplied, use
  `baton status --json` for the current UUID and `master_path`. Outside a project
  (exit 3), use an explicit path or a known non-Baton project's
  `<artifacts_root>/<project>/plan.md` from `baton config show --section paths`.
  Ask if ambiguous. Never fall back to the current project when a target fails.
  Report missing identity fields without guessing.

Stop on identity disagreement. Use the full UUID for subsequent selectors.
Active interactive runs use `baton status --selector <full-uuid> --json` for
current worktrees and bases, read the live board and archive relevant notes.
Archived runs use the frozen manifest and saved evidence. Never inspect a reused
slot or worktree, run status on it, or recreate the project. Report gaps.

An **unattended invocation** runs in a private temporary workspace holding
`identity.json` and copies of the saved evidence (plans, notes and the board's
Markdown export). Limit file reads to this workspace. Never create or modify
files, run artifact commits or use commands the prompt rules out. Baton verifies
the UUID, publishes the draft without overwriting an existing file and commits it.
Include the full project UUID in Outcome. Record uncertainties without asking for
input.

For unattended invocations only, print the complete draft exactly once between these standalone marker lines:

```text
BATON_RETRO_DRAFT_BEGIN
<complete retrospective Markdown>
BATON_RETRO_DRAFT_END
```

Do not repeat the markers in explanations or print multiple drafts. The framework
recovers the draft from this output; report any refused tool call outside the
marker block and continue to respect the supplied boundary.

## Gather Evidence and Choose the Work Split

Read the supplied coordination `overview.md` and complete `history.md`
first. Use their recorded snapshot sequence, frozen project context and task
assignments/dependencies to identify unresolved work and cancelled blockers. Only
`done` satisfies prerequisites; sealing an archive does not complete tasks. An
active on-demand export may precede the final closure snapshot; report each
sequence honestly without requiring a new retro for every later post. Archived
analysis uses saved Markdown even when the database is unavailable; never open,
create a database or inspect a reused slot to fill missing evidence.

Read the complete master plan, branch subplans (`branches/**/plan.md`), and any
existing `retro.md`. Read saved `validation/` summaries and relevant harness usage
instructions; separate measured acceptance evidence from code-review outcomes.
Report unavailable raw output honestly. For an active interactive framework project, read the board
using `baton blackboard read --json --selector <project>` and the recorded
generation. Never commit the live blackboard.

Use inherited owner context (forks only) alongside relevant commits, diffs, test/CI results,
review findings, and recorded user corrections or debugging attempts. Cover
every participating repository and relevant branch, including retired members.
In active interactive runs, inspect other refs with Git without switching
worktrees. If status reports `base_reliable: false`, report `base_error` and
continue only evidence gathering that does not depend on that base. State evidence gaps, such as worker conversations absent
from the owner's history, rather than treating silence as success.

Decide whether to analyze the project yourself or delegate sections to
subagents based on its size, repository count, and amount of independent
investigation. The delegation details are yours to choose, subject to existing
project coordination instructions. Keep section assignments analytical; you
own the final `retro.md`, reconcile overlapping causes and conflicting findings,
and await all delegated work before finalizing it. Separate owner-session forks
are not required for each section.

## Write the Retrospective

Create or update the selected `<project-dir>/retro.md` (in unattended mode, print the draft instead):

```markdown
# Retrospective: <project>

## Outcome

## Project Framework and Local Environment

## Repository: <repo-name>

## Recommended Follow-ups
```

Use one repository section per participating repository. Aim for roughly 1,000
words for a typical project; scale with the number of repositories and useful
evidence rather than enforcing a rigid cap.

- **Outcome:** Include the project UUID, original owner provider/session ID,
  and retro date. Briefly state what was delivered, what remains unfinished,
  and material departures from the plan. Do not restate the plan.
- **Framework and local environment:** Assess project/branch/worktree lifecycle,
  agent coordination and handoffs, blackboard use, review orchestration, local
  services and databases, dependencies, permissions, credentials setup, tooling,
  repeated manual steps, and avoidable user intervention where evidence warrants.
- **Each repository:** Assess mistaken assumptions, missed existing helpers,
  architecture surprises, implementation rework, debugging and review churn,
  fixtures, tests and CI, validation gaps, and missing or misleading instructions
  or documentation.
- **Follow-ups:** Consolidate a short prioritized table with `Priority`,
  `Target`, `Proposed change`, and `Expected benefit`. Targets should identify
  the relevant repository, script, skill, instructions, or workflow. These are
  recommendations, not permission to implement them.

For each material finding, supply a concrete example or evidence reference,
its impact, the observed cause or clearly labeled suspected cause, and a
specific improvement. Do not invent durations or savings. Classify a finding
where its improvement belongs: missing repository setup docs belong in that
repository; a broken shared launcher belongs in framework/environment.
Cross-reference shared incidents instead of duplicating them.

Assess validation quality against readiness claims: representative workloads,
regression budgets, unresolved or dismissed slow/error/cancel/timeout anomalies,
and whether fixes were revalidated at recorded revisions. For custom harness
capabilities, recommend upstreaming only when reusable beyond the project or
repeatedly filling a native-tool gap; identify the target repository/tool, concrete
capability, evidence and expected benefit. Keep one-off glue local. Recommendations
do not authorize product edits.

Include effective practices worth repeating. Favor consequential incidents and
recurring causes over chronological command logs; routine debugging is not
automatically a process failure. Do not fabricate issues to fill sections, and
say when the available evidence supports no material finding or no change.
Reconcile an existing retro with new evidence, preserving useful observations
and removing duplication. Do not include secrets, credentials, or sensitive
customer data in any artifact, including archived notes.

## Archive Repository Notes

For active interactive invocations, before cleanup removes ignored worktree files, archive relevant repository notes. Archived or unattended invocations use existing archived evidence and skip this collection step. Use `note_directories` from `baton status <selector> --json` as the authoritative configured note directories. Outside the framework, use `BATON_NOTE_DIRS` (path-separated relative directories, default `notes` and `thoughts`) and repository-specific guidance. Obtain all worktree paths from that status.

1. Collect note directories from all participating `entries[]`, plus `retired_entries[]` whose worktrees still exist. Include the primary checkout when relevant, resolving it through Git's common directory. Deduplicate resolved paths. Outside the framework, use the repository directory and its primary checkout when available.
2. Inspect all files, including ignored and untracked files. Select files cited
   by the plan/work, matching the project or issue, or materially informing its
   research, decisions, implementation, or debugging. Exclude unrelated
   research, indexes, and temporary files. Never copy sensitive content or
   expose a sensitive path.
3. Copy relevant files into `<project-dir>/<note-dir>/`, preserving paths relative
   to the source note directory and their modification times (`cp -p`). When
   sources or an existing archive conflict at one path, keep the newest by
   preserved source mtime and report the conflict; if recency is unknowable (an
   archive copy's checkout time is not content recency), keep the existing
   archive and report the conflict. Verify copies
   match their sources. Never move, delete or modify source notes, or remove
   older archived files merely because they are not selected now.
4. For deliberately excluded ignored notes, including private notes and
   losing versions, use the standard skip record. No separate digest
   classification is needed. Never skip a note that still needs preservation.
   If the path reveals sensitive data, a rule forbids the metadata, or the
   file is itself a short secret such as a PIN, omit the record.

   For each permitted skip in a registered worktree, append one JSON array per line to
   `<project-dir>/archive-skipped.txt`. Use the exact `repo` and `branch`
   from that status entry, checkout-relative path and lowercase SHA-256
   hex digest of the reviewed bytes, in that order. For example, generate
   the line in Python with
   `json.dumps([repo, branch, relative, hashlib.sha256(reviewed_bytes).hexdigest()])`.
   Keep previous records. A bare path, another checkout or changed contents
   require a fresh review. Never record unsafe paths.
5. If a registered worktree has an ignored note that can neither be archived
   nor skipped, report the affected checkout without sharing private details.
   Ask the user to secure the note outside the worktree before removing the
   original. Continue archiving other notes.

Do not create an empty archive directory when nothing is relevant. Report
missing retired worktrees or other evidence that could not be inspected.

## Verify, Commit, and Report

Confirm `retro.md` is nonempty, findings are evidence-based, each repository is
covered, and follow-ups agree with the analysis. Recheck archived copies against
selected source files and ensure skipped ignored notes are accounted for.

For an interactive framework project (active or archived), revalidate its UUID
with `baton retro show --selector <full-uuid> --json` and commit only `retro.md`,
archived notes, and `archive-skipped.txt`, using absolute paths:

```sh
baton artifacts commit --selector <full-uuid> -m "Write project retrospective" <paths>...
```

For active projects run this before cleanup; do not invoke cleanup yourself.
Unattended invocations leave publication and commits to the framework. Outside the framework,
follow the artifact repository's worktree and commit rules. Never stage the board or
unrelated changes. Report whether the artifact commit was published, remained
local after a network failure, or was blocked. Do not rebase, merge, or reset
the shared checkout to resolve divergence. With `dedicated_artifacts_branch` on,
an archived project's commit is published through a PR that Baton merges itself;
a failed publication stays local for the next commit to retry, and you never
merge that PR. An active project with an `artifacts_branch` commits on that branch.

Report the retro path, whether it was created or updated, archival/conflict
outcomes, evidence limitations, and the most useful follow-up recommendations.
