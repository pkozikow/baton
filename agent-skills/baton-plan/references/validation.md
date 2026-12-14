# Validate implementation

Use after a committed candidate or an explicit implementation-validation request.
Independent execution QA is separate from plan readiness and diff review.
Scale it to actual risks.

## Prepare and dispatch

The parent assigns fresh workers distinct from implementers. Branch implementers
hand off candidates to the parent. Outside projects the implementing main agent
coordinates. Report incomplete coverage if independent QA is unavailable.
In projects use the full [worker/task protocol](../../baton-workflow/references/coordination.md).
Validators may run authorized tests and services and write scoped artifacts.
Source edits, ownership, branch switches, history changes, publication and
cleanup stay outside validator scope.

Provide explicit Phase 4 scope, the resolved planning skill and this reference
to read completely, repository instructions and plans. Include the task and
participants, registered worktree and base, candidate and prerequisite revisions,
criteria, environment, authorized resources and commands, report path and runtime
recipients. Pass relevant baseline evidence, checks, failed attempts, review
findings and gaps.

Freeze the registered worktree at the assigned candidate during QA. Record HEAD
and modified/untracked paths at entry and exit. Stop on unexplained differences.
Use alternate workspaces only with explicit revision and environment binding.
The parent owns combined coverage, and implementers wait for workers and their
processes before editing. Stop owned services and report residue without
automatically cleaning it. Respect production, credential and paid-run limits.

## Exercise acceptance and investigate anomalies

Inspect the relevant implementation and use existing tools first. Add a small
harness only for uncovered criteria. Exercise the candidate independently using
the recorded baseline when comparison conditions still hold. Collect a fresh
baseline only if required or materially incomparable, in a separate authorized
environment that leaves the candidate frozen. Report any unavailable comparison.

Check relevant lifecycle, concurrency and resource risks. For performance,
match load, concurrency, cache and resource conditions. Compare correctness and
cost for equivalent useful work, recording failures separately. Project budgets
define regressions. Timeouts bound liveness. Serial smoke tests cannot rule out
load bugs. Report workload substitutes and limits.

Investigate material anomalies, including slow failures and aborted work. Explain
the suspected cause and what the checks rule out. After two fixes based on the
same assumption fail the same check, [challenge it](implementation.md#challenge-a-shared-assumption)
and share the results or limits with the implementer and parent.

## Report, fix and revalidate

Report sanitized steps, revisions, conditions, expected and observed results,
criterion verdicts, severity, owner, evidence and gaps. Send the report and
reproduction steps directly to the implementer and parent. Missing evidence
cannot establish a pass.

The parent records triage and dispatches fix tasks explicitly, carrying forward
earlier attempts. Implementers commit source fixes and repeat affected checks.
Use the [post-loop materiality rule](../../baton-review-loop/SKILL.md#handle-changes-after-the-loop)
for any further review, including QA fixes. After the fix task succeeds,
recheck the fixed commit or the same commit with updated external inputs and
record what changed.

Required coverage and material failures govern readiness separately from task
settlement. Drafts can identify pending validation. Report blocked checks
without weakening criteria or repeatedly running identical blocked checks.

## Reuse after a rebase or unrelated change

After initial independent QA, carry forward passing evidence for unaffected
behavior by default. Link the earlier run and label reused results. Revision
churn alone needs no validator redispatch or full comparison against the new
base. Independently rerun failed, missing, materially affected or meaningfully uncertain
checks and any required fresh checks. A shared decoder change warrants rerunning
parser checks even with an empty parser diff.

## Artifacts

Use `validation/` beside `master_path` (or the existing plan outside a project).
Never write to coordinators. Assign scoped paths for reusable harnesses and
sanitized reports. Put raw logs, caches and transient output in private temporary
storage and exclude secrets.

The parent links and commits scoped reports following
[artifact safety](../../baton-workflow/references/startup.md#worktree-and-artifact-safety)
or the artifact repository's rules outside projects.
