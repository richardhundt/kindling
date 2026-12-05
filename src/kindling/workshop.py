"""The workshop: Kindling's actor of the role ``Work/workshop``, of the
role type ``Service``.  It does the git work of a task in its own turns,
and says what came of it in a message of the protocol.

    - id: workshop
      name: kindling.workshop:Workshop
      config:
        role: Work/workshop
        directory: .data/workspaces
        repositories:
          small: {path: /somewhere/small, branch: main}

A project is given a repository by the deployment: a git repository on
the machine, by the project's id, with the branch that a taken commit is
merged into.  The workshop's turns:

    after Assign    makes the task's workspace, a worktree on the branch kindling/<task>:  Ready, with the branch's name
                    or cannot, and says why:                                                Unavailable, with the reason
    after PatchN    commits what the worker changed:                                        SealedN, with the commit's id
    after TakeN     merges the taken commit into the project's branch, ends the workspace:  Merged, with the merge's commit
                    or cannot, and says why; the project's branch has not moved:            MergeFailed, with the reason
    after Drop      ends the workspace; the branch stays:                                   Dropped

Each way the work can fail in the domain is one of those messages.  Only a
bug raises.  Each turn is safe to ask twice: a second ask finds the
worktree, the commit or the merge that the first made.

Before each ask of the worker, the task's workspace is put back to its
last commit, in the path of the ask, so that what a failed ask wrote is
gone.

Its route:

    GET /workspaces/{task}/patch?commit=    the difference from the commit that the workspace began from up to a commit of the task's branch, for a role of Work whose record has the task
"""

# No ``from __future__ import annotations``: FastAPI reads the annotations of a route as they are.

import asyncio
import logging
import re
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Path as InPath, Query
from firebox import Context, Next
from flint.engine import Engine
from flint.engine.types import Template
from flint.model.protocol import Protocol
from pydantic import BaseModel

from tinderbox.host import Actor, Turn
from tinderbox.knowledge import NotFound
from tinderbox.rest import RestApp
from tinderbox.rest.deps import Caller
from tinderbox.runtime import Asking, RoleActor, RoleConfig, Runtime

from kindling.workspace import Directory, Git, MergeRefused, NoRepository, NotOfTheBranch, NotOnBranch, Workspace, WorkspaceError

log = logging.getLogger(__name__)

COMMIT = re.compile(r"[0-9a-f]{7,64}")
"""What a commit's id is that a take names: a few hex digits, and no option of git's."""


class Repository(BaseModel):
    path: str
    """The repository, taken from the deployment's directory."""
    branch: str = "main"
    """The project's branch: a take merges into it, and it must be the one that is checked out."""


class WorkshopConfig(RoleConfig):
    directory: str = ".data/workspaces"
    """Where the workspaces are kept, taken from the deployment's directory."""
    repositories: dict[str, Repository] = {}
    """The repository of each project, by the project's id."""
    worker: str = "Work/worker"
    """The role whose every ask begins at the last commit of its task's workspace."""


class NotARepository(RuntimeError):
    """A repository of the settings that is not the top of a git repository with its branch."""


class TheFactoryItself(RuntimeError):
    """A repository of the settings that is the checkout that the deployment runs from."""


class UnknownTurn(RuntimeError):
    """A turn of the workshop with no message that the workshop knows: a bug of the charter or of this module."""


