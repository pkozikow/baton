# Configuration

## Storage roots

New projects use configurable coordinator, code-worktree, and artifact storage.
Inspect or persist root paths with `baton config show` and `baton config set`;
configure roots before running `baton init`, and do not change them while projects
are active.

| Storage | Default | `config set` flag / `paths` key | Environment override |
| --- | --- | --- | --- |
| Coordinator repository | `~/dev/baton-projects` | `--projects-repo` / `projects_repo` | `BATON_REPO` |
| Coordinator slots | `~/dev/baton-wt` | `--slots-root` / `slots_root` | `BATON_SLOTS_ROOT` |
| Code worktrees | `~/dev/baton-worktrees` | `--worktrees-root` / `worktrees_root` | `BATON_WORKTREES_ROOT` |
| Source repositories | `~/dev` | `--repos-root` / `repos_root` | `BATON_REPOS_ROOT` |
| Project artifact directories | `~/dev/baton-artifacts/projects` | `--artifacts-root` / `artifacts_root` | `BATON_ARTIFACTS_ROOT` |

```sh
baton config show
baton config set --projects-repo ~/workspace/coordinator \
  --slots-root ~/workspace/slots --worktrees-root ~/workspace/worktrees
```

Repository names and relative paths given to `create --repos` and `add` resolve
under the source-repository root; absolute paths are used as given.

Settings live in `~/.config/baton/config.json` (`XDG_CONFIG_HOME` and
`BATON_CONFIG_FILE` are supported).
Environment overrides win over saved paths, then the defaults apply.

