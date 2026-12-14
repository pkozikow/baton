---
name: baton-plan
description: >-
  Create, validate, refine, or implement scoped project plans with repository
  checks, multi-branch coordination, iterative peer review, and independent implementation QA.
argument-hint: "[args]"
disable-model-invocation: true
---

# Plan

Use this skill only when asked to create, validate, refine or implement a plan, or
validate its implementation.

The workflow has four phases:

1. **Create**: clarify requirements, write or update the plan, validate it with plan reviewers, and commit meaningful plan updates.
2. **Assess plan readiness**: judge whether an existing plan is ready to implement, calling out only issues that would materially block or derail implementation.
3. **Implement**: make the code changes from a ready plan, run focused checks and code review, and commit a candidate.
4. **Validate implementation**: independent workers exercise acceptance and operational risks, report findings to implementers, and recheck fixes.

Bare `/baton-plan validate` always assesses plan readiness, even when implementation
already exists. Only explicit implementation wording, such as
`/baton-plan validate implementation`, selects Phase 4. Phase 4 follows Phase 3 automatically.

Resolve sibling skills and scripts relative to this skill after resolving its symlink. When delegating, supply the resolved absolute `SKILL.md` path and require a complete read. Explicit invocation includes routing or delegation by another skill.

## Plan Scope

If the project uses, or is expected to use, more than one branch in total
(across all participating repositories, e.g. one branch in each of two repos),
read [references/multi-branch.md](references/multi-branch.md) completely before
planning, validation, or implementation. It defines the master
plan, branch subplans, ownership, and separate review cycles.
For single-branch planning, omit the multi-branch reference; framework startup still applies.

## Shared Conventions

- **Project name**: inside the project framework, use `name` from
  `baton status --json` (it exits 3 with empty stdout outside a project).
  Outside the framework, agree on a project name with the user or use the current branch, removing a configured branch prefix only when known.
