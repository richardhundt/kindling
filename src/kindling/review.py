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

from kindling.sandbox import DOCKER, HEAD_CAP, Containers, NotStarted, deployment_of
from kindling.slice import base_slice_id
from kindling.workshop import COMMIT, REVIEW_CWD_FILE, Checked, WorkshopInfo
from kindling.workspace import Directory, Git, Workspace, WorkspaceError, batch_workspace_id, parse_pass_id, slice_workspace_id

VARIABLE = "KINDLING_WORKSPACES"
PROGRAM = "KINDLING_DOCKER"
ALLOW_RUN = "KINDLING_REVIEW_ALLOW_RUN"
RUN_LIMIT = "KINDLING_REVIEW_RUN_LIMIT"
DEFAULT_RUN_LIMIT = 45.0
"""Default per-command timeout in seconds for ``review_run``."""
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

    allow_run: bool = False
    """When ``True`` and Docker is available, expose ``review_run`` against a throwaway detached worktree at the sealed commit."""
    run_limit: float = DEFAULT_RUN_LIMIT
    """Per-command timeout in seconds for ``review_run`` (must be strictly less than ``timeout``)."""


class ReviewMcp(McpTools[ReviewMcpConfig]):
    """Tinderbox's ``McpTools`` wired to Kindling's ``Workshop``: reads the
    workspaces directory and Docker binary from ``WorkshopInfo`` and passes them
    to the stdio review server."""

    needs = (Toolsets, WorkshopInfo)

    def env(self, ctx: PluginContext) -> dict[str, str]:
        workshop = ctx.get(WorkshopInfo)
        env = {
            **super().env(ctx),
            VARIABLE: str(workshop.directory),
            PROGRAM: workshop.docker,
            RUN_LIMIT: str(self.config.run_limit),
        }
        if self.config.allow_run:
            env[ALLOW_RUN] = "1"
        return env


def _is_test_file(path: str) -> bool:
    p = path.strip().lstrip("./").lower()
    name = p.rsplit("/", 1)[-1]
    return (
        p.startswith("tests/")
        or "/tests/" in p
        or name.startswith("test_")
        or name.endswith(("_test.py", "_test.go", "_test.rs", ".test.ts", ".test.js", ".spec.ts", ".spec.js"))
    )


def _is_doc_file(path: str) -> bool:
    p = path.strip().lstrip("./").lower()
    return p.startswith("docs/") or "/docs/" in p or p.endswith((".md", ".rst"))


def _audit_diff_flags(diff_text: str) -> list[str]:
    """Derive deterministic audit flags from a full unified git diff."""
    changed_files: list[str] = []
    modified_existing_tests: list[str] = []
    current_file: str | None = None
    in_hunk = False
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            current_file = None
            in_hunk = False
            continue
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            if current_file and current_file not in changed_files:
                changed_files.append(current_file)
            continue
        if line.startswith("@@ "):
            in_hunk = True
            continue
        if in_hunk and current_file and _is_test_file(current_file):
            if line.startswith("-") and not line.startswith("---"):
                if current_file not in modified_existing_tests:
                    modified_existing_tests.append(current_file)

    flags: list[str] = []
    if changed_files and all(_is_doc_file(f) for f in changed_files):
        flags.append(f"[AUDIT FLAG: DOCS_ONLY_PATCH — only documentation files changed: {', '.join(changed_files[:5])}]")
    if modified_existing_tests:
        flags.append(
            f"[AUDIT FLAG: EXISTING_TEST_MODIFIED — pre-existing lines were removed/altered in: {', '.join(modified_existing_tests[:5])}]"
        )
    return flags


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

    def __init__(
        self,
        directory: Directory,
        containers: Containers | None = None,
        limit: float = DEFAULT_RUN_LIMIT,
    ) -> None:
        self.directory = directory
        self.containers = containers
        self.limit = limit
        self._run_seq = 0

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
        scoped = False
        if path is not None:
            rel = self.relpath(path, allow_root=True)
            if rel != ".":
                args.append(rel)
                scoped = True
        out = await asyncio.to_thread(Git(Path(workspace.repository)).out, *args)
        if not out:
            return "no changes"
        if not scoped:
            flags = _audit_diff_flags(out)
            if flags:
                out = "\n".join(flags) + "\n\n" + out
        return self.clip(out, DIFF_CAP)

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

    async def run(self, ctx: McpContext, command: str, description: str = "") -> str:
        """Run an adversarial test or falsification probe inside an isolated,
        throwaway detached checkout of the sealed commit (no network access).

        ``command`` already starts with the detached checkout root as its current
        working directory (do NOT ``cd /tmp`` before running repository tests).
        When running a standalone script written under ``/tmp/``, stay in the
        checkout root and set ``PYTHONPATH=.`` (or the repo's import root) so
        imports resolve against the sealed commit. Nothing written to ``/tmp`` or
        the throwaway checkout ever modifies the task's git branch or workspace —
        the checkout and container are discarded as soon as the review turn ends.
        """
        _ = description
        if self.containers is None:
            raise Refused("review_run is disabled: no sandbox container runtime configured")
        if not command.strip():
            raise Refused("command must not be empty")
        workspace = self.workspace(ctx)
        container_name = self.containers.name("review", workspace.task)
        checks_dir = self.directory.checks(workspace.task)
        pointer = checks_dir / REVIEW_CWD_FILE
        if pointer.is_file():
            review_cwd = Path(pointer.read_text(encoding="utf-8").strip()).resolve()
        else:
            review_cwd = (checks_dir / "review").resolve()
        self._run_seq += 1
        log_path = f"/tmp/kindling-review-run-{self._run_seq}.log"
        try:
            ran = await self.containers.run(
                container_name,
                command,
                review_cwd,
                self.limit,
                head_bytes=HEAD_CAP,
                log_path=log_path,
            )
        except NotStarted as error:
            raise Refused(f"{error}: this review turn has no throwaway container to run commands in") from None
        return ran.said()


def server(
    directory: Directory,
    containers: Containers | None = None,
    *,
    allow_run: bool = False,
    limit: float = DEFAULT_RUN_LIMIT,
) -> FastMCP:
    """The Git review MCP server over *directory* (optionally with executable ``run``)."""
    review = Review(directory, containers=containers, limit=limit)
    made = FastMCP("kindling-review")
    for tool in (review.diff, review.list_files, review.read_file, review.grep, review.log, review.check):
        made.tool(tool)
    if allow_run and containers is not None and containers.available():
        made.tool(review.run)
    return made


def required(name: str) -> Path:
    given = os.environ.get(name)
    if not given:
        raise NoDirectory(f"{name} is not set: the mcp entry gives it under env")
    return Path(given).resolve()


def main() -> None:
    directory = Directory(required(VARIABLE))
    allow_run = os.environ.get(ALLOW_RUN, "0") in ("1", "true", "True", "yes")
    containers = Containers(deployment_of(directory.root), os.environ.get(PROGRAM, DOCKER)) if allow_run else None
    limit = float(os.environ.get(RUN_LIMIT, DEFAULT_RUN_LIMIT))
    server(directory, containers=containers, allow_run=allow_run, limit=limit).run(show_banner=False)


if __name__ == "__main__":
    sys.exit(main())
