# 023 How an MCP server reads the turn from `_meta` is written only in a test's server

class:      docs
doing:      `kindling.shell`, which finds the task of each call in the call's `_meta`.
expected:   `docs/mcp.md`, the table of the plugin, `meta(turn)`: "A server that owns a workspace for each task finds the task there." And MCP-3.
got:        the document says what the plugin puts in `_meta` (under `tinderbox`: `protocol`, `role`, `keys`) and not where a server written with `fastmcp` finds it. It is `ctx.request_context.meta`, a plain `dict` in `fastmcp` 4.2.7, not a Pydantic model as the MCP types have it; `tests/mcp/notes_server.py`, the tool `whoami`, reads it so, and `fastmcp/server/dependencies.py` says it is "the raw `_meta` block". `protocol` is the protocol's name (`Work`), not its hash as in an entry of the log or a turn.
workaround: `src/kindling/shell.py`, `Shell.workspace`, reads it as `notes_server.py` does.
easier if:  `docs/mcp.md` had the three lines of a server's tool that reads its turn, and said that `protocol` is the name.
