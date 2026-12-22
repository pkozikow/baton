---
name: baton-gdoc
description: >-
  Share a Markdown project artifact as a Google Doc and keep the Markdown as its
  Git archive: link, pull, push Mermaid diagrams, and recover from refusals.
argument-hint: "[link|pull|push|unlink] [artifact-path]"
disable-model-invocation: true
---

# Google Doc archives

Use this skill before linking a project artifact to a Google Doc, and before
relying on or changing an artifact that `baton status --json` lists under
`gdoc_links`. Take each link's path and Doc URL from there. If status reports
`gdoc_links_error`, pause Markdown edits until the link records are repaired and
verified. A Doc header without a matching record also needs investigation.

`baton gdoc` needs the `gws` CLI, signed in with Docs and Drive access, and
`mmdc` (Mermaid CLI) to render diagrams. A missing tool fails with a message
naming the fix; nothing else in Baton needs either.

## Rules

1. **Text flows Doc → Markdown.** After linking, never edit the linked Markdown's
   text. `pull` overwrites it from the Doc; Git keeps every earlier version.
2. **Diagram source flows Markdown → Doc.** The Doc holds only a rendered image of
   each Mermaid block. A push applies to the entire file. Follow
   [Before every push](#before-every-push) even when editing one diagram.
3. **Baton is the archive, not the editor.** Edit Doc text and read or answer
   comments with `gws` directly (Docs `documents batchUpdate`; Drive `comments`
   and `replies`), then pull. Baton never edits the text of an existing Doc.

Each linked file starts with a one-line header comment naming the Doc. Every
Mermaid block carries a mark on the line before its fence:

- `<!-- baton-gdoc image=ID sha256=HASH -->` records the source hash at push time.
  It cannot detect later Doc edits. An image mark without a hash is unverified.
  Push replaces images with missing or changed hashes.
- `<!-- baton-gdoc placeholder=NAME -->`: pending. The Doc holds a paragraph whose
  whole text is `baton-gdoc-diagram-NAME` where the image goes.

Marks are the only part of a linked file to edit by hand, besides Mermaid source.

## Link

Link only when the user wants the artifact reviewed or edited in Google Docs.
From then on the Doc is the source of truth for its text.

- **Adopt an existing Doc:** `baton gdoc link PATH DOC_URL`. Unmarked Mermaid
  blocks are paired in order with unmarked Doc images. Adoption writes no Doc
  changes and adds no hashes. Run `baton gdoc push PATH --dry-run` after adoption
  and [verify the pairings](#before-every-push) before relying on them. The
  first push replaces **all** adopted diagrams without hashes, even untouched ones.
  If counts differ, link refuses and lists the images with nearby text. Mark
  blocks by hand (`image=ID`), commit and link again. Pull records leftover
  images such as screenshots as notes. For a Doc that still shows Mermaid as code,
  mark each block `placeholder=NAME`, put the placeholder paragraphs in the Doc,
  link, then follow the push checks below.
- **Create a Doc:** `baton gdoc link PATH [--title T]`. Imports the Markdown into
  a new Doc, prints its URL, records the link and automatically fills the new
  placeholders. If that fails, fix the cause and follow the push checks below.
  If recording fails, adopt the printed URL instead.
- **Unlink:** `baton gdoc unlink PATH` removes the header, marks and link and
  leaves the Doc alone. To start over on a Doc nobody has commented on, unlink and
  create again.

## Pull

`baton gdoc pull [PATH...] [--dry-run] [--no-push]` exports each linked Doc,
restores the Mermaid blocks where their images are, and commits one commit per
changed file. An unchanged Doc makes no commit. A refused link is skipped while
the others commit; the command then exits non-zero.

Pull when it matters, as when deciding to pull a repository's main branch:

- right after linking (the first pull rewrites formatting and brings in every
  edit made in the Doc so far; `--dry-run` shows the diff first);
- before relying on an archive;
- after changing the Doc yourself;
- at milestones such as plan approval or handoff.

Pull reports pending suggestions: suggested insertions are archived as ordinary
text and text suggested for deletion is still archived. Resolve suggestions in
the Doc when the archive must be exact.

## Change or add a diagram

- **Change:** edit the Mermaid block and commit the Markdown.
- **Add:** put a paragraph `baton-gdoc-diagram-NAME` in the Doc where the diagram
  belongs (lowercase letters, digits and hyphens; the editor's capitalised first
  letter is fine). Add the Mermaid block to the Markdown marked
  `placeholder=NAME` and commit. A pull between the steps
  places the pending block where the placeholder is.
- **Delete:** delete the image in the Doc and pull; the block is dropped. When
  the Doc has unmarked images, pull refuses instead: delete the block from the
  Markdown too, commit, pull.

## Before every push

Use a clean, committed Markdown file. Push checks the artifact checkout,
image IDs and unique placeholder paragraphs outside lists and tables.

1. Run `baton gdoc push PATH --dry-run` after committing and before each retry.
2. **Only for `unverified image`**, open the printed Doc URL in a browser.
   Locate the image by nearby text and compare its labels and connections
   with the Mermaid block at the listed line. If the pairing is unclear,
   confirm it before replacing the image. Correct wrong IDs without adding
   hashes, commit and preview again.
   **`source changed` and placeholders need no visual comparison.** Baton
   checks the recorded image ID or placeholder. Proceed to the comment check
   even without an image viewer.
3. List open Drive comments with `gws` (all pages) and check **every target**.
   Image replacement can detach comments. Inspect unclear threads in the Doc
   and address affected comments before pushing.
4. Run `baton gdoc push PATH`. Repeat the checks if the targets change.

## Refusals

Refusals that involve images list the Doc's unmarked images in order, each with
the text just before it. Verify each candidate before assigning its ID.
Repeat [the push checks](#before-every-push) before any retry.

| Message says | Do |
|---|---|
| Unmarked Mermaid block | Add a mark before the fence: `image=ID` or `placeholder=NAME`, commit |
| Several blocks marked the same | Make each mark unique, commit |
| Mermaid fence inside a blockquote, list item or indented block | Move the block to the top level, commit |
| Image no longer in the Doc and the Doc has unmarked images | Verify whether the image moved. Use its confirmed ID or remove the block for a confirmed deletion. Commit and pull |
| Placeholder missing from the Doc or appears several times | Add or fix the placeholder paragraph in the Doc, or delete the block and commit. After an interrupted push, mark only a verified replacement `image=ID` and commit |
| Image not alone in its own paragraph | Move the image to its own paragraph in the Doc, or delete the block and commit |
| Export and Doc image counts differ | Set the text-wrapped image's wrapping to "In line" in the Doc, pull again |
| Uncommitted or staged changes | Commit, unstage or discard them; remember rule 1 |
| Markdown or Doc changed during the pull | Pull again |
| Markdown or link changed during sync | Inspect the new version and repeat the preview and comment checks |
| Image not in the Doc; pull first | Pull and inspect the resulting marks |
| Fetch failed, or checkout behind origin | Retry when the remote is reachable; a checkout that cannot fast-forward needs the user. With `dedicated_artifacts_branch` on, push first publishes the shared checkout through a PR that Baton merges, so only a PR GitHub cannot merge or a fast-forward blocked by local files needs the user |
| Pull request publication failed | The commit stays local; it is retried by the next artifact commit or pull. Report it; never merge the PR yourself |
| Push: the Doc changed while the push ran | Nothing was written. Recheck changes and comments before retrying |
| Push: update may still have been applied | Verify which updates landed. Mark confirmed replacements `image=ID` without `sha256` and commit. Stop if uncertain |
| Push: the Doc was updated, commit failed | The file holds the new marks; fix the cause shown, then run the printed `baton artifacts commit` command |
| Several tabs | Not supported; use a single-tab Doc |
| Already linked | Unlink first, or use the existing link |

## Multi-branch projects

Shared artifacts belong to the parent. Workers do not pull, push, link or unlink
them; ask the parent through the blackboard, naming the file and what changed.
