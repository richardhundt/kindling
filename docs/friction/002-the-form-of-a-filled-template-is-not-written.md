# 002 The JSON form of a filled template is written nowhere

class:      docs
doing:      sending `Assign` from the page, which has no Python and so no `Engine.fill`
expected:   the body of `POST /messages` in `docs/runtime.md`, "Over HTTP", or in the OpenAPI document: it says `{"transaction": {...}, "seed": null}` and "a filled template". `docs/fillers.md`, "The turn", shows a template (`message`, `keys`, `in`, `supply`) and not what it becomes when it is filled.
got:        the OpenAPI schema `Message.transaction` is `object` with any members. I found the form by calling flint-lang's `Engine.fill` from a shell: `{"protocol": ..., "message": ..., "keys": {...}, "out": {name: value for each of supply}}`; `in` is dropped.
workaround: the page builds that object itself, `ui/src/api.ts`, `fill()`, marked `// friction 002`.
easier if:  one example of a transaction in `docs/runtime.md` beside `POST /messages`, or a named model for it in the OpenAPI document.
