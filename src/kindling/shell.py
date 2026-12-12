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
import re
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

from kindling.sandbox import DOCKER, HEAD_CAP, Containers, NotStarted, deployment_of
from kindling.slice import base_slice_id
from kindling.workshop import WorkshopInfo
from kindling.workspace import Directory, Git, Workspace, WorkspaceError, batch_workspace_id, parse_pass_id, slice_workspace_id

VARIABLE = "KINDLING_WORKSPACES"
PROGRAM = "KINDLING_DOCKER"
RUN_LIMIT = "KINDLING_RUN_LIMIT"
READ_ONLY = "KINDLING_READ_ONLY"
LIMIT = 30.0
"""Default per-command timeout in seconds (must stay below the MCP call timeout)."""
LISTED = 500
"""Maximum number of file paths returned by ``list_files``."""
READ_LINES = 200
"""Default maximum number of lines returned per ``read_file`` call."""
READ_CHARS = 16_000
"""Hard character cap per ``read_file`` call to prevent context window blowups."""
GREP_MATCHES = 50
"""Maximum number of matching lines returned per ``grep_files`` call."""
_SKIP_DIRS = frozenset({".git", "__pycache__", ".venv", "node_modules", ".pytest_cache"})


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
    """Configuration for ``ShellMcp``, adding ``run_limit`` (< ``timeout``) and ``read_only``."""

    run_limit: float = Field(default=LIMIT, gt=0)
    read_only: bool = False
    """When ``True``, expose only read-only tools (``list_files``, ``grep_files``, ``read_file``)."""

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
            READ_ONLY: "1" if self.config.read_only else "0",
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
        self._run_seq = 0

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
        if protocol == "Slice" and isinstance(keys.get("sliceId"), str):
            try:
                return self.directory.open(slice_workspace_id(base_slice_id(keys["sliceId"])))
            except WorkspaceError as error:
                raise Refused(str(error)) from None
        raise NotATurnOfWork(f"this call is not made in a turn of Work, Integrate, or Slice: its _meta says {turn or 'nothing'}")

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
        if not start.exists():
            return [f"error: '{path}' does not exist in the workspace"]
        if start.is_file():
            return [str(start.relative_to(root))]
        found: list[str] = []
        for directory, directories, files in os.walk(start):
            directories[:] = sorted(one for one in directories if one != ".git")
            found.extend(str((Path(directory) / one).relative_to(root)) for one in sorted(files) if one != ".git")
            if len(found) >= LISTED:
                break
        return found[:LISTED]

    def read_file(self, ctx: McpContext, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        """Read a bounded, line-numbered slice of the workspace file at *path*.

        Returns at most ``READ_LINES`` lines and ``READ_CHARS`` characters per
        call so large docs or source files cannot overflow the context window.
        Pass ``start_line`` and optional ``end_line`` (1-based, inclusive) to
        inspect subsequent sections.
        """
        target = self.path(self.workspace(ctx), path)
        if not target.is_file():
            return f"error: '{path}' is not a file in the workspace (call list_files or grep_files to check the path)"
        if start_line < 1:
            start_line = 1
        if end_line is not None and end_line < start_line:
            return f"error: end_line ({end_line}) must be >= start_line ({start_line})"
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(lines)
        if total == 0:
            return f"# {path}: empty file (0 lines)"
        if start_line > total:
            return f"# {path}: start_line {start_line} is past end of file ({total} lines)"
        stop = min(total, end_line if end_line is not None else start_line + READ_LINES - 1)
        if stop - start_line + 1 > READ_LINES:
            stop = start_line + READ_LINES - 1

        out: list[str] = []
        chars = 0
        shown_end = start_line - 1
        for lineno in range(start_line, stop + 1):
            formatted = f"{lineno}: {lines[lineno - 1]}"
            if out and chars + len(formatted) + 1 > READ_CHARS:
                break
            out.append(formatted)
            chars += len(formatted) + 1
            shown_end = lineno

        header = f"# {path}: lines {start_line}-{shown_end} of {total}"
        body = "\n".join(out)
        if shown_end < total:
            remaining = total - shown_end
            return f"{header}\n{body}\n... ({remaining} more lines; call read_file({path!r}, start_line={shown_end + 1}) to continue)"
        return f"{header}\n{body}"

    def grep_files(self, ctx: McpContext, pattern: str, path: str = ".") -> str:
        """Search workspace files under *path* for *pattern* (regex with literal fallback).

        Returns up to ``GREP_MATCHES`` matches formatted as ``file:line: text``.
        Use this before ``read_file`` to locate exact symbols and line numbers.
        """
        workspace = self.workspace(ctx)
        root = Path(workspace.tree).resolve()
        start = self.path(workspace, path)
        if not pattern:
            return "error: pattern must not be empty"
        try:
            regex = re.compile(pattern)
        except re.error:
            regex = re.compile(re.escape(pattern))

        targets: list[Path] = []
        if start.is_file():
            targets.append(start)
        elif start.is_dir():
            for directory, directories, files in os.walk(start):
                directories[:] = sorted(d for d in directories if d not in _SKIP_DIRS)
                for fname in sorted(files):
                    if fname == ".git":
                        continue
                    targets.append(Path(directory) / fname)
        else:
            return f"error: '{path}' does not exist in the workspace (call list_files to inspect available paths)"

        matches: list[str] = []
        total_matches = 0
        for file_path in targets:
            try:
                raw = file_path.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:4096]:
                continue
            rel = str(file_path.relative_to(root))
            for lineno, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
                if regex.search(line):
                    total_matches += 1
                    if len(matches) < GREP_MATCHES:
                        snippet = line.strip()[:200]
                        matches.append(f"{rel}:{lineno}: {snippet}")

        if not matches:
            return f"no matches for {pattern!r} under {path!r}"
        header = f"{total_matches} match(es) for {pattern!r}"
        if total_matches > GREP_MATCHES:
            header += f" (showing first {GREP_MATCHES}; narrow path or pattern)"
        return header + "\n" + "\n".join(matches)

    def edit_file(self, ctx: McpContext, path: str, target: str, replacement: str) -> str:
        """Replace a single unique occurrence of *target* in *path* with *replacement*.

        Prefer this over ``write_file`` for modifying existing files. Returns an
        error description (rather than failing the turn) if *target* is missing
        or matches more than once so you can adjust context lines and retry.
        """
        file_path = self.path(self.workspace(ctx), path)
        if not file_path.is_file():
            return f"error: '{path}' does not exist in the workspace (use write_file to create new files)"
        if not target:
            return "error: target must be a non-empty exact snippet from the file"
        content = file_path.read_text(encoding="utf-8")
        count = content.count(target)
        if count == 0:
            return f"error: target snippet not found in '{path}'; call read_file({path!r}, start_line=...) to verify exact whitespace"
        if count > 1:
            return f"error: target snippet matched {count} times in '{path}'; include more surrounding lines to make it unique"
        updated = content.replace(target, replacement, 1)
        file_path.write_text(updated, encoding="utf-8")
        old_lines = target.count("\n") + 1
        new_lines = replacement.count("\n") + 1
        return f"edited {path} ({old_lines} lines -> {new_lines} lines)"

    def write_file(self, ctx: McpContext, path: str, text: str) -> str:
        """Write *text* to the workspace file at *path*, creating parent directories as needed."""
        target = self.path(self.workspace(ctx), path)
        if target.is_dir():
            raise NotAFile(f"'{path}' is a directory of the workspace")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return f"wrote {len(text)} characters to {path}"

    def changes(self, ctx: McpContext, path: str = ".") -> str:
        """Return a unified git diff of changes since the workspace's base commit.

        Pass optional *path* (relative to the workspace root, default ``"."``)
        to scope the diff to a specific file or directory.
        """
        workspace = self.workspace(ctx)
        root = Path(workspace.tree).resolve()
        tree = Git(root)
        diff_args = ["diff", "--cached", workspace.base]
        clean_path = (path or ".").strip()
        if clean_path and clean_path != ".":
            target = self.path(workspace, clean_path)
            rel = str(target.relative_to(root))
            if rel and rel != ".":
                diff_args.extend(["--", rel])
        # Use a temporary index file so the worktree's real git index stays untouched.
        with tempfile.TemporaryDirectory() as scratch:
            index = {"GIT_INDEX_FILE": str(Path(scratch) / "index")}
            tree.run("add", "-A", extra=index)
            return tree.out(*diff_args, extra=index) or "nothing changed"

    async def run(
        self,
        ctx: McpContext,
        command: str,
        description: str = "",
        async_after_ms: int | None = None,
    ) -> str:
        """Run a shell command with ``/bin/sh`` inside this task's isolated Linux container.

        Each call runs in a clean subshell as a non-root user with the workspace
        root as working directory, no stdin or network access, writable workspace
        and ``/tmp`` (also ``HOME``), and capped memory/PIDs/CPU.

        Args:
            command: Shell command string to execute via ``/bin/sh -c``.
            description: Short 1-line summary of what this command checks or does.
            async_after_ms: Optional milliseconds to wait before detaching a
                still-running command to the background instead of killing it
                (clamped to the tool's ``run_limit``). When detached, returns
                the in-container ``pid`` and ``log`` path under ``/tmp`` so you
                can inspect progress with ``tail`` or stop it with ``kill``.
                When omitted, commands exceeding ``run_limit`` are terminated.

        Long outputs keep both leading (head) and trailing (tail) slices inline
        and save the full output to ``/tmp/kindling-run-<n>.log`` inside the
        container so omitted middle lines can be inspected with ``sed``/``grep``.
        """
        _ = description  # Recorded in tool-call trajectory args for observability.
        workspace = self.workspace(ctx)
        container_kind = "resolve" if workspace.kind == "integrate" else ("slice" if workspace.kind == "slice" else "work")
        container_name = self.containers.name(container_kind, workspace.task)
        self._run_seq += 1
        log_path = f"/tmp/kindling-run-{self._run_seq}.log"
        try:
            if async_after_ms is not None and async_after_ms > 0:
                wait_s = min(async_after_ms / 1000.0, self.limit)
                ran = await self.containers.run_async(container_name, command, Path(workspace.tree), wait_s, log_path, head_bytes=HEAD_CAP)
            else:
                ran = await self.containers.run(container_name, command, Path(workspace.tree), self.limit, head_bytes=HEAD_CAP, log_path=log_path)
        except NotStarted as error:
            raise Refused(f"{error}: this turn has no container to run commands in") from None
        return ran.said()


def server(directory: Directory, containers: Containers, limit: float = LIMIT, *, read_only: bool = False) -> FastMCP:
    """Create the ``kindling-shell`` FastMCP server over *directory*.

    When ``read_only=True`` (used for ``Work/specifier``), only ``list_files``,
    ``grep_files``, and ``read_file`` are registered. Otherwise all file tools
    are registered, plus ``run`` when Docker is available.
    """
    shell = Shell(directory, containers, limit)
    made = FastMCP("kindling-shell")
    tools = (
        (shell.list_files, shell.grep_files, shell.read_file)
        if read_only
        else (shell.list_files, shell.grep_files, shell.read_file, shell.edit_file, shell.write_file, shell.changes)
    )
    for tool in tools:
        made.tool(tool)
    if not read_only and containers.available():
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
    ro = os.environ.get(READ_ONLY, "0") in ("1", "true", "True", "yes")
    server(directory, containers, float(os.environ.get(RUN_LIMIT, LIMIT)), read_only=ro).run(show_banner=False)


if __name__ == "__main__":
    sys.exit(main())
