"""Kindling's read-only Git review MCP server: inspects a fixed sealed
commit of one task's branch for the reviewer's agent.  ``python -m
kindling.review``, which Kindling's ``ReviewMcp`` plugin starts
(``reviewer-agent.yml``):

    - id: review
      name: kindling.review:ReviewMcp
      config:
        roles: [Work/reviewer]
        module: kindling.review
        prefix: review

All six tools read git's object store directly via git plumbing against
a validated commit SHA of the task's branch—never writing files, never
running a shell, and never touching a working directory.  No tool names
a task: which task a call is for is in the call's ``_meta``, where
Tinderbox's ``mcp`` plugin puts the turn's protocol, role and keys
(``docs/mcp.md``, MCP-3); ``passId`` is parsed into ``(task, attempt)``.

``ReviewMcp`` subclasses ``tinderbox.mcp.McpTools``, depends on
``WorkshopInfo``, and passes ``KINDLING_WORKSPACES`` to the stdio server
automatically so that directory is never duplicated in deployment YAML.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from fastmcp import Context as McpContext, FastMCP
from fastmcp.exceptions import ToolError
from firebox import Context as PluginContext

from tinderbox.mcp import McpConfig, McpTools
from tinderbox.runtime import Toolsets

from kindling.slice import base_slice_id
from kindling.workshop import COMMIT, Checked, WorkshopInfo
from kindling.workspace import Directory, Git, Workspace, WorkspaceError, batch_workspace_id, parse_pass_id, slice_workspace_id

VARIABLE = "KINDLING_WORKSPACES"
DIFF_CAP = 16_000
"""The most bytes returned by ``diff`` and ``log``."""
FILE_CAP = 32_000
"""The most bytes returned by ``read_file``."""
GREP_CAP = 16_000
"""The most bytes returned by ``grep``."""
LISTED = 500
"""The most entries returned by ``list_files``."""


class Refused(ToolError):
    """What a tool refuses: the model is told the message, and may go on."""


class NotATurnOfWork(Refused):
    """A call whose ``_meta`` names no pass of ``Work``."""


class NoWorkspaceYet(Refused):
    """The task has no workspace yet."""


class BadCommit(Refused):
    """A commit string that is not a valid hex SHA or does not belong to the task's branch."""


class OutsideRepository(Refused):
    """A path that is empty, absolute, escapes the repository root, or targets ``.git``."""


class NotInCommit(Refused):
    """A path that does not exist as a file in the requested commit."""


class NoDirectory(RuntimeError):
    """The server was started with no directory of workspaces."""


class ReviewMcpConfig(McpConfig):
    """Settings of ``ReviewMcp``."""


class ReviewMcp(McpTools[ReviewMcpConfig]):
    """Tinderbox's ``McpTools`` wired to Kindling's ``Workshop``: reads the
    workspaces directory from ``WorkshopInfo`` and passes it as
    ``KINDLING_WORKSPACES``."""

    needs = (Toolsets, WorkshopInfo)

    def env(self, ctx: PluginContext) -> dict[str, str]:
        workshop = ctx.get(WorkshopInfo)
        return {
            **super().env(ctx),
            VARIABLE: str(workshop.directory),
        }


