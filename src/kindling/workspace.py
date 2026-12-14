"""Git worktree workspace management for Kindling tasks and integration batches.

Directory layout under a deployment's workspace root:

    <directory>/tasks/<task>.json     Workspace metadata (project, repo, branch, base commit)
    <directory>/trees/<task>/         Git worktree on branch ``kindling/<task>``
    <directory>/checks/<task>/        Saved check command outputs, keyed by sealed commit SHA

``kindling.workshop`` creates, commits, merges, and removes workspaces in
``Work/workshop`` turns, while ``kindling.shell`` exposes file and command
tools inside them. Both share this layout via ``Directory`` and run isolated
git commands via ``Git`` (passing ``git -C`` and ignoring host git config).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

AUTHOR = ("Kindling", "kindling@example.invalid")
"""Git author name and email passed per commit (never written to git config)."""

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+)*")
"""Allowed task ID pattern for branch and directory names: alphanumerics,
``-``, ``_``, and non-adjacent inner dots."""


class WorkspaceError(Exception):
    """Base exception for workspace and git repository errors."""


class GitFailed(WorkspaceError):
    """Raised when a git subprocess exits with a non-zero status."""


class BadTaskName(WorkspaceError):
    """Raised when a task or batch ID is invalid as a branch or directory name."""


class NoWorkspace(WorkspaceError):
    """Raised when a task has no active workspace (unassigned or already ended)."""


class NoRepository(WorkspaceError):
    """Raised when a task's project has no repository configured."""


class NotOnBranch(WorkspaceError):
    """Raised when the project repository does not have its configured target branch checked out."""


class NotOfTheBranch(WorkspaceError):
    """Raised when a commit SHA does not belong to the task's branch history."""


class MergeRefused(WorkspaceError):
    """Raised when ``git merge`` fails due to conflicts or a dirty working tree."""


class BadPassId(WorkspaceError):
    """Raised when a pass ID does not match ``<task>.p<attempt>``."""


def pass_id(task: str, attempt: int) -> str:
    """Return the enactment key ``<task>.p<attempt>`` for 1-based *attempt*."""
    if attempt < 1:
        raise BadPassId(f"attempt must be 1 or more, got {attempt}")
    return f"{task}.p{attempt}"


def round_pass_id(task: str, attempt: int, round_num: int = 0) -> str:
    """Return ``<task>.p<attempt>`` for round 0, or ``<task>.p<attempt>.r<round>`` for resumed delegation rounds."""
    base = pass_id(task, attempt)
    if round_num < 0:
        raise BadPassId(f"round_num must be 0 or more, got {round_num}")
    return base if round_num == 0 else f"{base}.r{round_num}"


def parse_round_id(given: str) -> tuple[str, int, int]:
    """Split ``<task>.p<attempt>[.r<round>]`` into ``(task, attempt, round)``."""
    base = given
    round_num = 0
    head, rsep, rraw = given.rpartition(".r")
    if rsep and rraw.isdigit() and (rraw == "0" or not rraw.startswith("0")) and ".p" in head:
        base = head
        round_num = int(rraw)
    task, separator, raw = base.rpartition(".p")
    if not separator or not task or not raw.isdigit() or raw.startswith("0"):
        raise BadPassId(f"{given!r} is not a pass id of the form '<task>.p<attempt>[.r<round>]'")
    return task, int(raw), round_num


def parse_pass_id(given: str) -> tuple[str, int]:
    """Split ``<task>.p<attempt>[.r<round>]`` into ``(task, attempt)``."""
    task, attempt, _ = parse_round_id(given)
    return task, attempt


def batch_workspace_id(batch_id: str) -> str:
    """Return the workspace identifier ``integrate-<batch_id>`` for an ``Integrate`` batch."""
    if not batch_id or NAME.fullmatch(batch_id) is None or batch_id.endswith(".lock"):
        raise BadTaskName(f"the batch id {batch_id!r} cannot name an integration workspace")
    return f"integrate-{batch_id}"


def slice_workspace_id(slice_id: str) -> str:
    """Return the workspace identifier ``slice-<slice_id>`` for a ``Slice`` enactment."""
    if not slice_id or NAME.fullmatch(slice_id) is None or slice_id.endswith(".lock"):
        raise BadTaskName(f"the slice id {slice_id!r} cannot name a slice workspace")
    return f"slice-{slice_id}"


def unlocked(path: Path) -> None:
    """Restore owner read/write/execute permissions across *path* (without
    following symlinks) so git can reset or delete files modified inside a
    container."""
    if not path.is_dir() or path.is_symlink():
        return
    path.chmod(path.stat().st_mode | 0o700)
    for directory, directories, files in os.walk(path):
        for one in directories:
            inner = Path(directory) / one
            if not inner.is_symlink():
                inner.chmod(inner.stat().st_mode | 0o700)
        for one in files:
            inner = Path(directory) / one
            if not inner.is_symlink():
                inner.chmod(inner.stat().st_mode | 0o600)


