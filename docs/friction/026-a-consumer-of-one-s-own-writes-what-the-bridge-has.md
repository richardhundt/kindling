# 026 A consumer of the deployment's own writes its place, its set-aside entries and its retry from nothing

class:      awkward
doing:      the second question of iteration 5: can a plugin of a deployment's own follow the log from where it left off, and is it asked again for an entry that it failed to apply?
expected:   `docs/runtime.md`, "The consumers of the log", and `docs/bridge.md`.
got:        yes, but only by what the plugin writes itself. The runtime "asks nothing of a consumer by itself" (CONSUMER-1): the port is three methods for the operator, `position`, `retry` and `rewind`. Keeping the place, reading from it, setting an entry aside, trying again at a start, and waking a reader are each the consumer's. The bridge has all of it (`Bridge.run`, its mark with a digest, BRIDGE-4 to 7), and none of it is a piece that another consumer can use. The log's four functions block, so a plugin calls them in a thread (`docs/log.md`, "What the port does not have"). So "asked again" means: by the operator over `POST /consumers/{name}/retry`, and at each start if the consumer does it.
workaround: `TaskWorkspaces` in `src/kindling/workspaces.py`: about eighty lines that keep a place in `place.json` beside the workspaces, read the log in batches in a thread, set aside what a workspace or the knowledge base refuses, retry at its start, and rewind. It keeps no digest, so a place of another log is not noticed.
easier if:  the loop of a consumer (a place, a batch, the set-aside list, the retry at start) were a class of the runtime that a consumer gives one step, `apply(entry)`.
