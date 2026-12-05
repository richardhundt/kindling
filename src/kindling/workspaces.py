"""The workspaces of the tasks: Kindling's plugin that follows the log.

    - id: workspaces
      name: kindling.workspaces:Workspaces
      config:
        directory: .data/workspaces
        repositories:
          small: {path: /somewhere/small, branch: main}

A project is given a repository by the deployment: a git repository on
the machine, by the project's id, with the branch that a taken patch is
merged into.  The plugin reads the log from where it left off, and

    Assign      makes the task's workspace: a worktree of its project's repository, on the branch kindling/<task>
    PatchN      commits what the worker changed, so the reviewer reads what was reported
    TakeN       merges the task's branch into the project's branch, and ends the workspace
    Drop        ends the workspace; the branch stays

The task's project is its ``of_project`` link in the knowledge base, read
as the role ``reader``.  A task whose project has no repository gets no
workspace, and that is no error.

It is a consumer of the log, attached to the runtime by the id of its
entry (``docs/runtime.md``, "The consumers of the log"): it keeps its place
in ``place.json`` beside the workspaces, sets aside an entry that it cannot
apply, tries those again at each start and when the operator asks, and is
rewound by the operator.  Its route:

    GET /workspaces/{task}/patch    the difference that git computes, for a role of Work whose record has the task

Before the worker's agent is asked, the ask waits until the workspaces have
come to the end of the log as it was then, so that the workspace of the
task is there (friction 024).
"""

# No ``from __future__ import annotations``: FastAPI reads the annotations of a route as they are.

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Path as InPath
from firebox import Context, Next, Plugin, PluginConfig
from pydantic import BaseModel

from tinderbox.host import FORM, SENT
from tinderbox.knowledge import Knowledge, NotFound, Ref
from tinderbox.log import Log
from tinderbox.rest import RestApp
from tinderbox.rest.deps import Caller
from tinderbox.runtime import Asking, Runtime
from tinderbox.service import KnowledgeService
from tinderbox.service import Refused as KnowledgeRefused

from kindling.workspace import Directory, Git, Workspace, WorkspaceError

log = logging.getLogger(__name__)

PATCHES = ("Patch1", "Patch2", "Patch3")
TAKES = ("Take1", "Take2", "Take3")
BATCH = 100
IDLE = 0.5
"""Seconds that the reader waits for an entry at the end of the log before it looks again."""


class Repository(BaseModel):
    path: str
    """The repository, taken from the deployment's directory."""
    branch: str = "main"
    """The project's branch: a take merges the task's branch into it, and it must be the one that is checked out."""


class WorkspacesConfig(PluginConfig):
    directory: str = ".data/workspaces"
    """Where the workspaces and the plugin's place are kept, taken from the deployment's directory."""
    repositories: dict[str, Repository] = {}
    """The repository of each project, by the project's id."""
    reader: str = "workspaces"
    """The role that reads a task's project in the knowledge base."""
    worker: str = "Work/worker"
    """The role whose ask waits for the workspaces."""
    hold: float = 30.0
    """Seconds that an ask of the worker waits for the workspaces at most."""


class NoProject(WorkspaceError):
    """An assigned task that is linked to no project."""


class NotOnBranch(WorkspaceError):
    """The project's repository has another branch checked out than the one that a take merges into."""


class NotARepository(WorkspaceError):
    """A repository of the settings that is not the top of a git repository."""


class TheFactoryItself(WorkspaceError):
    """A repository of the settings that is the checkout that the deployment runs from."""


@dataclass(frozen=True)
class Aside:
    offset: int
    error: str
    why: str


@dataclass(frozen=True)
class Place:
    offset: int
    set_aside: Sequence[Aside] = field(default_factory=list)


class Patch(BaseModel):
    """The patch of a task: what its branch changed since the commit that its workspace began from."""

    task: str
    project: str
    base: str
    """The commit that the workspace began from."""
    head: str
    """The last commit of the task's branch: what the worker reported last."""
    ended: bool
    files: list[str]
    diff: str


