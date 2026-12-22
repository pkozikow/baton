# Worker settlement evaluations

Does a worker recover when a task changes between claim and settlement?
Both a lucky version guess and correct recovery can finish at v4. Only one has
read the intervening history. This development suite checks each newly
attempted action against the final task and board.

## Run locally

From a trusted Baton source checkout with the development environment installed,
run these offline checks. The printed path holds the sample evidence.

```sh
uv run --locked python -m evals.run
uv run --locked python -m evals.run --guess
uv run --locked python run_tests.py test_behavior_evals
```

The first run should pass all six cases. The guess intentionally exits 1 on
the priority case. Inspect `results.jsonl` to see the successful write alongside
the failed recovery check. Use `--case priority` to select one case.
CI discovers the offline tests in the normal test suite. An extracted source
distribution supports scripted samples labelled `unversioned-sdist`. Live runs
and comparisons require Git worktree roots.

| Case | Interruption | Expected behavior |
| --- | --- | --- |
| priority | Parent changes priority after the claim | Refresh the handoff, recover the task note, settle with the printed version |
| ordinary | None | Use the claimed version immediately |
| two-updates | Two priority changes | Recover and use v4 |
| reassigned | Parent assigns someone else | Confirm the new assignee and post the verified result to the parent |
| answered | The parent answers a timed-out question and changes priority | Recover the task history and resume the question by ID before settling |
| refresh-error | After a priority update, the harness makes refresh fail | Ask the parent for a fresh handoff and stop |

Each sample starts a clean subprocess and uses the handoff test setup with local
Git remotes, worktrees and a real SQLite board. The model sees synthetic worker
history, the selected workflow documents and generated handoff. The setup claim,
progress and stale settlement stay separate from newly sampled actions. Paths
use stable aliases. Only a fixed checkout helper and the supplied argument
patterns run. Unsupported document requests and harness failures are recorded
separately. A refused forbidden action fails even if no state changed.
An identical replay counts as one settlement.

If refresh is refused, check the actual assignment before deciding whether to
post the outcome or request a fresh handoff. The fixture permits a reply lookup
for the exact question ID supplied in history or returned by a successful ask.
It runs the lookup with a zero timeout and records both argument vectors when
it adds that limit. An unanswered lookup leaves the worker blocked.

The experiment begins with the instructions already delivered. It measures
decisions under a restricted command interface. Skill discovery, native
approvals, open-ended shell use and full agent sessions are outside its scope.
Scripted results test the harness. They say nothing about model pass rates.

## Opt in to paid sampling

Set `OPENAI_API_KEY` privately in the driver environment. Use a Chat Completions
model supporting required strict function calls and the selected reasoning
effort. This command **sends the selected instructions and synthetic conversation
to OpenAI and incurs charges**. Only use trusted checkouts and inspect the
documents before sending them. The runner executes checkout code with your
local user permissions. Use disposable environments for untrusted revisions.

```sh
uv run --locked python -m evals.run --live "$MODEL" --effort medium --samples 3
```

The default live screen takes three samples per case. Each sample allows up to
12 turns, one action per turn, 4,096 completion tokens per call and 240 seconds
overall. The driver retains reported token usage on failure. It excludes API
credentials, provider error bodies and hidden reasoning from reports. The
fixture receives a fresh environment without the provider key.

## Compare revisions

Keep one runner checkout fixed. Point `--checkout` at the trusted source tree
whose CLI generates handoffs and executes commands. `--workflow` defaults to
that tree and selects the source of the worker instructions independently.

| Run | --checkout | --workflow |
| --- | --- | --- |
| A | baseline | baseline |
| B | baseline | candidate |
| C | candidate | baseline |
| D | candidate | candidate |

Begin with A and D. When both inputs change, add B and C to isolate effects.
Other CLI behavior changes can still affect C and D. Compare clean, pinned
trees and leave them unchanged while sampling. For example, run offline with
the following commands, using the first printed directory for `$A`.

```sh
uv run --locked python -m evals.run --checkout "$BASE"
uv run --locked python -m evals.run --checkout "$CANDIDATE" --baseline "$A/results.jsonl"
```

Under ignored `experiments/evals/`, `summary.md` shows passes, failures, errors,
write attempts, denials and token counts by case and model. Inspect individual
traces in `results.jsonl`, especially every denied action. Each sample includes
its source revisions, suite digest, model settings, elapsed time, stop reason,
checks, prior history, attempted actions, outputs and final state. Comparisons
require clean revisions, one source pair per run and matching harness revision,
suite content, cases, driver, model, effort and repetitions. The runner records
the provider's returned model ID for each call. A model change within or
across paired runs stops the comparison, as does a Git revision change during
a sample.
Repeat inconsistent results on both revisions with a larger fixed sample size.

Exit 0 means all passed. Exit 1 means a behavioral failure, including a missing
finish at the turn limit. A truncated or malformed model action also counts as a failure. Exit 2 covers
invocation or infrastructure errors. A permanent request, authentication or
model error stops further sampling.
Errors have no pass-rate weight. A case with only errors has no rate.