class Bench:
    """The actor: a turn in, a filled template out.  One step for each
    thing that a subclass might change: each kind of turn, and each piece
    of git work in it.  The git work runs in a thread."""

    def __init__(self, directory: Directory, repositories: dict[str, Repository], root: Path) -> None:
        self.directory = directory
        self.repositories = repositories
        self.root = root

    async def __call__(self, turn: Turn) -> Any:
        by: dict[str, Template] = {template["message"]: template for template in turn["templates"]}
        if "Ready" in by:
            return await asyncio.to_thread(self.prepare, by["Ready"], by["Unavailable"])
        if "Merged" in by:
            return await asyncio.to_thread(self.merge, by["Merged"], by["MergeFailed"])
        if "Dropped" in by:
            return await asyncio.to_thread(self.drop, by["Dropped"])
        sealed = [template for name, template in by.items() if name.startswith("Sealed")]
        if len(sealed) == 1:
            return await asyncio.to_thread(self.seal, sealed[0])
        raise UnknownTurn(f"the workshop has no step for a turn with {sorted(by)}")

    # -- the turns --------------------------------------------------------------------

    def prepare(self, ready: Template, unavailable: Template) -> Any:
        """``Ready`` with the task's branch, or ``Unavailable`` with why not."""
        task: str = ready["keys"]["taskId"]
        project: str = unavailable["in"]["projectId"]
        try:
            workspace = self.made(task, project)
        except WorkspaceError as error:
            log.info("no workspace for %s: %s", task, error)
            return Engine.fill(unavailable, {"reason": str(error), "outcome": "not_done"})
        return Engine.fill(ready, {"workspace": workspace.branch})

    def seal(self, sealed: Template) -> Any:
        """Commit what the worker changed; ``SealedN`` with the commit's id.
        With nothing changed, the commit is the branch's last one."""
        task: str = sealed["keys"]["taskId"]
        number = sealed["message"].removeprefix("Sealed")
        tree = Git(Path(self.directory.open(task).tree))
        if tree.commit(f"Patch{number} of {task}"):
            log.info("committed Patch%s of %s", number, task)
        return Engine.fill(sealed, {f"commit{number}": tree.head()})

    def merge(self, merged: Template, failed: Template) -> Any:
        """``Merged`` with the merge's commit, or ``MergeFailed`` with why
        not.  Either way the workspace ends."""
        task: str = merged["keys"]["taskId"]
        taken: str = merged["in"]["taken"]
        workspace = self.kept(task)
        try:
            merge = self.merged(workspace, taken)
        except WorkspaceError as error:
            log.info("did not merge %s of %s: %s", taken, task, error)
            self.ended(workspace)
            return Engine.fill(failed, {"reason": str(error), "outcome": "not_done"})
        self.ended(workspace)
        return Engine.fill(merged, {"merge": merge, "outcome": "done"})

    def drop(self, dropped: Template) -> Any:
        """End the workspace; ``Dropped``."""
        self.ended(self.kept(dropped["keys"]["taskId"]))
        return Engine.fill(dropped, {"outcome": "not_done"})

    # -- the git work -----------------------------------------------------------------

    def made(self, task: str, project: str) -> Workspace:
        """The task's workspace: the one that is there, or a new worktree
        on the branch ``kindling/<task>`` from the project's branch."""
        found = self.directory.get(task)
        if found is not None:
            return found
        if project not in self.repositories:
            raise NoRepository(f"the project {project} has no repository in this deployment")
        given = self.repositories[project]
        repository = (self.root / given.path).resolve()
        git = Git(repository)
        branch = self.directory.branch(task)
        tree = self.directory.tree(task)
        tree.parent.mkdir(parents=True, exist_ok=True)
        if git.run("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
            # Asked again after the branch was made: the workspace goes on from it.
            base = git.out("merge-base", given.branch, branch).strip()
            if not tree.exists():
                git.run("worktree", "add", "-q", str(tree), branch)
        else:
            base = git.head(given.branch)
            git.run("worktree", "add", "-q", "-b", branch, str(tree), base)
        workspace = Workspace(task=task, project=project, repository=str(repository), target=given.branch, branch=branch, base=base, tree=str(tree))
        self.directory.put(workspace)
        log.info("made the workspace of %s on %s, from %s of %s", task, branch, base[:12], project)
        return workspace

    def merged(self, workspace: Workspace, taken: str) -> str:
        """Merge *taken* into the project's branch, and the merge's commit.
        A commit that is there already is not merged again."""
        repository = Git(Path(workspace.repository))
        if COMMIT.fullmatch(taken) is None or not repository.holds(taken, workspace.branch):
            raise NotOfTheBranch(f"{taken!r} is no commit of {workspace.branch}")
        taken = repository.head(taken)
        if repository.holds(taken, workspace.target):
            return self.merge_of(repository, workspace, taken)
        current = repository.out("symbolic-ref", "--short", "HEAD").strip()
        if current != workspace.target:
            raise NotOnBranch(f"the repository of {workspace.project} has {current} checked out, and a take of {workspace.task} merges into {workspace.target}")
        try:
            repository.merge(taken, f"Take {workspace.task}")
        except WorkspaceError as error:
            if repository.run("rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).returncode == 0:
                repository.run("merge", "--abort")
            raise MergeRefused(f"git did not merge {taken[:12]} into {workspace.target}: {error}") from None
        log.info("merged %s of %s into %s of %s", taken[:12], workspace.task, workspace.target, workspace.project)
        return repository.head(workspace.target)

    def merge_of(self, repository: Git, workspace: Workspace, taken: str) -> str:
        """The commit of the project's branch that merged *taken*; its last
        commit when *taken* came there without a merge."""
        for line in repository.out("rev-list", "--merges", "--parents", workspace.target).splitlines():
            commit, *parents = line.split()
            if taken in parents[1:]:
                return commit
        return repository.head(workspace.target)

    def kept(self, task: str) -> Workspace:
        """The workspace of a task that the workshop sent ``Ready`` for, ended or not."""
        workspace = self.directory.get(task)
        if workspace is None:
            raise UnknownTurn(f"the task {task} has no workspace, and the workshop's record says that it sent Ready for it")
        return workspace

    def ended(self, workspace: Workspace) -> None:
        """Take the worktree away; the branch stays."""
        if workspace.ended:
            return
        if Path(workspace.tree).exists():
            Git(Path(workspace.repository)).run("worktree", "remove", "--force", workspace.tree)
        self.directory.put(Workspace(**{**workspace.__dict__, "ended": True}))

    def reset(self, task: str) -> None:
        """Put the task's workspace back to its last commit."""
        Git(Path(self.directory.open(task).tree)).reset()


class Patch(BaseModel):
    """The patch of a task: what its branch changed from the commit that its workspace began from up to a commit."""

    task: str
    project: str
    base: str
    """The commit that the workspace began from."""
    head: str
    """The commit that the difference goes up to: the one asked for, or the branch's last."""
    ended: bool
    files: list[str]
    diff: str


class NoWorkspaceYet(NotFound):
    """A patch asked of a task that has no workspace, or up to a commit that is not of its branch: 404, as the app answers ``NotFound``."""


class NotOfTheTask(PermissionError):
    """A patch asked by a role that is no role of ``Work`` with the task in its record: 403, as the app answers a ``PermissionError``."""  # friction 025


class Workshop(RoleActor[WorkshopConfig]):
    """Gives ``Work/workshop`` its actor, puts a workspace back before each
    ask of the worker, and gives each task's patch to the roles of ``Work``
    that take part in it.

    One step for each thing that a subclass might change: the actor, the
    repositories that are checked, the reset before an ask, the routes."""

    needs = (Runtime, RestApp)

    async def mount(self, ctx: Context) -> None:
        await asyncio.to_thread(self.checked, ctx.root)
        bench = self.bench(ctx)
        bench.directory.root.mkdir(parents=True, exist_ok=True)
        await super().mount(ctx)  # friction 031
        ctx.on(Asking, lambda asking, next: self.begun(bench, asking, next))
        await ctx.enter(ctx.get(RestApp).include(self.router(ctx.get(Runtime), bench.directory)))

    def actor(self, ctx: Context, protocol: Protocol, role: str) -> Actor:
        return self.bench(ctx)

    def bench(self, ctx: Context) -> Bench:
        return Bench(Directory((ctx.root / self.config.directory).resolve()), self.config.repositories, ctx.root)

    def checked(self, root: Path) -> None:
        """Each repository is the top of a git repository, has its branch,
        and is not the checkout that the deployment runs from."""
        ours = Git(root).run("rev-parse", "--show-toplevel", check=False)
        factory = Path(ours.stdout.strip()).resolve() if ours.returncode == 0 else None
        for project, given in self.config.repositories.items():
            path = (root / given.path).resolve()
            top = Git(path).run("rev-parse", "--show-toplevel", check=False)
            if top.returncode != 0 or Path(top.stdout.strip()).resolve() != path:
                raise NotARepository(f"the repository of {project}, {path}, is not the top of a git repository")
            if path == factory:
                raise TheFactoryItself(f"the repository of {project}, {path}, is the checkout that this deployment runs from")
            if not Git(path).holds(given.branch, given.branch):
                raise NotARepository(f"the repository of {project}, {path}, has no branch {given.branch}")

    async def begun(self, bench: Bench, asking: Asking, next: Next[Asking]) -> Any:
        """Before an ask of the worker, its task's workspace is put back to
        its last commit.  The worker is asked only after ``Ready``, so the
        workspace is there."""
        if asking.role == self.config.worker:
            [task] = {template["keys"]["taskId"] for template in asking.turn["templates"]}
            await asyncio.to_thread(bench.reset, task)
        return await next()

    def router(self, runtime: Runtime, directory: Directory) -> APIRouter:
        router = APIRouter(tags=["workspaces"])
        work = runtime.role(self.config.role)[0].name

        @router.get("/workspaces/{task}/patch", responses={403: {"description": "The caller's role is no role of Work with the task in its record"}, 404: {"description": "The task has no workspace, or the commit is not of its branch"}})
        async def patch(
            task: Annotated[str, InPath(description="The task's id")],
            caller: Caller,
            commit: Annotated[str | None, Query(description="A commit of the task's branch, as a sealed patch names it; the branch's last commit when none is given")] = None,
        ) -> Patch:
            """The patch of a task: what its branch changed from the commit
            that its workspace began from up to *commit*, as git computes it.
            For a role of Work whose record has the task: the lead, the
            worker once the workspace is ready, and the reviewer once a
            patch was sealed."""
            if not caller.role.startswith(f"{work}/") or runtime.acting(caller.role).record({"taskId": task}) is None:
                raise NotOfTheTask(f"{caller.role} has no record of the task {task} of {work}")
            return await asyncio.to_thread(self.patch, directory, task, commit)

        return router

    def patch(self, directory: Directory, task: str, commit: str | None) -> Patch:
        workspace = directory.get(task)
        if workspace is None:
            raise NoWorkspaceYet(f"the task {task} has no workspace")
        git = Git(Path(workspace.repository))
        if commit is not None and (COMMIT.fullmatch(commit) is None or not git.holds(commit, workspace.branch)):
            raise NoWorkspaceYet(f"{commit!r} is no commit of {workspace.branch}")
        head = git.head(commit if commit is not None else workspace.branch)
        files = git.out("diff", "--name-only", workspace.base, head).split()
        return Patch(task=task, project=workspace.project, base=workspace.base, head=head, ended=workspace.ended, files=files, diff=git.out("diff", workspace.base, head))
