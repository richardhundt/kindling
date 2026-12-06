"""A task's workspace: a git worktree of its project's repository, on a
branch of its own, under a directory of the deployment's.

    <directory>/tasks/<task>.json     what the workspace is: its project, repository, branch, base
    <directory>/trees/<task>/         the worktree itself
    <directory>/checks/<task>/        the project's check of each sealed commit: its output, by the commit's id

The workshop, ``kindling.workshop``, makes a workspace, commits in it,
merges it and ends it, each in a turn of the role ``Work/workshop``; the
MCP server ``kindling.shell`` reads and writes in it.  Both read the layout
through ``Directory``, and run git through ``Git``, which always names its
repository (``git -C``) and reads no configuration file of the machine's.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

AUTHOR = ("Kindling", "kindling@example.invalid")
"""Who the factory's commits are by.  Given on each command, never written
to a configuration file."""

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+)*")
"""What a task id may be to name a branch and a directory: letters,
digits, ``-``, ``_``, and dots between them."""


class WorkspaceError(Exception):
    """Something about a workspace that is not as it must be."""


class GitFailed(WorkspaceError):
    """A git command ended with an error."""


class BadTaskName(WorkspaceError):
    """A task id that cannot name a branch and a directory."""


class NoWorkspace(WorkspaceError):
    """The task has no workspace: it was not made, or it has ended."""


class NoRepository(WorkspaceError):
    """The task's project has no repository in the settings."""


class NotOnBranch(WorkspaceError):
    """The project's repository has another branch checked out than the one that a take merges into."""


class NotOfTheBranch(WorkspaceError):
    """A commit that is no commit of the task's branch."""


class MergeRefused(WorkspaceError):
    """git did not merge the taken commit: a conflict, or a working tree that is in the way."""


class BadPassId(WorkspaceError):
    """A pass id that is not of the form ``<task>.p<attempt>``."""


def pass_id(task: str, attempt: int) -> str:
    """The enactment key for 1-based *attempt* of *task*: ``<task>.p<attempt>``."""
    if attempt < 1:
        raise BadPassId(f"attempt must be 1 or more, got {attempt}")
    return f"{task}.p{attempt}"


def parse_pass_id(given: str) -> tuple[str, int]:
    """Split ``<task>.p<attempt>`` on the last ``.p`` into ``(task, attempt)``."""
    task, separator, raw = given.rpartition(".p")
    if not separator or not task or not raw.isdigit() or raw.startswith("0"):
        raise BadPassId(f"{given!r} is not a pass id of the form '<task>.p<attempt>'")
    return task, int(raw)


def batch_workspace_id(batch_id: str) -> str:
    """The workspace identifier for an ``Integrate`` batch: ``integrate-<batch_id>``."""
    if not batch_id or NAME.fullmatch(batch_id) is None or batch_id.endswith(".lock"):
        raise BadTaskName(f"the batch id {batch_id!r} cannot name an integration workspace")
    return f"integrate-{batch_id}"


def unlocked(path: Path) -> None:
    """Give the owner back the right to read, write and enter each file and
    directory under *path*, which a command in a container may have taken
    away, so that git can clean the worktree and remove it.  A directory is
    opened before it is walked into; a link is not followed."""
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
    """git in one repository or worktree, with no configuration of the
    machine's (``GIT_CONFIG_GLOBAL``, ``GIT_CONFIG_NOSYSTEM``) and no
    variable of git's from the environment that would point it elsewhere."""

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
        """Commit everything in the worktree.  ``False`` when there was
        nothing to commit."""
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
        """The id of the commit that *name* names."""
        return self.out("rev-parse", "--verify", f"{name}^{{commit}}").strip()

    def holds(self, commit: str, name: str) -> bool:
        """Whether *commit* is a commit and is *name* or before it."""
        known = self.run("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", check=False).returncode == 0
        return known and self.run("merge-base", "--is-ancestor", commit, name, check=False).returncode == 0

    def reset(self) -> None:
        """Put the worktree back to its last commit: what was changed is
        undone, and what is not committed, ignored files too, is removed."""
        unlocked(self.path)
        self.run("reset", "-q", "--hard", "HEAD")
        self.run("clean", "-q", "-f", "-d", "-x")


@dataclass(frozen=True)
class Workspace:
    """What a task's workspace is, as ``tasks/<task>.json`` keeps it."""

    task: str
    project: str
    repository: str
    """The project's repository, as an absolute path."""
    target: str
    """The project's branch, which a take merges into."""
    branch: str
    """The task's own branch."""
    base: str
    """The commit that the workspace began from."""
    tree: str
    """The worktree, as an absolute path."""
    ended: bool = False
    kind: str = "task"
    """``"task"`` for a ``Work`` workspace or ``"integrate"`` for an ``Integrate`` batch workspace."""


class Directory:
    """The layout of the workspaces under one directory."""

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
        """Write what the workspace is, whole: to a file beside it first,
        then in its place, so a reader never sees half of it."""
        file = self.file(workspace.task)
        file.parent.mkdir(parents=True, exist_ok=True)
        written = file.with_suffix(".json.new")
        written.write_text(json.dumps(asdict(workspace), indent=2), encoding="utf-8")
        written.replace(file)

    def open(self, task: str) -> Workspace:
        """The workspace of *task* while it is worked in."""
        workspace = self.get(task)
        if workspace is None:
            raise NoWorkspace(f"the task {task} has no workspace: its project has no repository, or it was not assigned")
        if workspace.ended:
            raise NoWorkspace(f"the task {task} has ended, and its workspace with it")
        return workspace

    def open_workspaces(self, *, kind: str | None = "task") -> list[Workspace]:
        """Every workspace under ``tasks/`` that has not ended (filtered by *kind* when given)."""
        tasks = self.root / "tasks"
        if not tasks.exists():
            return []
        found: list[Workspace] = []
        for file in sorted(tasks.glob("*.json")):
            workspace = Workspace(**json.loads(file.read_text(encoding="utf-8")))
            if not workspace.ended and (kind is None or workspace.kind == kind):
                found.append(workspace)
        return found
