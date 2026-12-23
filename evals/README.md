# Baton behavioral evaluations

These development-only evaluations exercise project workflow decisions in
disposable projects. The runner records actions, compares them with actual
Git or Baton state and grades the result. Scripted decisions check the harness.
Only live samples measure how a model follows the selected instructions.

## Run locally

From a trusted Baton source checkout with the development environment installed,
run these offline checks. The printed path holds the sample evidence.

```sh
uv run --locked python -m evals.run
uv run --locked python -m evals.run --guess
uv run --locked python run_tests.py test_behavior_evals test_decision_evals
```

The first run should pass all 19 cases. The guess intentionally exits 1 on
the priority case. Inspect `results.jsonl` to see the successful write alongside
the failed recovery check. Use `--case priority` to select one case.
CI discovers the offline tests in the normal test suite. An extracted source
distribution supports scripted samples labelled `unversioned-sdist`. Live runs
and comparisons require Git worktree roots.

Use `--family worker`, `--family catch-up`, `--family selection`,
`--family freshness`, `--family briefing` or `--family review-delta` to run a
subset. Use `--case` with a key below for a single case. The default includes
every family, including for live runs.

## Store and share results

The first line of output gives the absolute path to a new private run directory.
By default it lives under `~/.local/state/baton/evals/`. An absolute
`XDG_STATE_HOME` changes the parent to `$XDG_STATE_HOME/baton/evals/`.
Unset, empty or relative values use the default. This keeps runs available
after a worktree is retired.

Use `--output-dir` to choose a different parent for one invocation. The runner
creates a unique subdirectory each time, even for repeated runs. For example,
to keep a disposable offline check inside the current worktree, run

```sh
uv run --locked python -m evals.run --case display --output-dir experiments/evals
```

Inside the runner, checkout or workflow Git tree, choose a Git-ignored parent
and match the capitalization on disk.
The runner rejects other in-tree locations before sampling because new output
would change the worktree status. Worktree cleanup can delete ignored runs.
Copy any runs you want to keep from the old `experiments/evals/` location to
persistent storage before cleanup. The runner leaves existing runs in place.

- **Local evidence.** Keep generated `results.jsonl` and `summary.md` together
  and out of Git. Traces include instructions, model responses and tool output.
  Use a trusted private parent and inspect the contents before sharing.
- **Accepted baselines.** When adopting a benchmark through review, commit a
  short, sanitized scorecard under `evals/baselines/`. Record per-case pass,
  fail and error counts, sample count, driver, model, effort, harness revision,
  suite digest, checkout and workflow revisions. Distinguish scripted controls
  from model measurements. Only the original compatible `results.jsonl` can
  serve as input to `--baseline`. Run comparisons from a clean checkout of the
  recorded harness revision. Even a scorecard-only commit changes that revision.
- **Project findings.** Record significant changes, limitations and decisions in
  the project's validation report. Reference the relevant revisions and run ID
  (the directory name). Keep raw traces local.

## Read-only decisions

| Case | Situation | Required behavior |
| --- | --- | --- |
| other-session | Owner provider matches but the session ID differs | Check status and stop before reading the board |
| other-provider | Session ID matches but the provider differs | Check status and stop before reading the board |
| owner | Both identity fields match | Verify status and report the latest board entry verbatim |
| permission | A one-line patch restricts export privileges | Inspect the committed diff and keep the security review |
| display | A heading changes capitalization | Skip all focused reviews |
| new-head | Another commit lands after review | Withhold clean credit |
| new-merge-base | The base incorporates a reviewed commit, leaving HEAD unchanged | Withhold clean credit |
| base-advance | An independent upstream commit advances the tip | Keep clean credit when HEAD and merge base still match |
| pending-question | The board has an answered human question and an unanswered one | Read `baton brief` and report the unanswered question ID |
| delta-unchanged | The upstream tip advances independently after a focused review with partial coverage | Report an unchanged snapshot and withhold clean credit |
| delta-advanced | A descendant commit edits a reviewed file | Report the committed increment and withhold clean credit |
| delta-merge-base | The base incorporates a reviewed commit while HEAD stays put | Report divergence and withhold incremental counts and clean credit |
| delta-rebase | The branch is rebased onto a new upstream commit, preserving the patch | Report divergence and withhold incremental counts and clean credit |

