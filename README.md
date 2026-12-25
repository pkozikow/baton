<p align="center">
  <img src="assets/baton-logo.png" alt="Baton" width="320">
</p>

<p align="center">
  Local project coordination across independent Git repositories.
</p>

<p align="center">
  <a href="https://www.python.org/downloads/"><img alt="Python 3.13+" src="https://img.shields.io/badge/python-3.13%2B-blue"></a>
  <img alt="Python runtime dependencies: none" src="https://img.shields.io/badge/python%20runtime%20deps-none-brightgreen">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green"></a>
</p>

Baton is a CLI for running projects that span several repositories and several
agents at once. It manages Git worktrees for each participating repository, keeps
plans, reviews, and retrospectives in a shared artifact checkout, and gives
coordinating agents a shared blackboard and task list with ownership rules.
Codex, Claude Code, Antigravity, Cursor, and OpenCode can own projects and run
reviews and interactive retrospectives. See [Providers](docs/configuration.md#providers)
for unattended support. The Python runtime uses only the standard library, and
the optional web UI ships two vendored browser libraries (see [Web UI](docs/web.md)).

## Operating principles

- **Everything is a project.** Work is organized into projects, each with a name,
  a set of participating repositories, a plan, and a retrospective at the end.
- **Ten projects is the human limit.** A person can realistically keep track of
  about ten concurrent projects, so Baton provides exactly ten coordinator slots.
  The slots stay fixed; as agents become more capable, what fits in one project
  grows.
- **One terminal, ten tabs.** A terminal with one tab per slot is enough to work
  on and keep track of every active project from a single place.
- **One point of contact per project.** Each project has a project manager agent
  that owns the session and coordinates workers and reviewers. The human talks to
  that agent, not to every worker.
- **Nothing is thrown away.** Plans, reviews, notes, and coordination history are
  not always part of a project's deliverables, but they are always organized and
  retained in the project's artifact directory.
- **Tool reuse.** Certain problems are already solved. There are great coding
  agents (Codex, Claude Code, Antigravity, etc.) and terminals with agent
  integrations to use them from. Baton builds on top of those as a
  relatively thin orchestration and management layer.
- **Flexibility and no lock-in.** Nothing in Baton is tied to any specific
  provider or tool.

## Requirements

- Python 3.13+
- Git and Bash
- [`uv`](https://docs.astral.sh/uv/) for installation
- GitHub CLI (`gh`) for pull request and native stack operations
- Optional: Codex, Claude Code, Antigravity, Cursor, or OpenCode as project owners and reviewers
- Optional: `gws` (Google Workspace CLI) and `mmdc` (Mermaid CLI) for [Google Doc archives](docs/gdoc.md)

## Install

Clone the repository and run the installer from a clean `main` checkout; see the
[installation guards](docs/installation.md#full-install).

```sh
git clone https://github.com/pkozikow/baton.git
cd baton
./install.sh
baton config show                       # review storage roots; change them now if needed
baton init                              # create the slots, worktrees root and, for the default root, the artifact repo
baton doctor                            # verify the CLI, paths and review models
```

Configure [storage roots](docs/configuration.md#storage-roots) before `baton init`.
Installation enables `codex`, `claude` and `agy` as default reviewers, and
`baton doctor` fails when any of their CLIs is missing; to drop a provider, see
[Diagnostics](docs/installation.md#diagnostics-baton-doctor).
[Installation](docs/installation.md) covers updates, PATH setup, cron, skill-only
and CLI-only installs.

## Quick start

```sh
cd <slots_root>/p1                      # default ~/dev/baton-wt
baton create example --repos example-repo /absolute/path/to/other-repo
baton status --json                     # authoritative paths for this project
baton brief                             # portable context for a fresh reader
baton handoff --agent worker --repo example-repo   # worker paths and rules
baton session start --provider claude   # start the owner in the stable coordinator
```

[Portable project briefings](docs/projects.md#portable-project-briefings) can include
private board text and local paths. Check the output before sharing it.

`baton init` creates ten coordinator slots, `p1` through `p10`. New projects have
a stable coordinator worktree that stays in place when their slot changes. Each
participating repository has a worktree on a `<branch-prefix>/<project>` branch
(`baton/<project>` by default). Plans and retros live under the artifact root.
After a Baton-launched owner exits cleanly, `baton pause` frees the slot while
preserving the project. If Baton cannot verify the exit, it asks for
`--confirm-stopped`. See [Pause and reassign](docs/projects.md#pause-and-reassign).
When the work is merged, `baton cleanup` seals the coordination history and
releases the worktrees.
`baton cleanup --force` warns and confirms a best-effort local cleanup when normal
cleanup is blocked; it prioritizes making the slot reusable and reports leftovers.
`baton abandon [PROJECT]` confirms and closes project PRs before regular cleanup.
From a coordinator slot, `baton create follow-up --from FULL_UUID` starts a fresh
project from an archived predecessor, automatically named `example-followup`, then
`example-followup2` when following that closed project. See [project lifecycle](docs/projects.md).

For repositories that need dependencies or a local build, opt in to
[automatic worktree setup](docs/projects.md#worktree-setup) after reviewing
the scripts in `baton.toml`. Use `baton setup run REPO` to retry in place.

## Find and revisit projects

From any directory, search current and completed projects using literal keywords
and quoted phrases. All terms must match somewhere within the same project.

```sh
baton search 'token "refresh rotation"' --json
baton search 'refresh' --state archived --limit 50
baton session show --selector PROJECT_NAME
baton session fork --selector PROJECT_UUID
```

Results include evidence excerpts, lifecycle state, artifact paths and stable
UUIDs. Use the chosen UUID when names have been reused. Ask your agent to inspect
candidates and clarify ambiguous matches. A closed project's fork runs in its
first recorded repository source checkout and keeps the project closed.
See [Project discovery](docs/projects.md#project-discovery) for coverage and
[Sessions and ownership](docs/projects.md#sessions-and-ownership) for fork behavior.

## Browse projects in a web UI

`baton web` serves a local, read-only UI on `127.0.0.1` until Ctrl-C. It shows slots,
paused and archived projects, per-project status, artifacts with rendered Markdown and Mermaid
diagrams, the live board and tasks, review runs, search and pull request state.

```sh
baton web --port 0 --open
```

The home page shows slots p1 through p10 in order. Expand a status to see what
needs attention and compare committed work with its latest review. Add `--notify` for desktop summaries of PR changes
while the dashboard is open. To monitor from a terminal, run
`baton watch --all --notify` or `baton watch --selector PROJECT --wait --json`.

See [Web UI](docs/web.md) and [Watching pull requests](docs/projects.md#watching-pull-requests)
for polling limits, notifications and safety.

## Concepts

- **Coordinator slot**: one of ten fixed places to assign an active project. For
  stable-coordinator projects, the slot displays the project name and links to
  its coordinator worktree.
- **Coordinator worktree**: the metadata checkout where the owner starts. A
  stable coordinator retains its path while the project is active or paused.
- **Code worktree**: one Git worktree per registered repository and branch. Paths
  come from `baton status --json`, never from branch names.
- **Artifacts**: the master plan, per-branch subplans, and the retrospective, kept in
  a shared Git checkout and committed with `baton artifacts commit`. For an artifacts
  repository that accepts changes only through pull requests, turn on
  [`dedicated_artifacts_branch`](docs/configuration.md#dedicated-artifacts-branch):
  each project then keeps its artifacts on its own branch, merged by one pull
  request at cleanup.
- **Session ownership**: the first top-level agent, from any registered provider,
  claims the project with `baton session claim`. Ownership is permanent; forks
  inherit history only, and providers without a native fork start fresh sessions.
- **Blackboard and tasks**: a SQLite board for agent notes, decisions, and
  project-local tasks with blocking prerequisites and optimistic versioning.
  Workers settle tasks with explicit outcomes and ask blocking questions; parents
  wait on questions and settlements from a cursor.
- **Skills**: bundled agent instructions for discovery, planning, review, and retros.

Storage roots, repository aliases, review models, model tiers and worker model
preferences are described in [Configuration](docs/configuration.md). The bundled
`baton-*` agent skills and their invocation policy are listed in
[Skills and reviews](docs/skills.md).

## Documentation

- [Installation](docs/installation.md): cron job, skill-only and CLI-only installs, `baton doctor`
- [Projects](docs/projects.md): slots, worktrees, artifacts, branches, sessions, retirement
- [Configuration](docs/configuration.md): storage roots, artifacts branch mode, aliases, providers, review and worker models
- [Skills and reviews](docs/skills.md): bundled skills and review execution
- [Blackboard and tasks](docs/blackboard-and-tasks.md): SQLite board, tasks, export, sealing
- [Retrospectives](docs/retrospectives.md): interactive and unattended retros, plus weekly cross-project reports
- [Google Doc archives](docs/gdoc.md): share an artifact as a Google Doc and pull it back into Git
- [Web UI](docs/web.md): `baton web`, a local read-only browser for projects and artifacts
- [Changelog](CHANGELOG.md): changes and supported formats

## Development

Install the locked development environment, including the build backend used by
packaging tests:

```sh
uv sync --locked
```

Run tests targeted to your change locally. The runner accepts module names, case
IDs and discovery filename patterns:

```sh
uv run --locked python run_tests.py test_run_tests
uv run --locked python run_tests.py test_storage_names.RegistryPathsTest.test_missing_registry_is_resolved_without_writes
uv run --locked python run_tests.py --pattern 'test_project_artifacts.py'
uv run --locked python run_tests.py --start-directory agent-skills/tests test_plan_peer_review
uv run --locked python run_tests.py --start-directory agent-skills/tests --pattern 'test_review_models.py'
```

CI splits core tests across four runners and runs skill tests and the build
on a fifth. The required `test` check verifies that every core test ran once
and that dependency-sensitive tests passed. To reproduce one core shard, run
`uv run --locked python run_tests.py --jobs 4 --shard 1 4` with a shard number
from 1 to 4. Shared fixtures stay together.

Reserve these full-suite
commands locally for major/cross-cutting changes, test harness changes, explicit
requests or diagnosis requiring broad coverage:

```sh
mkdir -p experiments/ci
uv run --locked python run_tests.py --jobs 4 --json-report experiments/ci/core.json
uv run --locked python run_tests.py --start-directory agent-skills/tests --jobs 4 --json-report experiments/ci/skills.json
uv build --no-build-isolation --python .venv/bin/python
uv run --locked python check_ci_reports.py experiments/ci
```

The default discovery root is `tests/`; skill review tests under
`agent-skills/tests/` require the second command. Tests need Git, Bash and a
compatible [native `gh stack` extension](https://github.com/github/gh-stack).
The build uses the locked development backend and its dependencies. Use
`--jobs 1` for serial execution and `--json-report PATH` to record timings.

The [behavioral evaluations](evals/README.md) check worker recovery, catch-up
authority, adaptive review selection and review freshness. The scripted suite
runs offline. Paid sampling requires explicit opt-in and covers all four families
by default. Use `--family` to narrow the run. The runner keeps
[results](evals/README.md#store-and-share-results) in local state outside
the checkout by default. Use `--output-dir` to choose a different parent.

The optional [search benchmark](tests/test_project_search_performance.py) reports
scan/invocation timings and peak RSS without a CI latency assertion:

```sh
BATON_SEARCH_BENCHMARK=1 uv run --locked python tests/test_project_search_performance.py
```

Contribution guidelines live in [AGENTS.md](AGENTS.md). Before testing an unmerged
Baton runtime, read [isolated WIP testing](docs/installation.md#isolated-wip-config-and-skill-testing).

## License

[MIT](LICENSE)
