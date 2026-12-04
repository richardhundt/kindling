# Friction

One note for each thing that was awkward, missing, wrong or surprising while building Kindling on Tinderbox. A note is a finding, not a design: it says what happened, and whoever reads it decides what Tinderbox does about it.

## The form

A file `NNN-a-few-words.md`, numbered in the order found:

```markdown
# 003 A consumer cannot add a route of its own

class:      blocker | awkward | docs | surprise
doing:      what I was building, in a sentence
expected:   what I thought would work, and where I read it (a document and its section, or "nowhere")
got:        what happened: the error as it was printed, or what was missing
workaround: what I did instead, with the file and line; or "none: stopped here"
easier if:  one sentence on what would have made it easy. Not a design.
```

## The four classes

| Class | When | What the builder does |
|---|---|---|
| `blocker` | The only way on is to change Tinderbox, to import something that Tinderbox does not export, to copy Tinderbox's code, or to take a workaround that the rest of the app would be built around | Writes the note, **stops**, and reports |
| `awkward` | It works, with more code or a detour that stays in one place | Takes the detour, marks it in the code with the note's number, goes on |
| `docs` | The documents did not answer, or said something that is not so, and the source or an example had to be read | Writes down which question and where the answer was, goes on |
| `surprise` | It worked, and not as expected: a name, a default, an error's words, an order | Writes it down, goes on |

Three notes of the class `awkward` about one part of Tinderbox are a `blocker` together: stop and report.

## What a note is not

- Not a bug of Kindling's own. Those are fixed.
- Not a wish for a feature that nothing in the iteration needed.
- Not a place for a workaround's code: that is in the source, marked `# friction 003`.

## The notes

| Note | Class | Title | What came of it (Claude, after checking) |
|---|---|---|---|
| [001](001-no-way-from-a-charter-to-a-document.md) | docs | No document says how a charter becomes a protocol document | Answered in Tinderbox, 2026-12-03: `python -m tinderbox.runtime compile work.charter` (`docs/runtime.md`, RUNTIME-11). It writes this project's document to the byte; `protocols/compile.py` is still here. |
| [002](002-the-form-of-a-filled-template-is-not-written.md) | docs | The JSON form of a filled template is written nowhere | Answered in Tinderbox, 2026-12-03: an example beside `POST /messages` in `docs/runtime.md`. |
| [003](003-a-person-follows-only-the-messages-of-its-role.md) | awkward | A person's page can follow only the messages of its own role | Open: Richard's to decide. |
| [004](004-readiness-is-held-by-the-page-alone.md) | awkward | "A task is ready" has no place but the page | By design: only the record decides what a role may send. The rule is Kindling's, for a role that reads the graph and assigns. |
| [005](005-a-person-signs-in-with-a-made-key.md) | surprise | A person made by the operator's commands signs in with 32 random bytes | Open: a small choice of Richard's. |
| [006](006-a-quoted-value-in-a-list-finds-nothing.md) | surprise | A quoted value in a list's condition finds nothing | Answered in Tinderbox, 2026-12-03: a quoted value is read in a list and in a group (`docs/knowledge.md`, FIND-9). Outside both, quotes are part of the value, as in PostgREST. The page still lists its ids bare. |
