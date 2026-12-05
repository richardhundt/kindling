"""Kindling's MCP server: the files of one task's workspace, for the
worker's agent.  ``python -m kindling.shell``, which the deployment's
``mcp`` entry starts (``agent.yml``):

    - id: shell
      name: mcp
      config:
        roles: [Work/worker]
        module: kindling.shell
        prefix: shell
        env: {KINDLING_WORKSPACES: .data/workspaces, KINDLING_DATA: .data}

Its tools list, read and write the files of a workspace and show what
changed since the workspace began; ``run`` runs a shell command in the
workspace, confined by ``kindling.sandbox``.  On a machine without the
sandbox there is no ``run``, and nothing else runs a command.  No tool names a
task: which task a call is for is in the call's ``_meta``, where
Tinderbox's ``mcp`` plugin puts the turn's protocol, role and keys
(``docs/mcp.md``, MCP-3).  A path is taken from the root of the workspace,
and one that leaves it, or reaches into git's own files, is refused.

The server does not inherit the deployment's environment (MCP-7):
``KINDLING_WORKSPACES`` is the directory of the workspaces, given under
``env``, and taken from the directory that the server runs in, which is the
deployment's.  So is what the sandbox needs: ``KINDLING_DATA``, the
deployment's data directory, which a command may not read; and, if the
deployment names them, ``KINDLING_READABLE``, the paths that a command may
read again although they are under the home or the data directory, divided
by ``:``; ``KINDLING_PATH``, the ``PATH`` of a command; and
``KINDLING_RUN_LIMIT``, the seconds that a command may take, which must be
fewer than the ``mcp`` entry's ``timeout``.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError

from kindling.sandbox import PATH, Place, Sandbox, user_home
from kindling.workspace import Directory, Git, Workspace, WorkspaceError

VARIABLE = "KINDLING_WORKSPACES"
DATA = "KINDLING_DATA"
READABLE = "KINDLING_READABLE"
COMMAND_PATH = "KINDLING_PATH"
RUN_LIMIT = "KINDLING_RUN_LIMIT"
LIMIT = 30.0
"""The seconds that one command may take, unless the deployment says
otherwise: fewer than the 60 that the ``mcp`` entry gives a call."""
LISTED = 500
"""The most files that one listing gives."""


class Refused(ToolError):
    """What a tool refuses: the model is told the message, and may go on."""


class NotATurnOfWork(Refused):
    """A call whose ``_meta`` names no task of ``Work``."""


class OutsideWorkspace(Refused):
    """A path that leaves the workspace, or reaches into git's files."""


class NotAFile(Refused):
    """A path that is no file of the workspace."""


class NoDirectory(RuntimeError):
    """The server was started with no directory of workspaces, or no data directory."""


