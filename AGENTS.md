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
Keep unrelated integrations outside the core.

The Python runtime has no dependencies beyond the standard library; keep it that way.
The only deliberate exception is the browser assets of `baton web`, vendored under
`baton/web/static/vendor/` with their licenses (see `THIRD_PARTY_NOTICES.md`); any
new or updated vendored asset must be permissively licensed, including everything it
bundles.

Search for existing helpers first. Run tests targeted to the changed modules or
behavior locally, expanding to adjacent modules when shared helpers change. Leave
routine full-suite runs to CI. Run the full suite locally for major or cross-cutting
changes, test harness or broad shared-fixture changes, explicit user requests, or
diagnosis that requires it.
A commit or task completion alone does not require a local full run.
Report which checks ran and any CI results still pending.
Keep [behavioral eval results](evals/README.md#store-and-share-results) in
the runner's persistent local state directory. Keep traces and generated
summaries out of Git. Commit only reviewed, sanitized baseline scorecards
and record significant findings in project validation reports.
Put other generated output in ignored `experiments/` directories.

Keep skills self-contained. When delegating to another skill, require a complete
read of its installed `SKILL.md`. Resolve helper paths from the skill's real
location so source and installed symlinks both work.
