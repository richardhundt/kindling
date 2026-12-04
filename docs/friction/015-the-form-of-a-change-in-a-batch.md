# 015 The form of a change in `POST /batch` is not in a document

class:      docs
doing:      the import of a project's makeup (`src/kindling/makeup.py`), which writes every component, document, section and link of a project in one batch, whole or not at all, through the HTTP surface
expected:   the body of `POST /batch` in `docs/server.md`, "The HTTP surface": its row says "A list of changes, whole or not at all: `put`, `patch`, `merge`, `delete`, `link`, `unlink`", and nothing of what one change looks like.
got:        I read `src/tinderbox/rest/knowledge.py` and `src/tinderbox/knowledge/model.py`: a change is an object with `op`, and `put` has `type` and `properties` (the identity among them), `delete` has `type` and `id`, `link` and `unlink` have `source`, `type` and `target`, each end `{type, id}`. The OpenAPI document of a running deployment has the same as named models (REST-11), which I found after.
workaround: none; the import sends that form.
easier if:  one example of a batch in `docs/server.md` beside the row, as `docs/runtime.md` now has for `POST /messages`.
