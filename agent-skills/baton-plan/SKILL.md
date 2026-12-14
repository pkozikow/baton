---
name: baton-plan
description: >-
  Create, validate, refine, or implement scoped project plans with repository
  checks, multi-branch coordination, iterative peer review, and independent implementation QA.
argument-hint: "[args]"
disable-model-invocation: true
---

# Plan

Use when asked to create, validate, refine or implement a plan, or validate its
implementation. Bare `/baton-plan validate` always assesses plan readiness.
`/baton-plan validate implementation` selects independent execution QA (Phase 4).
Phase 4 follows Phase 3 automatically.

Resolve sibling skills and scripts relative to this skill's resolved path.
Supply delegated workers the complete skill at its absolute path. Invocation
includes routing or delegation by another skill.

## Plan Scope

For more than one branch across all repositories, read
[the multi-branch reference](references/multi-branch.md) completely before work.
It defines master and branch plans, ownership and review gates. Single-branch
projects use the framework startup below.

## Shared Conventions

- In projects use `name`, `master_path` and each `subplan_path` from
  `baton status --json`. Outside a project (exit 3), agree on a name or use the
  current branch with its known prefix removed. Use the supplied plan path or
  `<artifacts_root>/<project>/plan.md`, resolving the root with
  `baton config show --section paths`. Edit an existing plan in place.
- Follow [baton-workflow](../baton-workflow/SKILL.md) and its role-required
  references for identity, worktrees, coordination and lifecycle. Read
  [Worker dispatch](../baton-workflow/references/coordination.md#worker-dispatch)
  before delegating, including outside projects.
- Commit durable plans and related briefs with
  `baton artifacts commit [--selector <project>] -m <message> <path>...` using
  absolute paths. Branch workers commit only their subplan. The parent owns the
  master and architecture brief. Outside projects follow artifact repository rules.
- Keep scope, intent and acceptance criteria brief. Start with the smallest
  sufficient design. Name the requirement and look for existing code before
  adding abstractions, configuration, infrastructure or rollout stages. Assume
  one deployment stage unless requirements imply more. Check referenced specs
  for conflicts and edit them only with authorization.
- Plan checks proportional to risk using existing tools, relevant baselines,
  workloads and access. Include operational criteria for lifecycle, startup,
  repeated work, concurrency or resource changes. Consider branch and combined
  coverage. See [execution QA](references/validation.md).

## Phase 1: Create

Ask only about material scope or acceptance gaps. State reasonable assumptions
and proceed otherwise. Use supplied or required issue links and preserve plan
templates. For engineering changes, read the applicable parts of
[implementation guidance](references/implementation.md#choose-evidence-before-editing)
and plan the pre-change evidence.

Write the plan and project architecture brief. After the initial draft and large
revisions, run plan review as below. Apply accepted findings. Commit meaningful
updates with corresponding architecture edits and share a brief progress update.

### Optional design comparison

Only on user request, compare two independently drafted designs at most once per
plan. Give each proposer the same constraints and criteria. Have someone who
proposed neither evaluate both, using the planner if independent. Follow
[read-only specialist rules](../baton-workflow/references/coordination.md#review-only-specialists).
Set a deadline and await workers and processes. Keep the work to analysis
without recursive planning. If incomplete, report the limitation and continue
ordinary planning. Record the decisive trade-off. Normal plan review still applies.

### Architecture brief

Write and link `architecture.md` beside the project plan (the master for multiple
branches). Aim for two rendered pages including fenced Mermaid diagrams. Explain what
changes and why for readers unfamiliar with the project. Show relevant
components, state, data flow and contracts, including meaningful request,
response and event behavior. Distinguish current and proposed designs as needed.
Keep implementation paths and symbols in the plan. Branch workers report changes
to the parent, who keeps the brief aligned with plan decisions.

### Plan review delegation

Read the complete [baton-peer-review](../baton-peer-review/SKILL.md). Dispatch
with `Kind: plan`, absolute repository and plan paths, `Reviewers: configured`,
requirements as `Extra review focus`, authorized reads and report requirements.
The dispatcher saves the run. Use its triaged report and report failures or
partial coverage (N of M). Do not take over a failed review. Leave raw output
and triage to the worker unless its report is obviously incomplete.

### Applying review findings (main agent)

Consult the user before adding nontrivial scope or reversing their design
decision. An accepted significant complexity finding blocks readiness until the
plan is simplified or the user explicitly retains the complexity and the plan
records why.

## Phase 2: Assess plan readiness

Look for errors, contradictions, material ambiguity, missing validation and
avoidable complexity that would derail implementation. Substantial avoidable
complexity blocks readiness. Treat smaller questions as non-blocking. Give a brief `Ready` or `Not ready` verdict, blockers,
non-blocking ambiguities and assumptions to carry forward. If clarification
resolves blockers, update the plan.

## Phase 3: Implement

- Confirm readiness. Sync with the expected PR base from `baton status --json`
  (repository default outside projects) before work and after major milestones.
  For native children, follow the multi-branch workflow.
- Before editing, follow only the applicable parts of
  [implementation guidance](references/implementation.md), including when the
  plan predates this guidance. Verify small units and add focused regression tests.
- Run repository-required checks and commit the first complete implementation
  so the runner sees the patch. Read
  [baton-review-loop](../baton-review-loop/SKILL.md) completely and run the
  configured review.
- Run final format and lint checks, fix failures, rerun affected checks and
  commit the candidate. Apply the review loop's
  [post-loop rules](../baton-review-loop/SKILL.md#handle-changes-after-the-loop)
  to any delta, including changes made during final checks or after review.
- Provide the [candidate evidence](references/validation.md#prepare-and-dispatch)
  for Phase 4. Branch implementers hand it to the parent.
- Publish a draft PR per repository conventions and
  [publication rules](../baton-workflow/references/branches-lifecycle.md#publishing-prs).
  Use a PR subagent for independent branches. Include the issue link if available.

## Phase 4: Validate implementation

Read and follow [references/validation.md](references/validation.md) completely.
