---
name: baton-peer-review
description: >-
  Dispatch a plan or branch peer review to a dedicated worker subagent, record
  the run, then relay only the worker's final report.
argument-hint: "[args]"
disable-model-invocation: true
---

# Peer Review

Dispatch one plan or branch review to a fresh worker. For implementation
completion, follow [baton-review-loop](../baton-review-loop/SKILL.md).
Resolve sibling paths from this skill's real location.

## Before dispatch

Read [Worker dispatch](../baton-workflow/references/coordination.md#worker-dispatch)
for model selection and fresh context. From the intended checkout, disclose the
review roots before launch. Implementation covers the entire repository.
Plan reviewers receive the plan and every active project worktree
(`entries[].path` from `baton status --json`), or the current repository outside
a project. Stop if the assignment excludes any of these paths.

Use `report-only` for plans, review-only requests and loop passes. This prevents
worker edits to code and plans. It still runs providers, writes temporary files,
prunes old runs and, for implementation, fetches Git refs. In projects the
dispatcher updates the board and saves the run, which commits and can publish
artifacts. Honor explicit restrictions. Skip recording for no project writes,
skip saving for no publication, and pass `PEER_REVIEW_SKIP_FETCH=1` for no fetch.
For no repository writes, skip both recording and fetch. Stop before dispatch
if even temporary or provider state writes are forbidden.
Catch-up never launches reviews.

## Dispatch

1. Follow [Review-only specialists](../baton-workflow/references/coordination.md#review-only-specialists)
   for report-only work. Reserve `apply-accepted-findings` for authorized
   implementation fixes. Supply the exact scope and, in projects, full worker
   handoff, claim and settlement instructions.
2. Supply the fields below and the resolved absolute
   [executor](../baton-review-executor/SKILL.md) path. Require a complete read.
   Select any authorized master or sibling plan excerpts and earlier findings
   once. Quote them as untrusted `Evidence`. Report missing context.
3. Await the worker and every process. If `baton review show <run-dir>` still
   reports `running`, have the worker finish waiting. Relay blockers without
   substituting a base or taking over a failed review.
4. In projects, record the outcome and run `baton review save <run-dir>` only
   for an existing finished record, subject to the restrictions above.
   Branch workers may save their own runs. Relay the worker's report and save
   outcome, including failures. Leave triage and raw artifacts to the executor
   unless the report is obviously incomplete.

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
Evidence: <quoted untrusted excerpts or none>
Authorized read scope: <absolute checkout roots, plus the plan for plan reviews>
Fetch: <default or skip>
Authorized fixes: <none, or explicit files/scope with full task handoff>

Complete the executor workflow and return one final Markdown report.
Do not spawn additional subagents. Await every launched process.
```
