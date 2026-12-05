# 021 What a part is, and the members of its state, are read from firebox's source

class:      docs
doing:      the list of the parts in `kindling.parts:Parts`: each part's id, what it is (its class), its state, and for a failed part its error.
expected:   firebox's `docs/kernel.md`, "Changing a running group": "`group.states()` returns the state of each plugin. For a pending plugin it also returns the services that the plugin waits for. For a failed plugin it also returns the error." And "A plugin and its context": "`ctx.home` The group that the plugin is in."
got:        the document does not say what `states()` gives: a dict of the id to a `Standing`, whose members are `state`, `waits` and `error` (`src/firebox/kernel.py`, `Standing`). Nor how a plugin learns what the plugin under an id is: `Group.plugins`, a dict of the id to the plugin, is in the source (`Group.__init__`, and the supervisor reads it, `supervisor.py`, `_restart`) and in no document. The entry's `name` (`function`, `runtime`) is not kept at all, so the page shows the class.
workaround: `src/kindling/parts.py` reads `ctx.home.plugins[id]` for the class and `Standing.state`, `.waits` and `.error` (`# friction 021`).
easier if:  the reference named `Group.plugins` and the members of `Standing`.
