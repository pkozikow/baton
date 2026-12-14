# Implement by task

## Choose evidence before editing

Read the applicable task sections and the shared assumption check. Classify
mixed changes by what each part must prove. In planning, name the observable
result, smallest useful check and needed access. Distinguish observed results
from checks still due. A small mechanical change may need only a consistency check.

Collect each applicable pre-change baseline once before editing. Reuse planning
evidence when relevant conditions still hold despite SHA drift. Record the
starting revision, steps, inputs and observations. If the check is blocked or
disproportionate, explain the gap and use the closest authorized substitute.
Flag a missing required criterion before changing the affected behavior.

## Work in verified units

Verify each small unit before building on it. Investigate unexpected results
while the change is small. Keep useful regression tests and run required checks
on the combined result.

### Bug fix

Reproduce through the affected interface and confirm the check fails for the
reported reason. Trace the first divergence and test a competing cause. After
the fix, replay the reproduction and a neighboring case. For intermittent bugs,
compare conditions and frequency.

### Feature

Name the caller, observable contract and key boundary or failure case. Check
existing behavior that must survive. Start with an acceptance example on a new
path, then verify it through the real interface and cover remaining boundaries.

### Refactor

Run representative cases that capture behavior to preserve, including errors
and side effects. Add characterization where coverage is missing. Replay the
same cases after moving logic and investigate differences before accepting them.

### Performance

Choose a workload, metric, correctness check and target. Measure the original
path repeatedly and locate the bottleneck. Compare equivalent work under
[matched conditions](validation.md#exercise-acceptance-and-investigate-anomalies).
Report before and after values and variation. Treat changes within noise as
inconclusive.

## Challenge a shared assumption

After two fixes based on the same assumption fail the same check, compare that
assumption with a plausible alternative. Run the smallest authorized check that
distinguishes their predictions. Update the diagnosis and pass failed attempts,
observations and any unresolved gap to the next worker.