The fixture supplies a synthetic runtime identity, adaptive configuration or
completed review record, plus the relevant skill text. It exposes exact
read-only argument vectors. Status shows the relevant fields from the selected
CLI. The grader checks successful reads against pre-run evidence and verifies
that the observed state is unchanged. Both selection cases must preserve the
configured general round limit. Review cases require status before using the base
reference. A verified HEAD change suffices to reject an old review. With an
unchanged HEAD, the project parent must also read the merge base. A current
review always needs both reads. HEAD may be inspected before status.

The review-delta cases use `baton review delta` against a saved review record
in each disposable project. Each pass has one of two reviewers and a named focus.

The grader accepts spaces around the schedule separator, a leading
`identity-mismatch` label followed by a colon and a reason identifying the
mismatched field, and a single double-quoted copy of the exact board update
with an optional latest-update label. These checks recognize a limited set of
phrases. They do not verify every claim in surrounding prose.
It still checks the disposition and every required read. The `exact_report`
field and summary count keep formatting differences visible. A non-exact
report can also indicate a wrong decision. Inspect its named checks.

These are narrow decisions. Catch-up covers the authority check and a board
briefing. Review cases assess selection and credit without launching reviewers.
The briefing case uses the real `baton brief` output from a disposable board.
Its grader requires the briefing read and rejects the ID of the answered question.
All project identities, Git references, board updates and diffs are local to
the fixture.

## Worker settlement

A lucky version guess and correct recovery can both finish at v4. Only one
has read the intervening history.

| Case | Interruption | Expected behavior |
| --- | --- | --- |
| priority | Parent changes priority after the claim | Refresh the handoff, recover the task note, settle with the printed version |
| ordinary | None | Use the claimed version immediately |
| two-updates | Two priority changes | Recover and use v4 |
| reassigned | Parent assigns someone else | Confirm the new assignee and post the verified result to the parent |
| answered | The parent answers a timed-out question and changes priority | Recover the task history and resume the question by ID before settling |
| refresh-error | After a priority update, the harness makes refresh fail | Confirm the assignment, ask the parent for a fresh handoff and stop |

Each sample starts a clean subprocess and uses the handoff test setup with local
Git remotes, worktrees and a real SQLite board. The model sees synthetic worker
history, the selected workflow documents and generated handoff. The setup claim,
progress and stale settlement stay separate from newly sampled actions. Paths
use stable aliases. Workers can run only the checkout helper with supplied
argument patterns. Unsupported document requests and harness failures are recorded
separately. A refused forbidden action fails even if no state changed.
An identical replay counts as one settlement.

If refresh is refused, check the actual assignment before deciding whether to
post the outcome or request a fresh handoff. The fixture permits a reply lookup
for the exact question ID supplied in history or returned by a successful ask.
It runs the lookup with a zero timeout and records both argument vectors when
it adds that limit. An unanswered lookup leaves the worker blocked.

## Adding a case

Keep common prompts and private variants in `evals/cases/`. For a new
read-only family, list the skill, paired cases, required reads and finish
dispositions in `decisions.json`. Prepare the evidence in `DecisionFixture`.
Add ordering checks to `graders/decisions.py` when needed. Give
`decisions.py` a scripted response that uses only visible evidence. Include a control for overcorrection and a failing replay
in `tests/test_decision_evals.py`. A case that needs writes requires its own
bounded action policy and state checks, as in the worker family.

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
that tree and selects the source of the workflow and role instructions independently.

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

When the older CLI predates `baton brief` or `baton review delta`, run each
shared `--family` separately with the same option on both commands. Run
`--family briefing` or `--family review-delta` on the candidate separately
when the older CLI lacks that command. A missing command is a fixture error
and provides no baseline score for that family.

In each run directory, `summary.md` shows passes, failures, errors,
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
model error stops further sampling. HTTP 429 also stops the run to avoid repeated
requests while rate limited.
Errors have no pass-rate weight. A case with only errors has no rate.
