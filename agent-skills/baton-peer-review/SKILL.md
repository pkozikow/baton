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

For every implementation pass, supply a short, source-labelled `Evidence` brief
with the original intent, non-goals, design decisions, candidate SHA, checks
with outcomes, and limitations. Refresh candidate-specific evidence before
each dispatch, including focused, general and confirmation passes. Label
missing or stale information and proceed with available evidence. A loop pass
uses the loop parent's brief and prior findings. Plan reviews keep the
existing requirements and contracts in `Evidence`.

### Diff comparisons

Before dispatch, resolve and record the base tip, merge base and candidate SHA
using the [runner's base rules](../baton-review-executor/SKILL.md#run-the-review).
From the checkout root, compare the pinned
merge base to the candidate to record changed files, text additions and
deletions, new paths and binary paths. Use these Git diff options from the runner.

```sh
git diff --no-color --no-ext-diff --no-textconv --submodule=short -M --numstat "$from_sha" "$to_sha" --
git diff --no-color --no-ext-diff --no-textconv --submodule=short -M --name-status --diff-filter=AR "$from_sha" "$to_sha" --
```

Count one file per numstat record and list entries with `-` counts separately
as binary. Include added paths and rename destinations as new paths. Keep
Git's quoting for paths. Before applying fixes or crediting a pass, reconcile
the pre-launch figures with `base_sha`, `merge_base` and `head_sha` from the
run record. A fetch may move the base, and reports for different snapshots
need separate comparisons. For authorized executor edits, give the worker the
pre-launch SHAs and tell it to reconcile them with the run record before
editing. Preserve the loop's freshness check.

Repeat after fixes and compare the previous and current candidate SHAs with
the same commands so fix churn is visible alongside net branch growth.
Rebaseline after a rebase or changed merge base. Keep prior figures and label
the break in comparability. Record failed or unavailable comparisons as gaps.
Before proceeding or handing off, explain and reconsider the change if
additions plus deletions reach twice the nonzero initial total, fixes add a
new component, or scope crosses the original intent. Simplify or justify the
change and ask before expanding scope. Use these comparisons as review prompts.

### Finding table

After triage, record one row per underlying issue. Assign IDs F1, F2 and so on
within the branch and invocation. Retain each source pass and priority, the
accepted, rejected or deferred disposition and reason, and the effective
priority used for review credit. For each accepted issue record its state
(open, resolved or reopened), the candidate SHA and the check or code evidence.
Reuse the ID when the same issue recurs. Give a distinct regression its own ID
and link the originating finding or fix. Resolve an accepted issue only with
positive evidence on the candidate. When verification is missing, record it
as pending and treat the issue as open for review credit.

| ID | Issue | Source pass and priority | Disposition and reason | State, candidate and evidence |
| --- | --- | --- | --- | --- |

## Dispatch

1. Follow [Review-only specialists](../baton-workflow/references/coordination.md#review-only-specialists)
   for report-only work. Reserve `apply-accepted-findings` for authorized
   implementation fixes. Supply the exact scope and, in projects, full worker
   handoff, claim and settlement instructions.
2. Supply the fields below and the resolved absolute
   [executor](../baton-review-executor/SKILL.md) path. Require a complete read.
   Select authorized excerpts once. In `Evidence`, label user requirements,
   master and sibling contracts, and prior triage by source so reviewers can
   distinguish acceptance criteria from history. Apply the implementation
   evidence requirements above for implementation passes. Report missing
   context.
3. Await the worker and every process. If `baton review show <run-dir>` still
   reports `running`, have the worker finish waiting. Relay blockers without
   substituting a base or taking over a failed review.
4. In projects, record the outcome and run `baton review save <run-dir>` only
   for an existing finished record, subject to the restrictions above.
   Branch workers may save their own runs. For a standalone implementation
   pass, the dispatcher owns the finding table and snapshot comparisons in
   the existing board note and final report. Outside a project, include them
   in the report only. When the executor made authorized edits, distinguish
   the reviewed commit and any changed candidate. Verify fixes against the
   committed candidate and mark uncommitted changes as pending a candidate
   SHA. During a loop, the parent owns IDs and batch records. Relay the
   worker's report and save outcome, including failures. Preserve executor
   triage and inspect raw review artifacts only if the report is obviously
   incomplete.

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
Evidence: <source-labelled criteria, contracts and prior findings or none>
Authorized read scope: <absolute checkout roots, plus the plan for plan reviews>
Fetch: <default or skip>
Authorized fixes: <none, or explicit files/scope with full task handoff>

Complete the executor workflow and return one final Markdown report.
Do not spawn additional subagents. Await every launched process.
```