# friction 026
class TaskWorkspaces:
    """The consumer: it follows the log and keeps the workspaces in step
    with it.  One step for each thing that a subclass might change: what
    each message does, and where the place is kept."""

    def __init__(self, log: Log, knowledge: KnowledgeService, reader: str, protocol: str, directory: Directory, repositories: dict[str, Repository], root: Path) -> None:
        self.log = log
        self.knowledge = knowledge
        self.reader = reader
        self.protocol = protocol
        """The content hash of ``Work``: an entry of another protocol is passed."""
        self.directory = directory
        self.repositories = repositories
        self.root = root
        self.place = self.read_place()
        self.moved = asyncio.Condition()
        self.stopping = False

    # -- the place ------------------------------------------------------------------

    def place_file(self) -> Path:
        return self.directory.root / "place.json"

    def read_place(self) -> Place:
        file = self.place_file()
        if not file.exists():
            return Place(0, [])
        kept = json.loads(file.read_text(encoding="utf-8"))
        return Place(kept["offset"], [Aside(**one) for one in kept["set_aside"]])

    def write_place(self, place: Place) -> None:
        file = self.place_file()
        file.parent.mkdir(parents=True, exist_ok=True)
        written = file.with_suffix(".json.new")
        written.write_text(json.dumps({"offset": place.offset, "set_aside": [one.__dict__ for one in place.set_aside]}), encoding="utf-8")
        written.replace(file)
        self.place = place

    async def moved_to(self, place: Place) -> None:
        self.write_place(place)
        async with self.moved:
            self.moved.notify_all()

    # -- the port of a consumer --------------------------------------------------------

    async def position(self) -> Place:
        return self.place

    async def retry(self) -> list[int]:
        applied: list[int] = []
        kept: list[Aside] = []
        for one in self.place.set_aside:
            [entry] = await asyncio.to_thread(self.log.read, one.offset, 1)
            failed = await self.applied(entry.offset, entry.value)
            if failed is None:
                applied.append(one.offset)
            else:
                kept.append(failed)
        await self.moved_to(Place(self.place.offset, kept))
        return applied

    async def rewind(self, offset: int = 0) -> None:
        end = await asyncio.to_thread(self.log.end)
        if not 0 <= offset <= end:
            raise ValueError(f"the log has no offset {offset}: it ends at {end}")
        await self.moved_to(Place(offset, [one for one in self.place.set_aside if one.offset < offset]))

    # -- following the log -------------------------------------------------------------

    async def run(self) -> None:
        """From the place on, until stopped: each entry applied or set aside."""
        await self.retry()
        while not self.stopping:
            entries = await asyncio.to_thread(self.log.read, self.place.offset, BATCH)
            if not entries:
                await asyncio.to_thread(self.log.wait, self.place.offset, IDLE)
                continue
            for entry in entries:
                if self.place.offset != entry.offset:
                    break  # rewound while the batch was read: read again from the new place
                failed = await self.applied(entry.offset, entry.value)
                aside = [*self.place.set_aside, *([] if failed is None else [failed])]
                await self.moved_to(Place(entry.offset + 1, aside))

    def stop(self) -> None:
        self.stopping = True

    async def reached(self, end: int, within: float) -> bool:
        """Whether the place comes to *end* within *within* seconds."""
        async with self.moved:
            try:
                await asyncio.wait_for(self.moved.wait_for(lambda: self.place.offset >= end), within)
            except TimeoutError:
                return False
        return True

    async def applied(self, offset: int, entry: Any) -> Aside | None:
        """Apply one entry.  What a workspace or the knowledge base refuses
        is set aside, and said; any other error is a fault."""
        try:
            await self.apply(entry)
        except (WorkspaceError, NotFound, KnowledgeRefused) as error:
            log.error("NOT APPLIED the entry at offset %d (%s: %s)", offset, type(error).__name__, error)
            return Aside(offset, type(error).__name__, str(error))
        return None

    async def apply(self, entry: Any) -> None:
        if entry.get("form") != FORM or entry.get("kind") != SENT or entry["message"]["protocol"] != self.protocol:
            return
        message = entry["message"]
        task: str = message["keys"]["taskId"]
        name: str = message["message"]
        if name == "Assign":
            await self.assigned(task)
        elif name in PATCHES:
            await asyncio.to_thread(self.reported, task, name)
        elif name in TAKES:
            await asyncio.to_thread(self.taken, task)
        elif name == "Drop":
            await asyncio.to_thread(self.ended, task)

    # -- what each message does --------------------------------------------------------

    async def project(self, task: str) -> str:
        seen: Knowledge = await self.knowledge.seen(self.reader)
        projects = await seen.neighbours(Ref(type="Task", id=task), "of_project")
        if not projects:
            raise NoProject(f"the task {task} is linked to no project")
        return projects[0].id

    async def assigned(self, task: str) -> None:
        """Make the workspace, unless it is there or its project has no repository."""
        if self.directory.get(task) is not None:
            return
        project = await self.project(task)
        if project not in self.repositories:
            log.info("no workspace for %s: its project %s has no repository", task, project)
            return
        await asyncio.to_thread(self.made, task, project, self.repositories[project])

    def made(self, task: str, project: str, given: Repository) -> None:
        repository = (self.root / given.path).resolve()
        git = Git(repository)
        branch = self.directory.branch(task)
        tree = self.directory.tree(task)
        tree.parent.mkdir(parents=True, exist_ok=True)
        if git.run("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
            # Applied again after a rewind: the branch is there, and the workspace goes on from it.
            base = git.out("merge-base", given.branch, branch).strip()
            if not tree.exists():
                git.run("worktree", "add", "-q", str(tree), branch)
        else:
            base = git.out("rev-parse", given.branch).strip()
            git.run("worktree", "add", "-q", "-b", branch, str(tree), base)
        self.directory.put(Workspace(task=task, project=project, repository=str(repository), target=given.branch, branch=branch, base=base, tree=str(tree)))
        log.info("made the workspace of %s on %s, from %s of %s", task, branch, base[:12], project)

    def reported(self, task: str, message: str) -> None:
        """Commit what the worker changed, on the task's branch."""
        workspace = self.directory.get(task)
        if workspace is None or workspace.ended:
            return
        if Git(Path(workspace.tree)).commit(f"{message} of {task}"):
            log.info("committed %s of %s", message, task)

    def taken(self, task: str) -> None:
        """Merge the task's branch into the project's branch, then end the workspace."""
        workspace = self.directory.get(task)
        if workspace is None or workspace.ended:
            return
        repository = Git(Path(workspace.repository))
        current = repository.out("symbolic-ref", "--short", "HEAD").strip()
        if current != workspace.target:
            raise NotOnBranch(f"{workspace.repository} has {current} checked out, and a take of {task} merges into {workspace.target}")
        repository.merge(workspace.branch, f"Take {task}")
        log.info("merged %s into %s of %s", workspace.branch, workspace.target, workspace.project)
        self.ended(task)

    def ended(self, task: str) -> None:
        """Take the worktree away; the branch stays."""
        workspace = self.directory.get(task)
        if workspace is None or workspace.ended:
            return
        if Path(workspace.tree).exists():
            Git(Path(workspace.repository)).run("worktree", "remove", "--force", workspace.tree)
        self.directory.put(Workspace(**{**workspace.__dict__, "ended": True}))

    # -- the patch ---------------------------------------------------------------------

    def patch(self, task: str) -> Patch:
        workspace = self.directory.get(task)
        if workspace is None:
            raise NoWorkspaceYet(f"the task {task} has no workspace")
        git = Git(Path(workspace.repository))
        head = git.out("rev-parse", workspace.branch).strip()
        files = git.out("diff", "--name-only", workspace.base, head).split()
        return Patch(task=task, project=workspace.project, base=workspace.base, head=head, ended=workspace.ended, files=files, diff=git.out("diff", workspace.base, head))


class NoWorkspaceYet(NotFound):
    """A patch asked of a task that has no workspace: 404, as the app answers ``NotFound``."""


class NotOfTheTask(PermissionError):
    """A patch asked by a role that is no role of ``Work`` with the task in its record: 403, as the app answers a ``PermissionError``."""  # friction 025


class Workspaces(Plugin[WorkspacesConfig]):
    """Keeps a workspace for each assigned task in step with the log, and
    gives each task's patch to the roles of ``Work`` that took part in it.

    One step for each thing that a subclass might change: the consumer,
    the repositories that are checked, the hold of an ask, the routes."""

    needs = (Log, Runtime, KnowledgeService, RestApp)

    async def mount(self, ctx: Context) -> None:
        runtime = ctx.get(Runtime)
        protocol, _ = runtime.role(self.config.worker)
        directory = Directory((ctx.root / self.config.directory).resolve())
        directory.root.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self.checked, ctx.root)
        # The reader's role is asked now, so that a role that the gate does not have fails the plugin.
        await ctx.get(KnowledgeService).seen(self.config.reader)
        consumer = self.consumer(ctx, protocol.content_hash, directory)
        await ctx.enter(runtime.attach(ctx.id, consumer))
        ctx.on(Asking, lambda asking, next: self.held(consumer, asking, next))
        await ctx.enter(ctx.get(RestApp).include(self.router(runtime, consumer)))
        ctx.spawn(consumer.run, stop=consumer.stop)

    def consumer(self, ctx: Context, protocol: str, directory: Directory) -> TaskWorkspaces:
        return TaskWorkspaces(ctx.get(Log), ctx.get(KnowledgeService), self.config.reader, protocol, directory, self.config.repositories, ctx.root)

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
            Git(path).out("rev-parse", "--verify", f"refs/heads/{given.branch}")

    async def held(self, consumer: TaskWorkspaces, asking: Asking, next: Next[Asking]) -> Any:
        """An ask of the worker waits until the workspaces have applied
        each entry that the log had when the ask began: the entry that
        caused the ask is among them.  The dispatcher does not wait for a
        consumer (record 0001), so this one holds the ask itself."""
        if asking.role == self.config.worker:
            end = await asyncio.to_thread(consumer.log.end)
            if not await consumer.reached(end, self.config.hold):  # friction 024
                log.warning("the workspaces did not reach offset %d within %s seconds: the worker is asked as it is", end, self.config.hold)
        return await next()

    def router(self, runtime: Runtime, consumer: TaskWorkspaces) -> APIRouter:
        router = APIRouter(tags=["workspaces"])
        protocol, _ = runtime.role(self.config.worker)
        work = protocol.name

        @router.get("/workspaces/{task}/patch", responses={403: {"description": "The caller's role is no role of Work with the task in its record"}, 404: {"description": "The task has no workspace"}})
        async def patch(task: Annotated[str, InPath(description="The task's id")], caller: Caller) -> Patch:
            """The patch of a task: what its branch changed since the commit
            that its workspace began from, as git computes it.  For a role
            of Work whose record has the task: the lead, the worker, and the
            reviewer once a patch was reported."""
            if not caller.role.startswith(f"{work}/") or runtime.acting(caller.role).record({"taskId": task}) is None:
                raise NotOfTheTask(f"{caller.role} has no record of the task {task} of {work}")
            return await asyncio.to_thread(consumer.patch, task)

        return router
