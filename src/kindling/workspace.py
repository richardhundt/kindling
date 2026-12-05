"""A task's workspace: a git worktree of its project's repository, on a
branch of its own, under a directory of the deployment's.

    <directory>/tasks/<task>.json     what the workspace is: its project, repository, branch, base
    <directory>/trees/<task>/         the worktree itself

The plugin ``kindling.workspaces`` makes a workspace and ends it; the MCP
server ``kindling.shell`` reads and writes in it.  Both read the layout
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

    def merge(self, branch: str, message: str) -> None:
        name, mail = AUTHOR
        self.run("-c", f"user.name={name}", "-c", f"user.email={mail}", "merge", "--no-ff", "--no-verify", "-q", "-m", message, branch)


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