class Git:
    """Isolated git command runner for a single repository or worktree.

    Strips ``GIT_*`` environment variables and disables global/system git
    configuration (``GIT_CONFIG_GLOBAL``, ``GIT_CONFIG_NOSYSTEM``).
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    def environment(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        kept = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        return {**kept, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", **(extra or {})}

    def run(self, *arguments: str, extra: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(["git", "-C", str(self.path), *arguments], capture_output=True, text=True, env=self.environment(extra), timeout=60)
        if check and done.returncode != 0:
            said = next(argument for argument in arguments if not argument.startswith("-") and "=" not in argument)
            raise GitFailed(f"git {said} in {self.path} failed: {done.stderr.strip() or done.stdout.strip()}")
        return done

    def out(self, *arguments: str, extra: dict[str, str] | None = None) -> str:
        return self.run(*arguments, extra=extra).stdout

    def commit(self, message: str) -> bool:
        """Stage and commit all worktree changes; return ``False`` if clean."""
        self.run("add", "-A")
        if self.run("diff", "--cached", "--quiet", check=False).returncode == 0:
            return False
        name, mail = AUTHOR
        self.run("-c", f"user.name={name}", "-c", f"user.email={mail}", "commit", "--no-verify", "-q", "-m", message)
        return True

    def merge(self, commit: str, message: str) -> None:
        name, mail = AUTHOR
        self.run("-c", f"user.name={name}", "-c", f"user.email={mail}", "merge", "--no-ff", "--no-verify", "-q", "-m", message, commit)

    def head(self, name: str = "HEAD") -> str:
        """Resolve *name* to its full commit SHA."""
        return self.out("rev-parse", "--verify", f"{name}^{{commit}}").strip()

    def holds(self, commit: str, name: str) -> bool:
        """Return whether *commit* is a valid commit reachable from *name*."""
        known = self.run("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", check=False).returncode == 0
        return known and self.run("merge-base", "--is-ancestor", commit, name, check=False).returncode == 0

    def reset(self) -> None:
        """Reset the worktree to ``HEAD`` and remove all untracked and ignored files."""
        unlocked(self.path)
        self.run("reset", "-q", "--hard", "HEAD")
        self.run("clean", "-q", "-f", "-d", "-x")


@dataclass(frozen=True)
class Workspace:
    """Persisted metadata for a task or integration workspace (``tasks/<task>.json``)."""

    task: str
    project: str
    repository: str
    """Absolute path to the project's git repository."""
    target: str
    """Target branch in the project repository that accepted work merges into."""
    branch: str
    """Dedicated branch created for this workspace."""
    base: str
    """Base commit SHA from which the workspace branched."""
    tree: str
    """Absolute path to the git worktree directory."""
    ended: bool = False
    kind: str = "task"
    """``"task"`` for ``Work``, ``"integrate"`` for ``Integrate``, or ``"slice"`` for ``Slice``."""


class Directory:
    """Path resolver and metadata store for workspaces under a root directory."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def name(self, task: str) -> str:
        if NAME.fullmatch(task) is None or task.endswith(".lock"):
            raise BadTaskName(f"the task id {task!r} cannot name a branch and a directory: letters, digits, '-', '_' and inner dots only")
        return task

    def file(self, task: str) -> Path:
        return self.root / "tasks" / f"{self.name(task)}.json"

    def tree(self, task: str) -> Path:
        return self.root / "trees" / self.name(task)

    def checks(self, task: str) -> Path:
        return self.root / "checks" / self.name(task)

    def branch(self, task: str) -> str:
        return f"kindling/{self.name(task)}"

    def get(self, task: str) -> Workspace | None:
        file = self.file(task)
        if not file.exists():
            return None
        return Workspace(**json.loads(file.read_text(encoding="utf-8")))

    def put(self, workspace: Workspace) -> None:
        """Atomically persist *workspace* metadata via write-and-rename."""
        file = self.file(workspace.task)
        file.parent.mkdir(parents=True, exist_ok=True)
        written = file.with_suffix(".json.new")
        written.write_text(json.dumps(asdict(workspace), indent=2), encoding="utf-8")
        written.replace(file)

    def open(self, task: str) -> Workspace:
        """Return the active ``Workspace`` for *task*, or raise ``NoWorkspace``."""
        workspace = self.get(task)
        if workspace is None:
            raise NoWorkspace(f"the task {task} has no workspace: its project has no repository, or it was not assigned")
        if workspace.ended:
            raise NoWorkspace(f"the task {task} has ended, and its workspace with it")
        return workspace

    def open_workspaces(self, *, kind: str | None = "task") -> list[Workspace]:
        """Return all non-ended workspaces under ``tasks/``, optionally filtered by *kind*."""
        tasks = self.root / "tasks"
        if not tasks.exists():
            return []
        found: list[Workspace] = []
        for file in sorted(tasks.glob("*.json")):
            workspace = Workspace(**json.loads(file.read_text(encoding="utf-8")))
            if not workspace.ended and (kind is None or workspace.kind == kind):
                found.append(workspace)
        return found
