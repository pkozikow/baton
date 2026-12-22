---
name: baton-plan
description: >-
  Create, validate, refine, or implement scoped project plans with repository
  checks, multi-branch coordination, iterative peer review, and independent implementation QA.
argument-hint: "[args]"
disable-model-invocation: true
---

# Plan

Run only the requested phases. Bare `/baton-plan validate` checks plan readiness
even after implementation. `/baton-plan validate implementation` selects Phase 4.
Phase 4 also follows Phase 3 automatically.

Resolve siblings from this skill's real path. When delegating, supply the
resolved absolute `SKILL.md` path and require a complete read. Routing or
delegation by another skill counts as explicit invocation.

## Scope

- Use `baton status --json`. In a project, read the complete
  [workflow](../baton-workflow/SKILL.md) and the references for your role.
  Take `name`, `master_path`, `subplan_path` and worktrees from status.
  Follow [artifact safety](../baton-workflow/references/startup.md#worktree-and-artifact-safety)
  before using or editing existing files, including linked Docs.
- Only exit 3 outside a project permits standalone work. Use the supplied
  plan path or `<artifacts_root>/<project>/plan.md` from
  `baton config show --section paths`. Agree on a name or use the branch,
  removing only a known prefix. Follow the artifact repository's commit rules.
- **Assigned execution validators** go directly to [Phase 4](#phase-4-validate-implementation)
  after startup, including in multi-branch projects.
- For more than one existing or planned branch across all repositories, read
  [multi-branch coordination](references/multi-branch.md) completely before
  planning, assessing readiness, implementing or coordinating QA.
- Before dispatching, read [Worker dispatch](../baton-workflow/references/coordination.md#worker-dispatch)
  completely, including outside projects.

## Phase 1: Create

Read [planning](references/planning.md) completely for drafting, refinement,
the project architecture brief, plan review and applying findings.

## Phase 2: Assess plan readiness

Assess the plan as the engineer about to implement it. Report briefly in this order.

1. `Ready` or `Not ready`.
2. Material blockers, including contradictions, ambiguous requirements,
   missing acceptance coverage or substantial avoidable complexity with a
   concrete simpler solution. Explicitly say if the plan is implementable
   despite a complexity blocker.
3. Non-blocking ambiguities.
4. Assumptions to carry into implementation.

Update a blocked plan when the user clarifies it. Follow Phase 1 for revisions.

## Phase 3: Implement

- Confirm the plan is ready enough to implement.
- Confirm the assigned branch. Sync with its expected PR base before starting
  and after major milestones. Use the default branch outside projects. For
  native stacks, follow the [stack procedure](references/multi-branch.md#stack-children-and-repo-workflows).
- Before editing, follow the applicable parts of
  [implementation guidance](references/implementation.md) to reuse or collect
  pre-change evidence and verify changes in small units.
- Make the required code changes and add focused tests for new behavior.
- Use code comments very rarely. Comment only to explain an important,
  lasting reason that a reader cannot infer from the code itself. Never refer
  to the plan or its details, such as gates or step numbers, in code comments.
- Run individual tests relevant to changed code while iterating.
- Run all repo-required checks for changed files, including linting, typing, and tests, and fix failures.
- Commit the first full implementation before review so the runner sees the
  patch.
- After the first full implementation, read
  [baton-review-loop](../baton-review-loop/SKILL.md) completely and follow it to run
  the review loop.
- Run a final format/lint check and fix failures.
- Commit the candidate. Apply the
  [post-loop materiality rule](../baton-review-loop/SKILL.md#handle-changes-after-the-loop)
  to changes since the reviewed snapshot. Hand off exact SHAs, prerequisite
  and artifact versions, baseline observations, checks run, known issues and
  unresolved material questions.
- Branch implementers stop at handoff and settle any assigned task.
  For authorized implementation work, the project parent (main agent outside
  projects) handles draft [PR publication](../baton-workflow/references/branches-lifecycle.md#publishing-prs)
  and starts independent QA.

## Phase 4: Validate implementation

Read and follow [validation](references/validation.md) completely. Assigned
validators execute only their handoff. The parent dispatches validators,
coordinates fixes and decides readiness.
