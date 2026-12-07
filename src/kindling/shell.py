"""Workspace MCP server exposing file and shell tools to worker and resolver agents.

Started over stdio by ``ShellMcp`` (``python -m kindling.shell``, configured in
``agent.yml``):

    - id: shell
      name: kindling.shell:ShellMcp
      config:
        roles: [Work/worker]
        module: kindling.shell
        prefix: shell
        run_limit: 30

Exposes tools to list, read, and write workspace files and inspect diffs since
the base commit. When Docker is available, also exposes ``run`` to execute
commands via ``docker exec`` inside the container started by ``Workshop`` for
the active dispatch (``kindling.sandbox``). When Docker is unavailable, ``run``
is omitted and no host command executes.

No tool accepts a task ID parameter: the target task or integration batch is
read from ``_meta["tinderbox"]`` (injected by Tinderbox's ``mcp`` plugin per
``docs/mcp.md``, MCP-3). All paths resolve relative to the workspace root;
paths escaping the workspace or touching ``.git`` are rejected.

``ShellMcp`` subclasses ``tinderbox.mcp.McpTools`` and reads ``WorkshopInfo``
to inject ``KINDLING_WORKSPACES``, ``KINDLING_DOCKER``, and
``KINDLING_RUN_LIMIT`` automatically without duplicating settings in YAML.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Self

from fastmcp import Context as McpContext, FastMCP
from fastmcp.exceptions import ToolError
from firebox import Context as PluginContext
from pydantic import Field, model_validator

from tinderbox.mcp import McpConfig, McpTools
from tinderbox.runtime import Toolsets

from kindling.sandbox import DOCKER, Containers, NotStarted, deployment_of
from kindling.workshop import WorkshopInfo
from kindling.workspace import Directory, Git, Workspace, WorkspaceError, batch_workspace_id, parse_pass_id

VARIABLE = "KINDLING_WORKSPACES"
PROGRAM = "KINDLING_DOCKER"
RUN_LIMIT = "KINDLING_RUN_LIMIT"
LIMIT = 30.0
"""Default per-command timeout in seconds (must stay below the MCP call timeout)."""
LISTED = 500
"""Maximum number of file paths returned by ``list_files``."""


class Refused(ToolError):
    """Tool-level refusal surfaced to the model as a recoverable error."""


class NotATurnOfWork(Refused):
    """Raised when ``_meta`` does not identify an active ``Work`` or ``Integrate`` turn."""


class OutsideWorkspace(Refused):
    """Raised when a requested path escapes the workspace root or enters ``.git``."""


class NotAFile(Refused):
    """Raised when a requested path does not point to a regular workspace file."""


class NoDirectory(RuntimeError):
    """Raised on startup when ``KINDLING_WORKSPACES`` is not set."""


class ShellMcpConfig(McpConfig):
    """Configuration for ``ShellMcp``, adding ``run_limit`` (< ``timeout``)."""

    run_limit: float = Field(default=LIMIT, gt=0)

    @model_validator(mode="after")
    def limit_within_timeout(self) -> Self:
        if self.run_limit >= self.timeout:
            raise ValueError(f"run_limit ({self.run_limit:g}s) must be less than timeout ({self.timeout:g}s)")
        return self


class ShellMcp(McpTools[ShellMcpConfig]):
    """``McpTools`` subclass that wires ``WorkshopInfo`` (workspace directory,
    Docker binary, and ``run_limit``) into the ``kindling.shell`` stdio server."""

    needs = (Toolsets, WorkshopInfo)

    def env(self, ctx: PluginContext) -> dict[str, str]:
        workshop = ctx.get(WorkshopInfo)
        return {
            **super().env(ctx),
            VARIABLE: str(workshop.directory),
            PROGRAM: workshop.docker,
            RUN_LIMIT: str(self.config.run_limit),
        }


class Shell:
    """MCP tool implementation operating on workspaces under a ``Directory``.

    Subclasses can override ``workspace``, ``path``, or individual tools to
    customize confinement or behavior.
    """

    def __init__(self, directory: Directory, containers: Containers, limit: float) -> None:
        self.directory = directory
        self.containers = containers
        self.limit = limit

    def workspace(self, ctx: McpContext) -> Workspace:
        """Resolve the open ``Workspace`` for the ``Work`` task or ``Integrate``
        batch named in *ctx*'s request metadata."""
        # FastMCP 4 exposes request_context.meta as a plain dict (friction 023).
        meta = ctx.request_context.meta if ctx.request_context is not None else None
        turn: dict[str, Any] = dict((meta or {}).get("tinderbox") or {})
        protocol = turn.get("protocol")
        keys = turn.get("keys") or {}
        if protocol == "Work" and isinstance(keys.get("passId"), str):
            try:
                task, _ = parse_pass_id(keys["passId"])
                return self.directory.open(task)
            except WorkspaceError as error:
                raise Refused(str(error)) from None
        if protocol == "Integrate" and isinstance(keys.get("batchId"), str):
            try:
                return self.directory.open(batch_workspace_id(keys["batchId"]))
            except WorkspaceError as error:
                raise Refused(str(error)) from None
        raise NotATurnOfWork(f"this call is not made in a turn of Work or Integrate: its _meta says {turn or 'nothing'}")

    def path(self, workspace: Workspace, given: str) -> Path:
        """Resolve *given* inside *workspace*, rejecting paths that escape the
        workspace root (via ``..``, absolute paths, or symlinks) or enter ``.git``."""
        root = Path(workspace.tree).resolve()
        target = (root / given).resolve()
        if not target.is_relative_to(root):
            raise OutsideWorkspace(f"'{given}' is outside the workspace: give a path inside it, such as 'docs/notes.md'")
        if ".git" in target.relative_to(root).parts:
            raise OutsideWorkspace(f"'{given}' is git's own: the workspace's files are everything else")
        return target

    def list_files(self, ctx: McpContext, path: str = ".") -> list[str]:
        """List workspace files under *path*, relative to the workspace root (up to ``LISTED``)."""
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

    def read_file(self, ctx: McpContext, path: str) -> str:
        """Read and return the UTF-8 text of the workspace file at *path*."""
        target = self.path(self.workspace(ctx), path)
        if not target.is_file():
            raise NotAFile(f"'{path}' is no file of the workspace")
        return target.read_text(encoding="utf-8", errors="replace")

    def write_file(self, ctx: McpContext, path: str, text: str) -> str:
        """Write *text* to the workspace file at *path*, creating parent directories as needed."""
        target = self.path(self.workspace(ctx), path)
        if target.is_dir():
            raise NotAFile(f"'{path}' is a directory of the workspace")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return f"wrote {len(text)} characters to {path}"

    def changes(self, ctx: McpContext) -> str:
        """Return a unified git diff of all changes since the workspace's base commit."""
        workspace = self.workspace(ctx)
        tree = Git(Path(workspace.tree))
        # Use a temporary index file so the worktree's real git index stays untouched.
        with tempfile.TemporaryDirectory() as scratch:
            index = {"GIT_INDEX_FILE": str(Path(scratch) / "index")}
            tree.run("add", "-A", extra=index)
            return tree.out("diff", "--cached", workspace.base, extra=index) or "nothing changed"

    async def run(self, ctx: McpContext, command: str) -> str:
        """Run a shell command with ``/bin/sh`` inside this task's isolated Linux container and return its exit status and output tail.

        The command runs as a non-root user with the workspace root as its working
        directory and no stdin or network access. It can read and write workspace
        files and an in-memory ``/tmp`` (also ``HOME``), and can read (but not write)
        the base repository and container image. Memory, process count, CPU, and
        wall-clock time are strictly capped; exceeding the timeout kills all
        processes in the container. Only the trailing bytes of long output are returned.
        """
        workspace = self.workspace(ctx)
        container_kind = "resolve" if workspace.kind == "integrate" else "work"
        try:
            ran = await self.containers.run(self.containers.name(container_kind, workspace.task), command, Path(workspace.tree), self.limit)
        except NotStarted as error:
            raise Refused(f"{error}: this turn has no container to run commands in") from None
        return ran.said()


def server(directory: Directory, containers: Containers, limit: float = LIMIT) -> FastMCP:
    """Create the ``kindling-shell`` FastMCP server over *directory*, registering
    ``run`` only when Docker is available."""
    shell = Shell(directory, containers, limit)
    made = FastMCP("kindling-shell")
    for tool in (shell.list_files, shell.read_file, shell.write_file, shell.changes):
        made.tool(tool)
    if containers.available():
        made.tool(shell.run)
    return made


def required(name: str) -> Path:
    given = os.environ.get(name)
    if not given:
        raise NoDirectory(f"{name} is not set: the mcp entry gives it under env")
    return Path(given).resolve()


def main() -> None:
    directory = Directory(required(VARIABLE))
    containers = Containers(deployment_of(directory.root), os.environ.get(PROGRAM, DOCKER))
    server(directory, containers, float(os.environ.get(RUN_LIMIT, LIMIT))).run(show_banner=False)


if __name__ == "__main__":
    sys.exit(main())