def clipped(text: str, limit: int) -> str:
    """Return *text* capped at *limit* UTF-8 bytes, with a truncation note
    when bytes were omitted."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    kept = raw[:limit].decode("utf-8", errors="ignore")
    dropped = len(raw) - len(kept.encode("utf-8"))
    return f"{kept}\n... (truncated: {dropped} bytes omitted)"


class Review:
    """Read-only git inspection tools over the workspaces under one
    directory.  One step for each thing that a subclass might change:
    which workspace a call is for, commit confinement, path confinement,
    output clipping, and each tool."""

    def __init__(self, directory: Directory) -> None:
        self.directory = directory

    def workspace(self, ctx: McpContext) -> Workspace:
        """The workspace of the task (``Work``) or batch (``Integrate``) whose turn makes the call."""
        meta = ctx.request_context.meta if ctx.request_context is not None else None
        turn: dict[str, Any] = dict((meta or {}).get("tinderbox") or {})
        protocol = turn.get("protocol")
        keys = turn.get("keys") or {}
        if protocol == "Work" and isinstance(keys.get("passId"), str):
            try:
                task, _ = parse_pass_id(keys["passId"])
                found = self.directory.get(task)
            except WorkspaceError as error:
                raise Refused(str(error)) from None
            if found is None:
                raise NoWorkspaceYet(f"the task {task} has no workspace yet")
            return found
        if protocol == "Integrate" and isinstance(keys.get("batchId"), str):
            try:
                key = batch_workspace_id(keys["batchId"])
                found = self.directory.get(key)
            except WorkspaceError as error:
                raise Refused(str(error)) from None
            if found is None:
                raise NoWorkspaceYet(f"the integration batch {keys['batchId']} has no workspace yet")
            return found
        if protocol == "Slice" and isinstance(keys.get("sliceId"), str):
            try:
                key = slice_workspace_id(base_slice_id(keys["sliceId"]))
                found = self.directory.get(key)
            except WorkspaceError as error:
                raise Refused(str(error)) from None
            if found is None:
                raise NoWorkspaceYet(f"the slice {keys['sliceId']} has no workspace yet")
            return found
        raise NotATurnOfWork(f"this call is not made in a turn of Work, Integrate, or Slice: its _meta says {turn or 'nothing'}")

    def commit(self, workspace: Workspace, given: str) -> str:
        """Validate that *given* is a hex SHA on *workspace*'s branch and
        return its canonical full SHA."""
        if COMMIT.fullmatch(given) is None:
            raise BadCommit(f"{given!r} is not a valid commit SHA: give a hex commit id from Sealed")
        git = Git(Path(workspace.repository))
        if not git.holds(given, workspace.branch):
            raise BadCommit(f"{given!r} is not a commit on branch {workspace.branch}")
        return git.head(given)

    def relpath(self, given: str, *, allow_root: bool = False) -> str:
        """Normalize *given* as a relative POSIX path inside the repository.
        Refuses empty paths, absolute paths, ``..`` segments, backslashes,
        null bytes, and ``.git``."""
        if not given:
            raise OutsideRepository("path must not be empty")
        if "\x00" in given or "\\" in given or given.startswith("/") or Path(given).is_absolute():
            raise OutsideRepository(f"{given!r} is outside the repository: give a relative path inside it")
        parts = PurePosixPath(given).parts
        if ".." in parts:
            raise OutsideRepository(f"{given!r} escapes the repository root: '..' is not allowed")
        if ".git" in parts:
            raise OutsideRepository(f"{given!r} targets git's own metadata, which is refused")
        if not parts:
            if allow_root:
                return "."
            raise OutsideRepository(f"{given!r} must name a file inside the repository")
        return PurePosixPath(*parts).as_posix()

    def clip(self, text: str, limit: int) -> str:
        """Cap tool output at *limit* UTF-8 bytes."""
        return clipped(text, limit)

    async def diff(self, ctx: McpContext, commit: str, path: str | None = None) -> str:
        """The git diff from the workspace's base commit to *commit*, optionally scoped to *path*."""
        workspace = self.workspace(ctx)
        sha = await asyncio.to_thread(self.commit, workspace, commit)
        args = ["diff", workspace.base, sha, "--"]
        if path is not None:
            rel = self.relpath(path, allow_root=True)
            if rel != ".":
                args.append(rel)
        out = await asyncio.to_thread(Git(Path(workspace.repository)).out, *args)
        return self.clip(out, DIFF_CAP) if out else "no changes"

    async def list_files(self, ctx: McpContext, commit: str, path: str = ".") -> list[str]:
        """Files present in *commit* under *path*, up to 500 entries."""
        workspace = self.workspace(ctx)
        sha = await asyncio.to_thread(self.commit, workspace, commit)
        rel = self.relpath(path, allow_root=True)
        args = ["ls-tree", "-r", "--name-only", sha]
        if rel != ".":
            args.extend(["--", rel])
        out = await asyncio.to_thread(Git(Path(workspace.repository)).out, *args)
        files = [line for line in out.splitlines() if line]
        return files[:LISTED]

    async def read_file(
        self,
        ctx: McpContext,
        commit: str,
        path: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> str:
        """Read the contents of *path* at *commit* from git's object store.

        When *start_line* or *end_line* is provided (1-indexed, inclusive), returns a
        line-numbered slice of up to 250 lines so large files can be inspected cleanly
        without truncation.
        """
        workspace = self.workspace(ctx)
        sha = await asyncio.to_thread(self.commit, workspace, commit)
        rel = self.relpath(path, allow_root=False)
        git = Git(Path(workspace.repository))
        spec = f"{sha}:{rel}"
        kind = await asyncio.to_thread(git.run, "cat-file", "-t", spec, check=False)
        if kind.returncode != 0:
            raise NotInCommit(f"{rel!r} does not exist at commit {sha[:12]}")
        if kind.stdout.strip() != "blob":
            raise NotInCommit(f"{rel!r} is not a file at commit {sha[:12]}")
        shown = await asyncio.to_thread(git.out, "show", spec)
        if start_line is None and end_line is None:
            return self.clip(shown, FILE_CAP)
        lines = shown.splitlines()
        total = len(lines)
        if total == 0:
            return f"{rel} (0 lines)"
        lo = max(1, int(start_line or 1))
        hi = int(end_line) if end_line is not None else min(total, lo + 249)
        hi = min(total, max(lo, min(hi, lo + 249)))
        if lo > total:
            return f"{rel}: start_line {lo} is past end of file ({total} lines)"
        numbered = [f"{idx}: {lines[idx - 1]}" for idx in range(lo, hi + 1)]
        header = f"{rel} (lines {lo}-{hi} of {total}):\n"
        return self.clip(header + "\n".join(numbered) + "\n", FILE_CAP)

    async def grep(self, ctx: McpContext, commit: str, pattern: str, path: str = ".") -> str:
        """Search for the fixed string *pattern* in *commit*, optionally limited to *path*."""
        workspace = self.workspace(ctx)
        sha = await asyncio.to_thread(self.commit, workspace, commit)
        rel = self.relpath(path, allow_root=True)
        if not pattern:
            raise Refused("pattern must not be empty")
        args = ["grep", "-n", "-F", "-e", pattern, sha, "--"]
        if rel != ".":
            args.append(rel)
        done = await asyncio.to_thread(Git(Path(workspace.repository)).run, *args, check=False)
        if done.returncode == 1:
            return "no matches"
        if done.returncode != 0:
            raise Refused(f"git grep failed: {done.stderr.strip() or done.stdout.strip()}")
        return self.clip(done.stdout, GREP_CAP)

    async def log(self, ctx: McpContext, commit: str) -> str:
        """One-line commit log from the workspace's base commit to *commit*."""
        workspace = self.workspace(ctx)
        sha = await asyncio.to_thread(self.commit, workspace, commit)
        out = await asyncio.to_thread(Git(Path(workspace.repository)).out, "log", "--oneline", f"{workspace.base}..{sha}", "--")
        return self.clip(out, DIFF_CAP) if out else "no commits since base"

    async def check(self, ctx: McpContext, commit: str) -> str:
        """Read the saved project check result and output recorded for *commit*."""
        workspace = self.workspace(ctx)
        sha = await asyncio.to_thread(self.commit, workspace, commit)
        file = self.directory.checks(workspace.task) / f"{sha}.json"
        if not file.exists():
            return "no check recorded for this commit"
        done = Checked.model_validate_json(file.read_text(encoding="utf-8"))
        status = str(done.status) if done.status is not None else "timed out"
        return f"command: {done.check}\nresult: {done.result}\nstatus: {status}\noutput:\n{done.output}"


def server(directory: Directory) -> FastMCP:
    """The read-only review MCP server over *directory*."""
    review = Review(directory)
    made = FastMCP("kindling-review")
    for tool in (review.diff, review.list_files, review.read_file, review.grep, review.log, review.check):
        made.tool(tool)
    return made


def required(name: str) -> Path:
    given = os.environ.get(name)
    if not given:
        raise NoDirectory(f"{name} is not set: the mcp entry gives it under env")
    return Path(given).resolve()


def main() -> None:
    directory = Directory(required(VARIABLE))
    server(directory).run(show_banner=False)


if __name__ == "__main__":
    sys.exit(main())