- Assume the repository is already on the intended branch.
- Use `master_path` and each entry's `subplan_path` from baton status as the durable plan paths. The durable plan is the working plan. Outside the framework, use a user-supplied path or `<artifacts_root>/<project>/plan.md`, taking `artifacts_root` from `baton config show --section paths` (environment overrides are included).
- Commit plans, architecture briefs, subplans and retros with `baton artifacts commit [--selector <project>] -m <message> <path>...`, using absolute paths. Branch workers commit only their own subplan paths; the parent owns the master and architecture brief. Outside the framework, follow the artifact repository's commit instructions.
- In framework projects, read [baton-workflow](../baton-workflow/SKILL.md) and its role-required references. They own identity, paths, artifact safety, board/task handoffs, settlement and lifecycle operations. Branch workers retain the full task protocol; plan reviewers use the review-only scope below.
- Before dispatching, read the complete [Worker dispatch](../baton-workflow/references/coordination.md#worker-dispatch) section, which also applies outside projects without startup or an ownership claim.
- If the plan file already exists, edit it instead of starting from scratch.
- Keep plans brief. Focus on what changes, why, and where; avoid excessive implementation detail.
- Plan proportional validation: acceptance criteria, affected workflows, existing tools,
  test conditions, relevant baselines/regression budgets, required resources/access,
  and branch versus combined coverage. Lifecycle, startup, repeated work, concurrency
  and resource changes need operational criteria. See
  [validation](references/validation.md) when defining execution QA.
- Start from the smallest sufficient solution. Include extra features, metrics, persistence, or rollout complexity only when explicitly required. Before adding a new abstraction, service, persistence, configuration option, or rollout stage, name the current requirement that needs it and check the repository for existing code to reuse. Record this in a line or two, not an alternatives document.
- Assume a single-stage deploy unless the requirements imply otherwise; clarify any need for a more complicated rollout.
- Locate referenced specs from the user or repository guidance and check consistency. Do not edit them unless authorized.

## Phase 1: Create

Ask focused questions only when missing information affects scope or acceptance. Otherwise state useful assumptions and proceed; ask further questions only when new blockers emerge.

Include an issue link when supplied by the user or required by repository guidance. Use the repository's issue-tracking tools only when available and authorized; planning does not require a particular tracker. Preserve any repository-owned plan frontmatter and template.

For engineering changes, use [implementation guidance](references/implementation.md#choose-evidence-before-editing)
to classify the work and plan pre-change evidence. Read the applicable task
sections. Distinguish observations already made from checks due before editing.

When drafting or refining the plan:

- Write or update the durable plan path and, for the project-level plan, its architecture brief.
- Check any referenced spec for conflicts.
- After the initial draft or a large revision, dispatch a plan review worker as described below, with `Reviewers: configured` and the durable plan path.
- Apply its triaged findings as described below.
- Commit after every meaningful plan update. Include any corresponding architecture brief changes in the same commit.
- After the initial version and every meaningful update, give an update proportional to the scope and decisions that need attention.

### Optional design comparison

Use a single design for routine work. When a consequential or ambiguous choice
has credible alternatives and comparison could change the decision, you may
ask two fresh read-only specialists to propose designs independently. Give each
the same constraints, examples, and decision criteria without sharing the other
proposal. Have someone who proposed neither design compare both against those
criteria, including simplicity, failure modes and verification cost. The planner
can evaluate if independent. Otherwise dispatch a fresh evaluator.

Follow [worker dispatch](../baton-workflow/references/coordination.md#worker-dispatch)
and [read-only boundaries](../baton-workflow/references/coordination.md#review-only-specialists).
Supply this complete skill to each worker and limit them to their assigned
analysis. No implementations or recursive planning. Set a deadline. On timeout,
cancel outstanding work and await all workers and processes. If the comparison
cannot finish, report the limitation and use ordinary planning. Record
the choice and decisive trade-off in the plan, asking the user about unresolved
requirements. The normal plan review still applies.

### Architecture brief

Write or update one `architecture.md` in the same directory as the durable
project-level plan and link to it from the plan. In multi-branch projects, the
brief belongs alongside the master. Branch workers report changes that affect
the brief to the parent.

Write for readers who are unfamiliar with the project. Explain what changes and
why, and aim for at most two rendered pages including diagrams. Use fenced
`mermaid` diagrams to show the relevant system components and how data moves
between them. Show services, databases, queues and worker fleets where they
are relevant. Show the affected data model and relationships, and label key
interactions with API endpoints or event contracts. Summarize important request,
response or event semantics in prose or a compact table when needed.

For changes to an existing system, distinguish the current and proposed
architecture and focus on what changes between them. For new systems, show the
proposed design. Describe the system using domain and component names. Keep
code paths, classes, functions and other implementation details in the plan.
Keep the brief aligned with accepted design changes, including after plan review.

### Plan review delegation

Read the complete [baton-peer-review](../baton-peer-review/SKILL.md) and dispatch
through it with `Kind: plan`, the absolute repository and plan paths,
`Reviewers: configured`, relevant requirements/constraints as `Extra review focus`,
authorized read scope and final-report requirements. It owns worker dispatch, the
executor handoff and saving the run.

Use the worker's final triaged report to update the plan; keep raw output and triage in the worker. Do not run the runner or read its raw review artifacts in the main agent unless the worker's report is obviously incomplete. Report failures or partial coverage (N of M reviewers) honestly; do not silently take over a failed worker or run a second triage pass.

### Applying review findings (main agent)

- Consult the user before accepting feedback that adds non-trivial scope, or a simplification that reverses a design decision the user made.
- Apply accepted changes to the plan.
- An accepted significant complexity finding blocks readiness, even when the plan is implementable as written, until the plan is simplified or the user explicitly keeps the complexity and the plan records why.

## Phase 2: Assess plan readiness

If asked to validate an existing plan that you did not create, study it from the perspective of the engineer about to implement it.

Focus on:

- blocking errors
- contradictory steps
- ambiguous requirements or acceptance criteria
- avoidable complexity that a better approach could eliminate

Rules:

- Only issues that materially block or derail implementation determine readiness. Missing validation that materially prevents establishing acceptance is a readiness issue.
- Substantial avoidable complexity, where a concrete simpler approach meets the same requirements, is a blocking issue, not a non-blocking ambiguity.
- If something is unclear but non-blocking, label it as a lower-priority ambiguity.
- If the plan is implementable as written, say so explicitly and list assumptions to carry into implementation.
- Be brief.
- If the result is `Not ready` and the user provides clarifications, update the plan accordingly.

Output format:

1. `Ready` or `Not ready`
2. Blocking issues
3. Non-blocking ambiguities
4. Assumptions to carry into implementation

## Phase 3: Implement

- Confirm the plan is ready enough to implement.
- Sync with the branch's expected PR base (`status --json`; the default branch outside the framework) before starting and after any major milestone. For native stack children, follow the multi-branch reference instead of pulling or merging the default branch.
- Before editing, follow [implementation guidance](references/implementation.md)
  for the applicable tasks, including when working from an older plan. Capture
  the starting evidence, add focused tests and verify each unit as you go.
  Use the [shared assumption check](references/implementation.md#challenge-a-shared-assumption)
  to decide when to pause retries.
- Run formatting, linting, typing, tests and other repository-required checks
  for changed files before review. Fix failures and repeat affected checks.
- Commit the first complete implementation before review. The runner compares
  committed changes against the base. Read
  [baton-review-loop](../baton-review-loop/SKILL.md) completely and follow it to run
  the review loop.
- If any later edit changes the candidate, repeat affected checks, commit it and
  use the remaining review budget. Report any resulting coverage gap. Never
  transfer a clean verdict to a different commit.
- Provide the [candidate evidence](references/validation.md#prepare-and-dispatch)
  for Phase 4. Branch implementers hand it to the parent rather than starting QA.
- Publish a draft PR following the repository's conventions: a subagent creates it for an independent branch (or outside the framework); in projects follow [Publishing PRs](../baton-workflow/references/branches-lifecycle.md#publishing-prs). Include the issue link when available.

## Phase 4: Validate implementation

Read and follow [references/validation.md](references/validation.md) completely.
