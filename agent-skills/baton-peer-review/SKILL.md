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
with the original intent, non-goals, design decisions, candidate SHA, merge
base, check outcomes and limitations. Refresh candidate-specific evidence
before each dispatch, including focused, general and confirmation passes.
Label missing or stale information and proceed with available evidence.
Use authorized excerpts and redact sensitive check outcomes and finding
evidence before dispatch or recording. Keep the brief and excerpts within
the review input budget and the local CLI argument limit for `--evidence`.
Prioritize candidate checks and relevant findings and report material
omissions as evidence gaps. Quote reported issue text in `Evidence` and
refer to it by ID in `Extra review focus`. The standalone dispatcher owns
the brief and records its pass's comparisons and finding table. In a loop
the parent owns these and reconciles each batch once. Plan reviews keep the
existing requirements and contracts in `Evidence`.

### Diff comparisons

Before dispatch, resolve and record the base tip, merge base and candidate SHA
using the [runner's base rules](../baton-review-executor/SKILL.md#run-the-review).
From the checkout root, compare the pinned merge base to the candidate to
record changed files, text additions and deletions, new paths and binary
paths. Use these Git diff options from the runner.

```sh
git diff --no-color --no-ext-diff --no-textconv --submodule=short -M --numstat "$from_sha" "$to_sha" --
git diff --no-color --no-ext-diff --no-textconv --submodule=short -M --name-status --diff-filter=AR "$from_sha" "$to_sha" --
```

Count one file per numstat record and list entries with `-` counts separately
as binary. Include added paths and rename destinations as new paths. Keep
Git's quoting for paths. Before applying fixes or crediting a pass, reconcile
the pre-launch figures with `base_sha`, `merge_base` and `head_sha` from the
run record. A fetch may move the base, and reports for different snapshots
need separate comparisons. Reuse totals and check outcomes for unchanged
snapshots and check inputs. If the run's head or merge base differs from the
brief, report the stale evidence, refresh it for any next pass and
withhold clean credit. For authorized executor edits, pass the pre-launch
SHAs in `Authorized fixes`. Require the worker to compare the run's head
and merge base with both the brief and the live checkout. Revalidate affected
findings against the current candidate before making edits.

Repeat after fixes and compare the previous and current candidate SHAs with
the same commands so fix churn is visible alongside net branch growth.
Use the first total after a rebase or changed merge base as the new baseline.
Keep prior figures and label the break in comparability. Flag gaps from
failed comparisons or changes in Git attributes that affect text and binary
classification.
Before proceeding or handing off, explain and reconsider the change if the
branch's merge-base-to-candidate text additions plus deletions reach twice
the nonzero initial total for that baseline, fixes add a component, or scope
crosses the original intent. Simplify or justify the change and ask before
expanding scope. Use these comparisons as review prompts.

### Finding table

Label the table by branch and invocation. After triage, assign IDs F1, F2
and so on, one row per underlying issue. Keep each source pass and priority,
the accepted, rejected or deferred disposition and a short reason. Use the
most severe accepted priority for review credit unless an evidence-backed
reassessment changes it. Reuse the ID for the same issue. Give a distinct
regression its own ID and link the originating finding or fix. Record
accepted issues as open, resolved or reopened with the candidate SHA and
check or code evidence. Resolve an issue only with positive evidence on
that candidate. Otherwise keep it open pending verification.

| ID and related fix | Issue | Source pass and priority | Effective priority | Disposition and reason | Candidate, state and evidence |
| --- | --- | --- | --- | --- | --- |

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
   Branch workers may save their own runs.
5. Relay the worker's report and any save outcome. Preserve executor triage
   and inspect raw artifacts only if the report is obviously incomplete.
   For a standalone implementation review, retain the brief, comparisons
   and finding table with the run ID in the report and authorized board
   note. If the executor made authorized edits, distinguish the reviewed
   commit from the changed candidate. Verify fixes against the committed
   candidate and leave uncommitted changes pending a candidate SHA.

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
Evidence: <brief above for implementation; source-labelled criteria, contracts and prior findings as applicable>
Authorized read scope: <absolute checkout roots, plus the plan for plan reviews>
Fetch: <default or skip>
Authorized fixes: <none, or explicit files/scope with full task handoff>

Complete the executor workflow and return one final Markdown report.
Do not spawn additional subagents. Await every launched process.
```
