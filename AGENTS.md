# Developing Baton

Work on a separate branch and open a PR. Never push directly to `main`.
Follow the [merge approval rule](agent-skills/baton-workflow/SKILL.md) before merging.

Use the trusted installed CLI for live operations. Before any development
command that writes, read [Runtime write protection](docs/installation.md#runtime-write-protection).
Isolate WIP configuration, storage, skill targets and external commands.
The write override provides no isolation. Never switch primary checkouts or
rewrite their history. Follow [worktree and artifact safety](agent-skills/baton-workflow/references/startup.md#worktree-and-artifact-safety).

Keep Baton independent of specific users, organizations, repositories and
workflows. Use `baton status --json` for configured paths and metadata.
Support only current Baton names, registry layout, manifest and SQLite schema.
Keep repairs and migrations external, except for slot-based coordinators.
Convert those on first pause without moving running projects or adding a command.
Keep unrelated integrations outside the core. For vendored browser assets,
[verify permissive licensing](THIRD_PARTY_NOTICES.md) for the entire bundle.

Search for existing helpers first. Follow the [test guidance](README.md#development),
including adjacent modules for shared helpers and both suites for broad fixture
changes. Report local checks and pending CI. Put generated output in ignored
`experiments/` directories.

Keep skills self-contained. When delegating to another skill, require a complete
read of its installed `SKILL.md`. Resolve helper paths from the skill's real
location so source and installed symlinks both work.
