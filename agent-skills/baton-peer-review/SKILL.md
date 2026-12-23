---
name: baton-peer-review
description: >-
  Dispatch a plan or branch peer review to a dedicated worker subagent, record
  the run, and relay the outcome.
argument-hint: "[args]"
disable-model-invocation: true
---

# Peer Review

Dispatch one plan or branch review to a fresh worker. For implementation
completion, follow [baton-review-loop](../baton-review-loop/SKILL.md).
Resolve sibling paths from this skill's real location.

## Before dispatch

Read [Worker dispatch](../baton-workflow/references/coordination.md#worker-dispatch)
for model selection and fresh context. List the authorized paths in the
executor's handoff before launch. Owners and standalone agents derive read
scope from the user's request. Workers use the parent's `Authorized read scope`.
Existing authorization needs no new approval.

- Implementation covers the assigned checkout.
- Plan reviewers receive the plan and every active project worktree
  (`entries[].path` from `baton status --json`), or the current checkout
  outside a project. Resolve the exact paths before each dispatch. A grant
  for all active worktrees of this project covers new members. Honor fixed
  path limits. If a membership change causes a preflight refusal, recheck
  scope and redispatch only if covered. Leave running reviews on their
  original roots. If a required path falls outside scope, pause that launch.
  Workers report the gap to their parent. Direct callers inform the user.

Use `report-only` for plans, review-only requests and loop passes. This prevents
worker edits to code and plans. It still runs providers, writes temporary files,
prunes old runs and, for implementation, fetches Git refs. In projects the
dispatcher updates the board and saves the run, which commits and can publish
artifacts. Honor explicit restrictions. Skip recording for no project writes,
skip saving for no publication, and pass `PEER_REVIEW_SKIP_FETCH=1` for no fetch.
For no repository writes, skip both recording and fetch. Stop before dispatch
if even temporary or provider state writes are forbidden.
Catch-up never launches reviews.

## Implementation evidence

In `Evidence`, summarize intent, important constraints or decisions, and
relevant check outcomes or gaps. Aim for at most **2,000 UTF-8 bytes** and
scale it down for an input budget below the 180,000-byte default. Evidence
consumes space for diffs, so trim background and quote only authorized,
redacted excerpts. Use the run record for the reviewed snapshot. Plan review
evidence follows its existing path.

When the loop supplies a `Prior findings file`, pass that file to the
executor separately from the brief. It contains the complete triage history
authorized for this pass. Omit it for standalone reviews and the first loop
pass when there is no prior triage.

## Dispatch

1. Follow [Review-only specialists](../baton-workflow/references/coordination.md#review-only-specialists)
   for report-only work. Reserve `apply-accepted-findings` for authorized
   implementation fixes. Supply the exact scope and, in projects, full worker
   handoff, claim and settlement instructions. Before authorized edits, the
   worker checks the run's head and merge base against the live checkout and
   revalidates affected findings if the snapshot moved.
2. Supply the fields below and the resolved absolute
   [executor](../baton-review-executor/SKILL.md) path. Require a complete read.
   Select authorized excerpts once. Label user requirements and master and
   sibling contracts in `Evidence`. For plan reviews, label any included
   prior triage by source. For implementation, apply the brief and history
   rules above. Report missing context.
3. Await the worker and every process. If `baton review show <run-dir>` still
   reports `running`, have the worker finish waiting. Relay blockers without
   substituting a base or taking over a failed review.
4. In projects, record the outcome and run `baton review save <run-dir>` only
   for an existing finished record, subject to the restrictions above.
   Branch workers may save their own runs.
5. Relay the worker's report and any save outcome. Preserve executor triage
   and inspect raw artifacts only if the report is obviously incomplete.
   For authorized edits, report the reviewed snapshot and the fixes and
   validation that followed.

## Worker inputs

Supply a self-contained prompt with these fields and the resolved executor path:

```text
Kind: <plan|implementation>
Repository: <absolute checkout root>
Plan file: <absolute plan path or default; plan reviews only>
Base ref: <ref or default; implementation only>
Mode: <report-only|apply-accepted-findings>
Focus area: <catalog name or none; implementation only>
Project selector: <project or none>
Reviewers: <configured or CSV override>
Extra review focus: <additional instructions or none>
Evidence: <brief above for implementation; source-labelled criteria, contracts and prior findings for plans>
Prior findings file: <absolute file path, when supplied by the implementation loop>
Authorized read scope: <absolute checkout roots, plus the plan or prior findings file when supplied>
Fetch: <default or skip>
Authorized fixes: <none, or explicit files/scope with full task handoff>

Complete the executor workflow and return one final Markdown report.
Do not spawn additional subagents. Await every launched process.
```
