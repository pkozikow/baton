---
name: baton-workflow
description: "When started in a Baton slot (p1 through p10) or project coordinator under {{BATON_SLOTS_ROOT}}, read and follow this skill before project work. Also use from anywhere when asked to find, revisit, or ask about a current or past Baton project, or explicitly instructed to work in one."
---

# Baton workflow

Use this skill in configured slots and project coordinators, for finding or revisiting Baton
projects from anywhere, or when explicitly assigned Baton project work. The
installed slot-root description is discovery metadata; `baton status --json`
owns current project identity and paths. Operate only within the user's scope.

The project parent (main agent outside projects) may merge a code PR or
enable auto-merge only when the user explicitly approves that action for that PR.
Approving a plan or asking for implementation or PR creation grants neither.
Use `gh pr merge`, the GitHub PR page, API or GitHub integration for the
approved action. Respect required checks, branch protections and permission
rules across all methods. Never bypass a PR by pushing to its target branch.

Leave artifact PR merges to Baton. When the user has turned on
`dedicated_artifacts_branch`, Baton itself merges the artifacts-repository PRs it
opens (the project artifacts PR during cleanup or abandonment, and shared-checkout
publication PRs) after checking their content. Whole-project cleanup still requires
a user request and follows the [lifecycle handoff](references/branches-lifecycle.md#whole-project-cleanup).

Terms used throughout:

- **Owner:** the session that claimed the project with `baton session claim`.
- **Parent** (dispatcher): the agent that launched a worker or reviewer.
  The **project parent** coordinates the whole project, including single-branch
  work. Only it manages topology and lifecycle and initiates code PR publication.
  Dispatching reviews gives a branch worker no such authority.
- **Coordinator:** the checkout holding project metadata. Take its path from
  `baton status --json`. A slot may point to a separate project coordinator.

## Required reading by role

Read this entrypoint completely, then the sections for your role. Reuse
unchanged instructions still in context. After compaction, reread any
missing required sections. Workers also refresh their task handoff.

- **Read-only catch-up:** only when the user explicitly invokes
  [baton-catch-up](../baton-catch-up/SKILL.md), the existing owner reads
  [session identity](references/startup.md#session-identity-and-authority)
  and [worktree safety](references/startup.md#worktree-and-artifact-safety).
  Its specialists read [read-only handoffs](references/coordination.md#review-only-specialists).
  These instructions replace normal startup and maintenance for this assessment.
  Report pending duties, including member retirement, and defer them until
  regular project work resumes.
- **Discovery or historical questions:** read [Discover or revisit a project](references/startup.md#discover-or-revisit-a-project)
  and [Session identity and authority](references/startup.md#session-identity-and-authority).
  No active project or ownership claim is needed. When the user authorizes new
  work from a past project, read [Create a follow-up](references/startup.md#create-a-follow-up-from-historical-work).
- **Project owner or branch/mutating worker:** read startup's
  [Resolve the project](references/startup.md#resolve-the-project),
  [Session identity and authority](references/startup.md#session-identity-and-authority),
  and [Worktree and artifact safety](references/startup.md#worktree-and-artifact-safety),
  then [coordination](references/coordination.md).
- **Execution validator:** read the same three startup sections, then
  [worker handoff](references/coordination.md#project-worker-handoff) through
  the end of coordination. Follow the full task protocol. Read
  [baton-plan](../baton-plan/SKILL.md) and its
  [validation reference](../baton-plan/references/validation.md) completely.
  Skip planning, publication and multi-branch orchestration procedures.
- **Read-only review specialist:** read [Review-only specialists](references/coordination.md#review-only-specialists)
  and the assigned executor; full project startup and task settlement do not apply.
- **Before setup, creation or rename:** read [setup and creation](references/startup.md#setup-and-creation).
- **Before topology/history changes, code PR publication, retirement, or cleanup:** read
  [branches and lifecycle](references/branches-lifecycle.md). A merged member PR
  triggers this read and the owner's required retirement follow-up without a
  separate cleanup request, subject to the catch-up deferral above. Honor safety
  blockers. This duty does not authorize publication or whole-project cleanup.
- **Before replying to PR feedback or resolving a review thread:** read
  [Replying to PR feedback](references/branches-lifecycle.md#replying-to-pr-feedback).
  Each action requires explicit authorization.

## Task routing

Use [baton-plan](../baton-plan/SKILL.md) for planning, readiness assessment,
implementation and independent execution validation.
After the first full implementation, use [baton-review-loop](../baton-review-loop/SKILL.md);
[baton-peer-review](../baton-peer-review/SKILL.md) is one requested review pass.
Use [baton-retro](../baton-retro/SKILL.md) for retrospectives.
Only this workflow skill supports implicit discovery. Routing or delegation by
another skill counts as explicit invocation except for
[baton-catch-up](../baton-catch-up/SKILL.md) and
[baton-babysit](../baton-babysit/SKILL.md). Both require the user's direct request
in the existing owner session.

Resolve sibling skills and scripts relative to the loaded skill after resolving
its symlink. When delegating, supply the resolved absolute `SKILL.md` path and
require a complete read. Before spawning, read
[Worker dispatch](references/coordination.md#worker-dispatch).
