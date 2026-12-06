# 037 `DispatchResult` fields and `McpTools` subclassing details are in the source

class:      docs
doing:      Subscribing `Workshop` to `DispatchFinished` for automatic pass continuation and subclassing `McpTools` as `ShellMcp`.
expected:   `docs/host.md` and `docs/runtime.md` would list the keys of `DispatchResult` and `SubmitResult`, and `docs/mcp.md` would say whether `McpTools` is generic over `McpConfig` and how `toolset` builds the subprocess environment.
got:        `docs/host.md` mentions `DispatchResult["submitted"]` and `DispatchResult["failed"]` without listing the full `TypedDict` (`cause`, `protocol`, `role`, `keys`, `attempt`, `submitted`, `failed`) or `SubmitResult` (`outcome`, `offset`, `delivery`); `docs/mcp.md` shows `class McpTools(Plugin[McpConfig])` without describing how a subclass adds config fields or supplies `env`. Read `src/tinderbox/host/dispatch.py`, `src/tinderbox/host/host.py`, `src/tinderbox/runtime/signals.py`, and `src/tinderbox/mcp/plugin.py` to check.
workaround: Used only exported names from `tinderbox.host`, `tinderbox.runtime`, and `tinderbox.mcp`.
easier if:  `docs/host.md` had a table of `DispatchResult` and `SubmitResult` fields and `docs/mcp.md` noted how subclasses extend `McpConfig` and override `toolset`.
