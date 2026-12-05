# 033 The sandbox's settings are given twice: to the workshop's entry, and as variables to the MCP server

class:      awkward
doing:      the sandbox of iteration 7, which the workshop uses for a project's check and Kindling's MCP server uses for the tool `run`. Both need the same settings: the deployment's data directory, which a command may not read, the paths named back, the `PATH` of a command.
expected:   to name them once, in the deployment file, and have both read them. `docs/mcp.md` says that a server that the plugin starts gets nothing of the deployment's environment (MCP-7) and only what `env` names, and that `env` is a map of strings.
got:        the workshop reads its settings from its entry, typed (`data`, `readable`, `path`, `limit`); the server reads `KINDLING_DATA`, `KINDLING_READABLE`, `KINDLING_PATH` and `KINDLING_RUN_LIMIT` from the variables of `env`, as strings, a list divided by `:`. Nothing ties the two: a deployment can deny one data directory to the checks and another to the worker's commands. The server also cannot see the `mcp` entry's own `timeout`, so it cannot refuse a command's limit that is longer than the call's; `agent.yml` says so in a comment.
workaround: both in `agent.yml` and `repositories.example.yml`, and the tests' patch writes both from one value (`tests/conftest.py`, `workshop` and `shell`); `main` in `src/kindling/shell.py` reads the variables (`# friction 033`).
easier if:  an entry of the deployment could hand a setting of another entry, or of its own `timeout`, to the server that it starts.
