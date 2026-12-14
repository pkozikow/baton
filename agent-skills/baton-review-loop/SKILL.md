---
name: baton-review-loop
description: >-
  Run configured focused peer reviews followed by a bounded general review loop,
  apply accepted findings, and report the outcome of each enabled phase.
argument-hint: "[review-loop overrides]"
disable-model-invocation: true
---

# Review Loop

Resolve sibling skills relative to this skill's resolved path. Supply workers the
complete skill at its absolute path. Before dispatching, read
[Worker dispatch](../baton-workflow/references/coordination.md#worker-dispatch) and
[Review-only specialists](../baton-workflow/references/coordination.md#review-only-specialists).
The parent owns fixes and durable outcomes. Diff review is separate from
[independent execution QA](../baton-plan/references/validation.md).

## Resolve the Review Schedule

Run `baton status --json` then `baton config show --selector <project>`. Use global
`baton config show` only when status exits 3. Propagate other errors before dispatch.
Use the effective `review_loop` settings:

- `focused_reviews` lists exact, case-sensitive catalog names in order, including
  duplicates. The default is performance, complexity, security. Empty skips.
- `general_rounds` caps general rounds, including any confirmation. The default
  is ten. Zero skips the entire general phase.

Project settings inherit omitted fields and replace the focused list. Explicit
invocation overrides apply for this run only. Validate named focuses against
`review_focus_catalog`. Report the schedule. If both phases are skipped, launch
nothing and report zero coverage. Read the complete
[baton-peer-review](../baton-peer-review/SKILL.md) to dispatch each pass. One
dispatcher pass can run multiple providers but counts once against the schedule.

## Run the Configured Phases

Stop on an unresolved required dependency, approval or scope decision, or at the
user's request. Dry-run review workers are read-only.

1. Use the requested base or `Base ref: default`. The runner resolves the expected
   PR base in a project or the repository default outside one. Stop on an
   unreliable base or [`needs_rebase`](../baton-workflow/references/startup.md#resolve-the-project).
   Use only the expected base and keep the checkout free of interfering changes.
2. Dispatch one dry-run pass per focus with `Focus area: <name>` and
   `Project selector: <project or none>`, even with an explicit base. Pass the
   name only. The runtime injects catalog text once. Explicit `Extra review focus`
   is additive. Focused passes may run in parallel. Wait for all workers and
   their processes, then check any [material disputes](#reproduce-a-disputed-finding).
   Fix accepted P0–P2 findings within scope before general review. Apply P3 fixes
   when warranted. Run affected checks and commit fixes.
3. Run general passes sequentially within budget. Each is a fresh dry-run with
   `Focus area: none` and no focused model override. Starting with the second
   round, include earlier rejected or deferred findings, their one-line reasons,
   and "Already triaged. Re-raise only with new evidence." in `Extra review focus`.
   Check material disputes and apply accepted fixes as above. A current,
   completed pass is clean with no accepted P0–P2 findings and at least two
   completed reviews, or one if only one reviewer is configured. Decide for
   the reviewed snapshot before applying fixes. Fixes neither confer clean
   credit nor invalidate an already clean pass on that snapshot.
4. Stop on a clean round, exhausted budget, a required external blocker, or the
   user's request. If another round would repeat the same coverage failure
   (such as `auth`, `missing_cli`, `startup_denied` or a recurring error), finish
   applicable fixes and report who failed and why. Do not add confirmation
   rounds for skipped or exhausted phases.

Before applying a pass's fixes or crediting it as clean, compare current HEAD and
the merge base recomputed from HEAD and the expected reliable base with the run's
`head_sha` and `merge_base`. An advancing base tip matters only if it changes the
merge base. If patch generation is genuinely suspect, verify the saved patch
and merge base against the recorded `base_sha` and `head_sha` using available
evidence. If the
snapshot differs or the inputs remain unreliable, revalidate findings against
the current candidate. Withhold clean credit for that pass.

The dispatcher saves each project run with `baton review save`. Report phase
counts and limits, reviewer coverage (N of M) and failures, triage, fixes, checks
and the reason for stopping. Await all workers and processes before returning.

## Reproduce a disputed finding

For a material factual disagreement that could change triage, the parent checks
the evidence directly first. Ordinary rejections need no escalation. If a
bounded authorized check could settle an important question, the parent may
assign at most one [read-only specialist](../baton-workflow/references/coordination.md#review-only-specialists)
for the entire loop. Give them the reviewed snapshot, competing predictions,
scope and time limit. Verify probes are safe and authorized. Use a control
where useful. Keep secrets out, never run untrusted commands, and forbid edits
or recursive review. Await the specialist and their processes before editing.
Preserve the pass's triage. Record the parent's disposition with reasons and
use it for fixes and clean credit. Hand meaningful uncertainty to applicable
QA. An inconclusive probe alone does not block a clean round or add passes.
Actual material findings still count. A probe adds no reviewer or QA coverage.

## Handle changes after the loop

For formatting, non-behavioral P3 fixes and unchanged-patch rebases with no
behavioral impact, run affected checks and label the unreviewed delta. Preserve
the review result on its original snapshot without treating the delta alone as
a coverage gap. Apply the same materiality check to other head or merge-base
changes. Only behavior-affecting changes, including QA fixes, can warrant a
general confirmation pass. This includes a behavior-changing P3 fix after an
otherwise clean round. If warranted, use at most one confirmation total from
the remaining configured budget using the general-pass rules. Never restart
focused review or recurse. If
zero, exhausted, or already used, report the material delta and any review gap.
