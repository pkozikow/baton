---
name: baton-workflow
description: "When started in a Baton slot (p1 through p10) or project coordinator under {{BATON_SLOTS_ROOT}}, read and follow this skill before project work. Also use from anywhere when asked to find, revisit, or ask about a current or past Baton project, or explicitly instructed to work in one."
---

# Baton workflow

Use this skill in configured slots and project coordinators, for finding or revisiting Baton
projects from anywhere, or when explicitly assigned Baton project work. The
installed slot-root description is discovery metadata; `baton status --json`
owns current project identity and paths. Operate only within the user's scope.

Never merge a PR or enable auto-merge without explicit user approval of that
merge action. Implementing or approving a plan that calls for a merge does not
grant merge approval. The one exception: when the user has turned on
`dedicated_artifacts_branch`, Baton itself merges the artifacts-repository PRs it
opens (the project artifacts PR during cleanup or abandonment, and shared-checkout
publication PRs) after checking their content. Whole-project cleanup still requires
a user request and follows the [lifecycle handoff](references/branches-lifecycle.md#whole-project-cleanup).
Agents never run `gh pr merge` themselves, for those PRs or any other.

Terms used throughout:

- **Owner:** the session that claimed the project with `baton session claim`.
- **Parent** (dispatcher): the agent that launched a worker or reviewer.
  Topology, publication and lifecycle authority belongs only to the parent of
  the branch workers, never to a branch worker dispatching its own reviews.
- **Coordinator:** the checkout holding project metadata. Take its path from
  `baton status --json`. A slot may point to a separate project coordinator.

## Required reading by role

Read this entrypoint completely, then the sections for your role. Do not reload
unchanged sections already read during this task.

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
- **Project owner or branch/mutating worker (including execution validators):** read startup's
  [Resolve the project](references/startup.md#resolve-the-project),
  [Session identity and authority](references/startup.md#session-identity-and-authority),
  and [Worktree and artifact safety](references/startup.md#worktree-and-artifact-safety),
  then [coordination](references/coordination.md).
- **Read-only review specialist:** read [Review-only specialists](references/coordination.md#review-only-specialists)
  and the assigned executor; full project startup and task settlement do not apply.
- **Before topology/history changes, publication, retirement, or cleanup:** read
  [branches and lifecycle](references/branches-lifecycle.md). A merged member PR
  triggers this read and the owner's required retirement follow-up without a
  separate cleanup request, subject to the catch-up deferral above. Honor safety
  blockers. This duty does not authorize publication or whole-project cleanup.

Execution validators also read the complete [validation reference](../baton-plan/references/validation.md).

## Task routing

Use [baton-plan](../baton-plan/SKILL.md) for planning, readiness assessment,
implementation and independent execution validation.
For projects with more than one branch in total, also read its
[multi-branch reference](../baton-plan/references/multi-branch.md).
After the first full implementation, use [baton-review-loop](../baton-review-loop/SKILL.md);
[baton-peer-review](../baton-peer-review/SKILL.md) is one requested review pass.
Use [baton-retro](../baton-retro/SKILL.md) for retrospectives.
Only this workflow skill supports implicit discovery. Routing or delegation by
another skill counts as explicit invocation except for starting a catch-up,
which requires the user's explicit request.

Resolve sibling skills and scripts relative to the loaded skill after resolving
its symlink. When delegating, supply the resolved absolute `SKILL.md` path and
require a complete read. Before spawning, read
[Worker dispatch](references/coordination.md#worker-dispatch).