`baton init` creates the default artifact checkout automatically. It is
local-only; configure a remote separately if publication is needed. For a remote
that accepts changes only through pull requests, see
[Dedicated artifacts branch](#dedicated-artifacts-branch).

### Custom artifact repository

An explicitly configured artifact root must already be inside a Git checkout;
`baton init` never creates it. Relative to each project directory, the checkout must
ignore `blackboard-lock.md`, `blackboard.sqlite*`, `.blackboard-*.tmp`,
`coordination/blackboard-lock.md`, `coordination/.blackboard-*.tmp` and
`coordination/.snapshot-*.sqlite*`. It must not ignore the sealed evidence in
`coordination/`: `board.sqlite`, `overview.md`, `history.md` and `manifest.json`.
Project creation and `blackboard init` refuse a checkout that does not ignore
`blackboard-lock.md` and `blackboard.sqlite*`; cleanup checks the `coordination/`
rules and refuses a checkout that ignores the evidence. For example, a `.gitignore` in
the artifact root:

```gitignore
/*/blackboard-lock.md
/*/blackboard.sqlite*
/*/.blackboard-*.tmp
/*/.blackboard-*/
/*/coordination/blackboard-lock.md
/*/coordination/.blackboard-*.tmp
/*/coordination/.snapshot-*.sqlite*
```

`/*/.blackboard-*/` also ignores the default `blackboard export` directory.

## Review bots

For `baton pr wait --until ready`, each configured bot must submit a
non-dismissed review on the current PR head. Set the repository using its GitHub
owner and name. Repeat the flag to replace the repository's list with multiple
logins. Repository names and logins are normalized case-insensitively. A
GitHub Bot review can match its login with or without the `[bot]` suffix.
Only reviews from GitHub Bot actors count toward this gate.

```sh
baton config set --review-bot org/repo='review-bot[bot]' --review-bot org/repo=second-bot
baton config show --section review_bots
baton config set --remove-review-bot org/repo
```

The optional `review_bots` map defaults to empty.

## Storage names

Registries use `<coordinator-git-common-dir>/baton/v2/`. Explicitly configured
artifact roots need no marker; `baton init` creates, or adopts, only a default
artifact checkout marked with `.baton-artifacts`.

## Branch prefix

The default prefix value is `baton`, so participating repositories use
`baton/<project>` branches. The local coordinator branch uses the project name by
itself. Set a custom namespace for code branches with:

```sh
baton config set --branch-prefix team
baton config show
```

The `branch_prefix` JSON setting accepts letters, digits, dashes and underscores
in slash-separated components (for example, `team/feature`). A trailing slash is
optional. The prefix is recorded with each new project and its worktrees; changing
the setting does not change existing projects, their branches, or subplan paths.
Existing projects keep their prefix when renamed or extended with new members.

## Dedicated artifacts branch

Artifact commits normally land on the default branch of the shared artifacts
checkout and are pushed straight to `origin`. An artifacts repository whose default
branch accepts changes only through pull requests rejects that push. Turn on the
`dedicated_artifacts_branch` setting for such a repository:

```sh
baton config set --dedicated-artifacts-branch     # off again: --no-dedicated-artifacts-branch
baton config show     # includes "dedicated_artifacts_branch"
```

The setting is a JSON boolean (default `false`); any other value is rejected. Off
keeps the behavior described elsewhere in these documents unchanged.

Assumptions about the artifacts repository while the setting is on: `origin` is a
GitHub repository, `gh` is installed and authenticated for it, its pull requests
need no approval, and it allows the configured merge method. Baton does not wait
for required status checks. If a check is pending, rerun the command later.

The default `artifacts_merge_method` is `merge`. For a squash-only repository, set:

```sh
baton config set --dedicated-artifacts-branch --artifacts-merge-method squash
```

Both methods pin the head commit when merging. Squash publication checks the
merged PR's exact head, target and resulting commit on the fetched default branch.
The merge method also applies to previously created dedicated artifact branches.

**New projects.** Each project created while the setting is on keeps its
artifacts on its own branch, `<branch_prefix>/<creation-name>-<uuid8>`, in a
worktree at `<worktrees_root>/<artifacts-checkout-name>/<creation-name>-<uuid8>`.
Its plans, board, reviews and other artifacts live inside that worktree (status
reports `artifacts_branch`); every artifact commit is pushed to that branch.
`baton cleanup` opens one pull request for the branch, merges it with its head
pinned to the sealed commit, and archives the project at
`<artifacts_root>/<creation-name>-<uuid8>` in the shared checkout (see
[Projects](projects.md#notes-and-cleanup)). The mode is recorded per project at
creation: changing the setting later never moves an existing project.

**Shared-checkout commits.** Merge-commit mode records changes without a
project branch on the shared checkout's default branch. These include archived
projects (unattended retros,
`artifacts commit`, `review save` or `gdoc` by full UUID), weekly retro summaries,
and active projects created before the setting was turned on. With the setting on,
Baton never pushes them to the default branch. It first checks that `gh` can list
the repository's pull requests, so an unusable `gh` leaves nothing on `origin`.
Then it pushes the checkout's `HEAD` to `<branch_prefix>/artifacts-<full sha>`,
opens a pull request (or reuses the repository's own open one from that branch
to the default branch), merges it with a merge commit pinned to that commit,
deletes the branch if it is still at that commit, and fast-forwards the checkout. The commit counts as
published once it is an ancestor of `origin/<default>`, even when the
fast-forward is blocked. Nothing is published while local commits since the merge
base change files outside the artifacts root. A failure leaves the commits local
with a warning, and the next artifact commit retries them. Two cases still need
the user: a pull request that GitHub cannot merge, and a fast-forward blocked by
local files.

In squash mode, Baton puts shared artifact commits under
`refs/baton/artifacts-pending/<default>` using a separate Git index. The working
files stay in the shared checkout, and the shared default branch only
fast-forwards. `--no-push` saves changes locally in the pending ref. Once submitted,
the batch stays pinned until the PR and local sync complete. Retry
`baton artifacts commit` after a failed publication. If there are staged changes
on the same paths or incoming Git changes that cannot safely be applied, resolve
them before retrying. Baton keeps the original tips of squashed artifacts under
`refs/baton/artifacts-published/` for local history and recovery.

Before switching an existing shared checkout to squash mode, publish and
reconcile any commits already on its local default branch. Preserve the original
tip and verify the squash publication before reconciling. Baton refuses squash
cleanup while the local default branch has commits outside the fetched default
branch.

**Fast-forward rule.** With the setting on, every fast-forward of the shared
checkout (artifact commits, `gdoc`, unattended retros, cleanup) takes any pure
fast-forward, including upstream changes outside the artifacts root. When the
artifacts checkout is also where agents read code or guidance, this deploys those
upstream changes to every agent. With the setting off, the checkout fast-forwards
only when the incoming changes are all project artifacts and otherwise warns that
fast-forwarding would deploy them. Either way, a checkout that is ahead or
diverged is not fast-forwarded and Git refuses to overwrite local files. A
project's own artifacts branch is never fast-forwarded to the default branch.
The cleanup of a project that has an artifacts branch always publishes through
pull requests and takes any pure fast-forward, even if the setting was turned
off after the project was created.

**`gh` under cron.** Unattended retros and `baton retro summarize` run `gh` in the
Baton process, so `gh` must be authenticated in the cron environment (for example
through `GH_TOKEN` in the cron job). Without it the commit stays local and the
warning repeats on every run.

**Merge authority.** Turning the setting on is the user's standing approval for
Baton itself to merge the pull requests it opens in the artifacts repository, and
only those: the project pull request from `baton cleanup` (or `baton abandon`) and
the shared-checkout publication pull requests. Baton merges one only when every
file changed since the merge base with the default branch is under the artifacts
root (the project's own directory for a project pull request), only reuses an
open pull request whose base is the default branch and whose head is the commit it
checked, and pins the merge to that commit. Agents run cleanup only when the
user asks and leave artifact PR merges to Baton. Code PRs follow the
[merge approval rule](../agent-skills/baton-workflow/SKILL.md).

## Repository aliases

Repository aliases are optional local configuration; no aliases are built in. Set or
remove them independently of storage paths:

```sh
baton config set --repo-alias api=service-api --repo-alias web=web-client
baton config set --remove-repo-alias web
baton config show
```

Aliases apply to repository arguments in create/add, path, handoff, branch/stack,
retirement, and cleanup overrides. Alias names and targets must be simple repository
names. Targets are canonical names and are resolved once, without chaining. Explicit
paths such as `./api` bypass name aliases; project manifests always retain canonical
repository identities. Updating or removing an alias affects later commands without
rewriting project metadata.

## Review models

Plans and implementations have independent reviewer sets. Each key in a saved
review-model map enables one reviewer. A provider name works as a reviewer name
without any extra configuration. An empty map selects no reviewers. If a map is
absent, Baton uses the names in `reviewers` when defined, or its built-in defaults
otherwise. Installation and `baton config init` initialize missing maps and preserve
existing maps.

```sh
baton config set --plan-review-model codex=MODEL_ID \
  --implementation-review-model claude=MODEL_ID \
  --implementation-review-model agy=MODEL_ID
baton config set --plan-review-model codex=default
baton config set --remove-implementation-review-model agy
baton config show
```

Removal flags are repeatable. Removing a provider that is absent is a no-op, and
setting and removing the same provider in one command fails. Removing from a map
that is not saved yet starts from its current defaults, so the removal persists.

The JSON keys are `plan_review_model` and `implementation_review_model`, each a
reviewer-to-model map. `"default"` uses the named reviewer's model, falling back
to the provider CLI's choice for a built-in reviewer. Direct model IDs are passed explicitly. The reserved values `strong`,
`medium`, and `weak` resolve through that provider's `model_tiers` mapping; an
unmapped tier fails before any review starts. Mappings are shared by the plan and
implementation workflows, while their model selections stay independent. A tier
also carries a [reasoning effort](#tier-reasoning-effort), which the reviewer CLI
receives with the model.

### Named reviewers

To run multiple models through the same CLI in parallel, give each one a name.
For example, this configuration runs two OpenCode models on plans and adds
native Claude to implementation reviews.

```json
{
  "reviewers": {
    "gpt": {"provider": "opencode", "model": "openai/gpt-6.3-astra#high"},
    "gemini": {"provider": "opencode", "model": "google-vertex/gemini-3.8-flash"}
  },
  "plan_review_model": {"gpt": "default", "gemini": "default"},
  "implementation_review_model": {"gpt": "default", "gemini": "default", "claude": "default"}
}
```

Use the provider's model ID or a tier from its `model_tiers`. All reviewers using
that provider share its tier mappings, effort settings and executable.
OpenCode accepts a variant suffix such as `#high`. A model specified for a review
kind or focus overrides the named model. Names start with a lowercase letter and
contain up to 48 lowercase letters, digits, underscores or hyphens. A name such as
`claude` can redirect Claude reviews to OpenCode without changing Claude workers or
owner sessions. Existing per-kind model overrides still apply to the new provider.

On an initialized installation, explicitly add each new name to the saved maps
where it should run. For example, to add one plan reviewer and try it alone, run

```sh
baton config set --reviewer 'gpt=opencode:openai/gpt-6.3-astra#high' --plan-review-model gpt=default
baton review run --kind plan --reviewers gpt plan.md
```

Use `--remove-reviewer gpt` to delete the definition. Remove its references from
saved review maps and focus overrides first or in the same command. Removing the
last definition leaves an empty reviewer set for workflows without a saved map.
Run records
keep the underlying provider and record a distinct reviewer name when different.
Each reviewer has separate output, logs and retry history.

### Reviewer timeouts

Set either timeout independently on a named reviewer. Values are positive whole
seconds. Implementation timeouts also apply to focused reviews.

```sh
baton config set --reviewer-timeout cursor.implementation=420 --reviewer-timeout cursor.plan=480
baton config set --reviewer-timeout cursor.plan=default
```

The first command saves `implementation_timeout_seconds` and `plan_timeout_seconds`
inside `reviewers.cursor`. The second removes only the plan override. Changing a
reviewer's model or provider preserves both settings. For each review kind, Baton
uses the provider-specific environment override first, then the run-wide environment
override, then the saved reviewer timeout. The built-in defaults are 420 seconds
for plans and 300 seconds for implementations.

### Review overrides

Model settings in environment variables do not override this policy.
`PLAN_REVIEW_REVIEWERS` and `PEER_REVIEW_REVIEWERS` select reviewers
for one run independently of the saved default set. Reviewers without a saved
selection use their named model or CLI default. Reviewers run in registry order.
`<PROVIDER>_BIN` overrides executables.
`PLAN_REVIEW_TIMEOUT_SECS` / `PEER_REVIEW_TIMEOUT_SECS` override the timeout for
every reviewer, and `PLAN_REVIEW_<PROVIDER>_TIMEOUT_SECS` /
`PEER_REVIEW_<PROVIDER>_TIMEOUT_SECS` override it for one provider; `--reviewers
CSV` on `baton review run` overrides the reviewer set like the variables.
`PLAN_REVIEW_CODEX_REASONING` / `PEER_REVIEW_CODEX_REASONING` set Codex's reasoning
effort for one run, overriding a tier's effort. `baton
review run --help` lists Codex reasoning controls and other invocation options; see
[Review runs](skills.md#review-runs). Reviewer safety is described in
[Review boundaries](skills.md#review-boundaries).

## Review loop

`review_loop` controls `baton-review-loop`. The built-in focus catalog contains
`performance`, `complexity`, and `security`; names are exact and case-sensitive,
and their guidance ships with Baton. Custom prompts and catalog files are not
supported.

| Key | `config set` flags | Meaning |
| --- | --- | --- |
| `mode` | `--review-loop-mode fixed\|adaptive` | Run every listed focus (`fixed`, default) or select focuses by PR risk (`adaptive`) |
| `focused_reviews` | `--review-focus NAME` (repeatable; replaces the list), `--no-focused-reviews` | Ordered focused passes, one dispatcher pass per entry; duplicates repeat and `[]` skips the phase. Default: all three |
| `general_rounds` | `--general-review-rounds COUNT` | Maximum general rounds, stopping early on a clean report; `0` skips the phase. Default: 3 |
| `focused_review_models` | `--focused-review-model AREA.PROVIDER=MODEL`, `--remove-focused-review-model AREA.PROVIDER`, `--clear-focused-review-models` | Model for one focus area and provider |

```json
{
  "review_loop": {
    "mode": "fixed",
    "focused_reviews": ["performance", "complexity", "security"],
    "general_rounds": 3,
    "focused_review_models": {"security": {"codex": "strong"}}
  }
}
```

Add `--selector PROJECT` to save project overrides; project `config set` accepts
only review-loop flags, and `--inherit-review-loop` removes all of them (it is
exclusive with other review-loop flags). `config init` takes no selector. Omitted
settings keep their saved values, and disabling both phases requests zero reviews.

In adaptive mode the [review-loop skill](skills.md#review-loop-schedule)
selects from the configured focus list without changing it. It explains any
skipped focus, keeps uncertain ones and can run skipped passes if new risks
emerge. Both modes use the same general-round limit and stopping rules.
Existing saved limits, including 10, remain in effect until changed with
`--general-review-rounds`.

Precedence:

- **Schedule:** a review-loop request may name focuses or a round limit for that
  run only (catalog names only, nothing saved); then project fields; then global
  fields; then built-in defaults. A project's focus list replaces the global list,
  including `[]`. An explicit focus list runs as given in either mode.
- **Focused models**, per focus/reviewer pair: project pair, then global pair,
  then the reviewer's normal `implementation_review_model`. Overrides never enable
  reviewers or change plan or general review models. Literal model IDs, mapped
  tiers and `default` have their normal meanings, including the effort: an
  override that names a tier uses that tier's effort, and a literal model or
  `default` carries none.

```sh
baton config set --review-loop-mode adaptive
baton config set --selector PROJECT --review-loop-mode fixed
baton config set --review-focus performance --review-focus security \
  --general-review-rounds 3
baton config set --no-focused-reviews --general-review-rounds 0
baton config set --selector PROJECT --review-focus security
baton config show --selector PROJECT
baton config set --selector PROJECT --inherit-review-loop
baton config set --focused-review-model security.codex=strong \
  --model-tier codex.strong=MODEL_ID
baton config set --selector PROJECT --remove-focused-review-model security.codex
baton config set --clear-focused-review-models
```

Pair removal restores inheritance at that scope and accepts literal invalid saved
keys for repair; setting and removing the same pair in one command fails.
`--clear-focused-review-models` removes the saved map, including a malformed one,
and is exclusive with pair flags. Dormant pairs must still reference valid
areas, providers, models and mapped tiers.

Full `config show` includes `review_focus_catalog` (name to guidance), effective
`review_loop`, and `resolved_focused_review_models`, including normal-provider
fallbacks. `project_review_loop` contains explicit project settings, `{}` when
absent, or `null` in global show. Resolved `default` remains a sentinel for provider
selection. Display does not write configuration or project records.

### Invalid settings and repair

Full `config show`, ordinary `config init`, prospective `config set`, schedule
resolution, and named focused runs validate the entire review-loop configuration
before writing or launching providers. An invalid setting fails with an error that
names the repair command. Global errors remain errors even when a project overrides
the field; repair global settings first:

```sh
baton config set --review-loop-mode fixed
baton config set --review-focus performance --review-focus complexity --review-focus security
# Or skip the focused phase:
baton config set --no-focused-reviews
# Repair malformed model maps or reset invalid project overrides:
baton config set --remove-focused-review-model AREA.PROVIDER
baton config set --clear-focused-review-models
baton config set --selector PROJECT --inherit-review-loop
```

Repairs are applied before validating the complete prospective result; untouched
invalid settings still fail. Ordinary configuration loading, status, blackboard/artifact operations, and
plan/general reviews ignore the review-loop subtree. Narrow read-only metadata
queries, `baton config show --section paths` and
`baton config show --section branch_prefix` (repeatable), validate only requested
fields and do not load the catalog. The `providers`, `worker_model`,
`resolved_worker_model` and `resolved_worker_effort` sections support worker
discovery without resolving the review loop. Installation uses
`config init --preserve-review-loop` to preserve existing settings without
validating this subtree; ordinary initialization stays strict.

## Model tiers

```sh
baton config set --model-tier codex.strong=MODEL_ID \
  --plan-review-model codex=strong
baton config set --implementation-review-model codex=MODEL_ID
```

Mappings start empty. Add only the tiers you need with repeatable
`--model-tier PROVIDER.TIER=MODEL` arguments; each target must be a literal model
ID, rather than another tier or `default`. Remove them with repeatable
`--remove-model-tier PROVIDER.TIER`, or `--remove-model-tier PROVIDER` for all of
that provider's tiers; removing a tier that a model selection still uses fails. The command above stores
`"model_tiers": {"codex": {"strong": "MODEL_ID"}}`. Configuring a tier alone
does not select a review model or enable an opt-in provider. `baton config show`
includes the configured choices and the effective `resolved_plan_review_model` and
`resolved_implementation_review_model` maps used by the runners.

### Tier reasoning effort

Each tier also carries a reasoning effort, which defaults to `high`:

```sh
baton config set --model-tier-effort codex.strong=xhigh \
  --model-tier-effort claude.weak=medium
baton config set --remove-model-tier-effort codex.strong   # back to high
baton config set --remove-model-tier-effort claude         # all of claude's tiers
```

The command above stores
`"model_tier_effort": {"codex": {"strong": "xhigh"}, "claude": {"weak": "medium"}}`.
Whenever a selection names a tier (a review model, a focused review model or a
worker model), the tier's effort goes with its model. A literal model ID or
`default` carries no effort and leaves it to the provider CLI.

| Provider | Efforts | Passed to reviews as |
| --- | --- | --- |
| codex | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | `--config model_reasoning_effort="EFFORT"` |
| claude | `low`, `medium`, `high`, `xhigh`, `max` | `--effort EFFORT` |
| agy | `low`, `medium`, `high`, `xhigh`, `max` | `--effort EFFORT` |
| cursor | none | nothing: choose the effort in the model ID, such as `MODEL[effort=high]` |
| opencode | model-specific | select a variant with `PROVIDER/MODEL#VARIANT` |

- An effort is validated against its provider's list when it is set and whenever
  the configuration is loaded. Providers without an effort control reject the
  setting. Whether a particular model accepts a particular effort is decided by
  the provider; `baton doctor` runs every tier target at its effort.
- The effort and the model are independent settings of a tier: an effort can be
  saved before the tier has a model, and `--remove-model-tier` keeps it.
- For Codex reviews the order is `<PREFIX>_CODEX_REASONING`, then the tier's
  effort; a selection without a tier falls back to `CODEX_REASONING_EFFORT`,
  Codex's `config.toml`, then `high`. A tier therefore never inherits the ambient
  Codex setting.
- agy model IDs may end in an effort, such as `MODEL-high`. agy rejects such an ID
  together with a different `--effort`, so save the matching effort for the tier
  (`high` already is the default) or map the tier to the ID without the suffix.

The effort a review actually ran with, after overrides and Codex fallbacks, is in
its run record (`baton review show RUN`).

## Worker models

Worker model preferences are separate delegation guidance for the project owner:

```sh
baton config set --worker-model codex=MODEL_ID
baton config set --worker-model claude=medium --model-tier claude.medium=MODEL_ID
baton config set --remove-worker-model codex   # same as --worker-model codex=default
```

`worker_model` maps provider names to model IDs, `default`, or configured tiers.
Installation fills missing default providers with `default`, preserving existing
choices. `default` means no guidance; the framework does not add a model choice to
worker dispatch.

`baton status --json` exposes the configured `worker_model` and concrete
`resolved_worker_model` maps, matching `baton config show`. `resolved_worker_effort`
gives each provider's [tier effort](#tier-reasoning-effort), or `null` when the
worker model is not a tier or the provider has no effort control. A non-default value also
appears as actionable `worker_model_guidance` and in plain status output. Both
forms show guidance only for the recorded owner's provider; unclaimed projects
show all configured guidance until ownership is recorded. This follows project
ownership, regardless of which agent or shell invokes status. The model maps
remain complete for all providers.

Agents receive this dynamic guidance by reading `baton status --json`, as directed
by the skills; there is no separate worker-model prompt injected at session startup.
The planning and peer-review skills apply a model preference only when the worker's
provider has an entry in `worker_model_guidance`. They take its concrete model ID
from `resolved_worker_model` and pass it explicitly when launching workers,
even when the owner runs a different model. A non-null `resolved_worker_effort`
goes through the runtime's effort selector the same way; a runtime without one
dispatches with the model alone and reports that. These settings are read at invocation
time, so existing projects see updates without rewriting their manifests.

The preference does not change ownership, select the owner model, enable a review
provider, or override explicit user instructions. A runtime that cannot choose the
configured worker model should report that limitation before dispatch. `baton
doctor` validates worker references and smoke-tests non-default targets; see
[Installation](installation.md#diagnostics-baton-doctor).

## Providers

Baton's agent CLIs come from a built-in registry (`baton/providers.py`); users do
not define providers in configuration. The registered providers are `codex`,
`claude`, `agy` (Antigravity), `cursor` and `opencode`. Each can own a project, resume it, fork
or start a fresh exploratory session, run interactive retrospectives, and receive
skills. `<NAME>_BIN` (for example `CODEX_BIN` or `CURSOR_BIN`, whose default
executable is `agent`) overrides an executable for every launch, including
interactive ones.

If terminal hooks report Codex activity in the wrong tab, run
`baton config set --codex-no-daemon`. This sets `codex_no_daemon` to `true`
and adds `--no-daemon` to interactive Codex starts, resumes, forks and
retrospectives. Reviews and unattended retrospectives are unchanged.

Each interactive session then runs its own server, which can use more memory
across multiple tabs. Closing the session stops an in-progress turn. Saved
sessions can still be resumed. Run `baton config set --codex-daemon` to restore
the default of omitting the flag.

A session claim without `--session-id` reads only the selected provider's session
variable: `CODEX_THREAD_ID`, `CLAUDE_CODE_SESSION_ID`,
`ANTIGRAVITY_CONVERSATION_ID`, `CURSOR_CONVERSATION_ID` or
`OPENCODE_SESSION_ID`. Every CLI Baton launches runs with registered session
variables removed to protect the owner's identity. Baton starts fresh exploratory
and retrospective sessions for agy and Cursor. OpenCode forks active sessions only.

`baton config show --section providers` prints the registry: executables and
override variables, session variables, fork and review settings, skill
directories, and `guidance`. `baton status --json` serves the same guidance as
`provider_guidance`, covering every provider regardless of the project owner: the
claim command, where the session ID comes from, and how to start a subagent
without inherited context. Skills tell agents to apply the entry for their own
provider. Codex and agy reviews use their own invocations (see
[Review boundaries](skills.md#review-boundaries)), so their `review` entry lists no
arguments.

Cursor is opt-in for reviews and worker-model defaults only; Cursor sessions can
always own projects. Installation and `baton config init` do not add it to the
model maps or default reviewer set. Select it for one run with
`PLAN_REVIEW_REVIEWERS=cursor` or `PEER_REVIEW_REVIEWERS=cursor` (or `baton review
run --reviewers cursor`); an absent model
setting uses the CLI default. Saving a Cursor model with
`--plan-review-model cursor=MODEL_ID` or `--implementation-review-model
cursor=MODEL_ID` adds it to that workflow's default reviewer set.

### OpenCode

OpenCode v2.4.1 and newer v2 releases support project ownership, owner resume,
exploratory sessions, interactive retrospectives, and opt-in reviews.
`OPENCODE_BIN` overrides the executable. The OpenCode shell tool exposes the
current native `ses_…` ID through `OPENCODE_SESSION_ID`. Resume verifies the saved
session location before opening it.

For active projects, `baton session fork` and interactive `baton retro` use
`opencode mini --session ID --fork --prompt PROMPT` (verified with OpenCode 2.6.6).
This opens the minimal interactive interface with a copy of the owner's history.
Baton verifies that the session belongs to the active coordinator before launching.
A missing session, mismatched directory or native fork failure stops the launch.
OpenCode retains the original session location on fork, so archived projects
start fresh in the selected source checkout or artifact directory.

Select OpenCode for the review workflows you want to enable:

```sh
baton config set --plan-review-model opencode=default
baton config set --implementation-review-model 'opencode=PROVIDER/MODEL#VARIANT'
```

`default` uses OpenCode's configured default model. You can also specify a model
ID, with a supported variant after `#` when needed. Reviews and doctor smoke
tests use the local OpenCode server's model settings and active logins. For
example, a saved **Sign in with ChatGPT** account works with the subscription
models OpenCode offers under `openai/`. OpenCode handles account selection and
token refresh. [OpenCode provider authentication](https://opencode.ai/docs/cli/providers/)

Baton sends the embedded plan, diff, and per-file context to OpenCode's stateless
text endpoint. This generation uses no agent session or tools. When OpenCode's
background service is disabled, Baton uses a temporary server with the same
local profile. Use another Baton provider for unattended retrospectives.
