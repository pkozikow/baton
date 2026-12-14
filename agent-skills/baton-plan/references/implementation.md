# Implement by task

## Choose evidence before editing

Classify each part by what must be proved. A feature that also moves existing
logic needs both new examples and a check that preserved behavior stays stable.
For a small documentation or mechanical edit, a rendered example or a focused
consistency check may suffice.

During planning, name the observable outcome, the smallest check that can
distinguish success from failure, and any inputs or access it needs. Use existing
fixtures and tools first. Capture available observations within planning scope.
Leave checks needing edits or additional execution authority explicitly pending.

Before changing the affected code, run the applicable check below against the
actual starting state. Reuse planning observations when you verify after sync
that the revision, local state, check, inputs and environment still match.
Record the revision, relevant local differences, command or steps, inputs and
observed result alongside the expected result. A short note in the existing plan
or handoff usually suffices. Keep sensitive data and raw logs out.

If the check is unsafe, unavailable or disproportionate, explain why and use the
closest authorized substitute. Say what remains unproved. If no available check
can establish a required criterion, flag the blocker before proceeding with that
part. Never infer an earlier result from a passing check after the change.

## Work in verified units

Choose a small step with an observable result. Run its check before building on
it. Investigate an unexpected result while the change is still small. Keep useful
regression tests and run the repository's required checks on the combined result.

### Bug fix

Reproduce the symptom through the affected interface. Where practical, first run
a regression test and confirm it fails for the reported reason. A setup error
doesn't count. Trace the first point where actual behavior diverges from the
contract, and use a contrasting case to distinguish plausible causes. Fix the
cause, rerun the same reproduction and check the neighboring case that should
still work. For intermittent failures, record the conditions and frequency
before and after. A single quiet run is weak evidence.

### Feature

Describe the caller, inputs, observable outputs or state transitions, and an
important boundary or failure case. Exercise existing behavior that must survive
the change. For a wholly new path, start with an acceptance example. Implement
the smallest usable path through the real interface and check the example, then
add and verify the remaining cases, including compatibility with existing callers.

### Refactor

Identify observable behavior to preserve, including errors and side effects.
Run existing coverage first. Fill gaps with a passing characterization test,
snapshot or paired comparison on representative inputs. Move one responsibility
at a time and replay the same cases. Investigate differences before updating
expectations. Separate any intentional behavior change and verify it as such.

### Performance

Choose a user-relevant metric, workload, correctness check and target or
regression budget. Measure the original path repeatedly under the
[matched conditions](validation.md#exercise-acceptance-and-investigate-anomalies)
planned for comparison. Locate the limiting step with a trace or counters. Change
one factor and repeat the workload. Report the before and after values, variation
and trade-offs. Check that both versions complete equivalent useful work. Treat
a difference within measurement noise as inconclusive.

## Challenge a shared assumption

When two attempted fixes fail the same check and rely on the same assumption,
pause before another fix. Name that assumption and a plausible alternative.
Predict a different observation for each and run the smallest authorized check
that distinguishes them. For example, if two longer timeouts still fail, check
whether the operation ever starts before adjusting another deadline.

Record the observation and revise the diagnosis or check accordingly. If the
probe is blocked or inconclusive, report what would distinguish the explanations
and leave the issue open. Carry failed attempts across handoffs so the next
worker can pick up the investigation.