class Shell:
    """The tools, over the workspaces under one directory.  One step for
    each thing that a subclass might change: which workspace a call is for,
    where a path leads, and each tool."""

    def __init__(self, directory: Directory, sandbox: Sandbox, limit: float) -> None:
        self.directory = directory
        self.sandbox = sandbox
        self.limit = limit

    def workspace(self, ctx: Context) -> Workspace:
        """The workspace of the task whose turn makes the call."""
        # A plain dict in fastmcp 4, as tests/mcp/notes_server.py reads it.
        # friction 023
        meta = ctx.request_context.meta if ctx.request_context is not None else None
        turn: dict[str, Any] = dict((meta or {}).get("tinderbox") or {})
        task = (turn.get("keys") or {}).get("taskId")
        if turn.get("protocol") != "Work" or not isinstance(task, str):
            raise NotATurnOfWork(f"this call is not made in a turn of a task of Work: its _meta says {turn or 'nothing'}")
        try:
            return self.directory.open(task)
        except WorkspaceError as error:
            raise Refused(str(error)) from None

    def path(self, workspace: Workspace, given: str) -> Path:
        """Where *given* leads in the workspace.  A path that leaves it,
        through ``..``, from the root of the disk or by a link, or that
        reaches into ``.git``, is refused."""
        root = Path(workspace.tree).resolve()
        target = (root / given).resolve()
        if not target.is_relative_to(root):
            raise OutsideWorkspace(f"'{given}' is outside the workspace: give a path inside it, such as 'docs/notes.md'")
        if ".git" in target.relative_to(root).parts:
            raise OutsideWorkspace(f"'{given}' is git's own: the workspace's files are everything else")
        return target

    def list_files(self, ctx: Context, path: str = ".") -> list[str]:
        """The files of the workspace under *path*, each by its path from the root of the workspace."""
        workspace = self.workspace(ctx)
        root = Path(workspace.tree).resolve()
        start = self.path(workspace, path)
        found: list[str] = []
        for directory, directories, files in os.walk(start):
            directories[:] = sorted(one for one in directories if one != ".git")
            found.extend(str((Path(directory) / one).relative_to(root)) for one in sorted(files) if one != ".git")
            if len(found) >= LISTED:
                break
        return found[:LISTED]

    def read_file(self, ctx: Context, path: str) -> str:
        """The text of one file of the workspace."""
        target = self.path(self.workspace(ctx), path)
        if not target.is_file():
            raise NotAFile(f"'{path}' is no file of the workspace")
        return target.read_text(encoding="utf-8", errors="replace")

    def write_file(self, ctx: Context, path: str, text: str) -> str:
        """Write *text* to one file of the workspace, in place of what it had; the directories that it needs are made."""
        target = self.path(self.workspace(ctx), path)
        if target.is_dir():
            raise NotAFile(f"'{path}' is a directory of the workspace")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return f"wrote {len(text)} characters to {path}"

    def changes(self, ctx: Context) -> str:
        """What changed in the workspace since it began, as a diff: the files that were written, added and removed."""
        workspace = self.workspace(ctx)
        tree = Git(Path(workspace.tree))
        # A index of its own, so that the worktree's index is not touched.
        with tempfile.TemporaryDirectory() as scratch:
            index = {"GIT_INDEX_FILE": str(Path(scratch) / "index")}
            tree.run("add", "-A", extra=index)
            return tree.out("diff", "--cached", workspace.base, extra=index) or "nothing changed"

    async def run(self, ctx: Context, command: str) -> str:
        """Run a shell command in the workspace, with /bin/sh, and get its exit status and what it printed.

        The command runs in the root of the workspace. It can read and write the workspace's files, and a
        home and a temporary directory of its own; it cannot write anywhere else, has no network, and
        cannot read the user's home directory. It gets no input. It has a time limit, at which it is ended
        with every process that it started, and only the end of a long output comes back."""
        workspace = self.workspace(ctx)
        place = Place(workspace=Path(workspace.tree), scratch=self.directory.scratch(workspace.task), repository=Path(workspace.repository))
        ran = await self.sandbox.run(command, place, self.limit)
        return ran.said()


def server(directory: Directory, sandbox: Sandbox, limit: float = LIMIT) -> FastMCP:
    """The server with the tools of a ``Shell`` over *directory*.  ``run``
    is one of them only when this machine has the sandbox."""
    shell = Shell(directory, sandbox, limit)
    made = FastMCP("kindling-shell")
    for tool in (shell.list_files, shell.read_file, shell.write_file, shell.changes):
        made.tool(tool)
    if sandbox.available():
        made.tool(shell.run)
    return made


def required(name: str) -> Path:
    given = os.environ.get(name)
    if not given:
        raise NoDirectory(f"{name} is not set: the mcp entry gives it under env")
    return Path(given).resolve()


def main() -> None:
    # The sandbox's settings come as variables, and the workshop has its own copy in its entry.
    # friction 033
    directory = Directory(required(VARIABLE))
    readable = [Path(one).resolve() for one in os.environ.get(READABLE, "").split(":") if one]
    sandbox = Sandbox(home=user_home(), denied=[required(DATA), directory.root], readable=readable, path=os.environ.get(COMMAND_PATH, PATH))
    server(directory, sandbox, float(os.environ.get(RUN_LIMIT, LIMIT))).run(show_banner=False)


if __name__ == "__main__":
    sys.exit(main())
