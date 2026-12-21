# Create or refine a plan

Edit an existing plan in place, respecting its template and frontmatter.
Keep it brief. Explain what changes, why and where. Check referenced specs
without editing them unless authorized. Include supplied or required issue
links. Use a tracker only when available and authorized.

Ask about gaps affecting scope or acceptance. Otherwise state assumptions
and proceed. Start from the smallest sufficient solution and assume a
single-stage deploy. Include extra features, metrics, persistence or rollout
stages only when explicitly required. Before adding any abstraction, service,
persistence, configuration option or rollout stage, check for reuse and name
the requirement in a line or two.

Plan proportional [validation](validation.md). Cover acceptance criteria,
affected workflows, tools, test conditions, access, baselines, regression
budgets and branch versus combined coverage. Include operational criteria
for lifecycle, startup, repeated work, concurrency and resource changes.
Use [task-specific checks](implementation.md#choose-evidence-before-editing)
to distinguish observed baselines from evidence still needed.

Write the durable plan and, for a project-level plan, its architecture brief.
After an initial draft or large revision, follow the review procedure below.
Commit each meaningful update with related brief changes and tell the user
what changed and which decisions need attention.

## Design comparison on request

Only on user request, compare two independently drafted designs at most once
per plan. Give the proposers the same constraints and criteria. Have someone
who proposed neither design evaluate both, using the planner if independent.
Follow the [read-only specialist rules](../../baton-workflow/references/coordination.md#review-only-specialists).
Limit the work to analysis without recursive planning. Set a deadline and
await all workers and processes. If incomplete, report the limitation and
continue ordinary planning. Record the decisive trade-off and carry the chosen
design through normal plan review.

## Architecture brief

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

## Plan review delegation

Read the complete [baton-peer-review](../../baton-peer-review/SKILL.md) and dispatch
through it with `Kind: plan`, the absolute repository and plan paths,
`Reviewers: configured`, the authorized repository roots, review instructions and
final-report requirements. Supply requirements and contracts as `Evidence`
for reviewers to judge the plan against. Use the parent's `Authorized read
scope` for a subplan review. The dispatcher checks the roots, hands off to
the executor and records the outcome.

Use the worker's final triage. Report reviewer failures, partial coverage and
plan truncation. Check omitted sections for unassessed acceptance criteria
before declaring readiness. Only inspect raw artifacts for an obviously
incomplete report. Never silently take over a failed worker or repeat triage.

## Apply findings

Consult the user before adding non-trivial scope or reversing a design
decision they made. Apply accepted changes to the plan. Significant avoidable
complexity blocks readiness until simplified or explicitly retained by the
user with the reason recorded in the plan.
