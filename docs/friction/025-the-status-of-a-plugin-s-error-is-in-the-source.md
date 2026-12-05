# 025 Which status the error of a plugin's route gets is written in the source

class:      docs
doing:      `GET /workspaces/{task}/patch`: 403 for a role that has no record of the task, 404 for a task with no workspace, each with a class and a name.
expected:   `docs/server.md`, the table of statuses, and `docs/plugins.md`, "A route of a plugin is behind a token when it takes `Seen`, `Admin` or `Caller`".
got:        the table names Tinderbox's own errors (`Refused`, `NotFound`, ...) and says that the body is `{"error": the name, "why": ...}`. That a plugin's own error class gets a status by its base class, a `PermissionError` 403, a `LookupError` that is a `NotFound` 404, a `ValueError` 422, "the nearest class in its own line of classes", is in `src/tinderbox/rest/errors.py` alone. `kindling.parts` borrowed the gate's `Refused` instead.
workaround: `NotOfTheTask(PermissionError)` and `NoWorkspaceYet(NotFound)` in `src/kindling/workspaces.py` (`# friction 025`).
easier if:  `docs/server.md` said that the statuses go by base class, so a plugin's error with its own name is answered as its base is.
