"""The workshop: Kindling's actor of the role ``Work/workshop``, of the
role type ``Service``.  It does the git work of a task in its own turns,
and says what came of it in a message of the protocol.

    - id: workshop
      name: kindling.workshop:Workshop
      config:
        role: Work/workshop
        directory: .data/workspaces
        passes: 3
        image: python:3.13-slim
        containers: 2
        repositories:
          small: {path: /somewhere/small, branch: main, check: "python3 -m pytest -q"}

A project is given a repository by the deployment: a git repository on
the machine, by the project's id, with the branch that a taken commit is
merged into, the project's check, a shell command, if it has one, and the
image of its containers, when it is not the workshop's.  Each enactment of
``Work`` is one pass (``passId = <taskId>.p<attempt>``).  The workshop's
turns:

    after Assign    makes or reuses the task's workspace on kindling/<task>: Ready, with the branch's name
                    or cannot, and says why:                                 Unavailable, with the reason
    after Patch     commits what the worker changed, runs the check:         Sealed, with the commit's id and check result
    after Take      merges the taken commit, ends the workspace:             Merged, with the merge's commit
                    or cannot, and says why; project branch unchanged:       MergeFailed, with the reason
    after Return    if attempt < passes: keeps workspace alive:              Returned (outcome="fixes"), then opens pass attempt+1
                    if attempt >= passes: ends the workspace:                Returned (outcome="not_done")
    after Drop      ends the workspace; the branch stays:                    Dropped (outcome="not_done")

The check runs in a worktree of its own at the sealed commit, under
``checks/<task>/``, in a container of its own (``kindling.sandbox``), with
a time limit.  Its result is ``passed`` when it exits with 0, ``failed``
otherwise and when it is ended at its limit, and ``none`` when the project
names no check.  Its output is kept by the commit's id.  The deployment
names the check, never the model.  A machine without Docker, or without
the image, fails the workshop's mount when a project names a check.

Each way the work can fail in the domain is one of those messages.  Only a
bug raises.  Each turn is safe to ask twice: a second ask finds the
worktree, the commit, the check or the merge that the first made.

Before each ask of the worker, the task's workspace is put back to its
last commit, in the path of the ask, so that what a failed ask wrote is
gone.

The asks that run commands each have a container (iteration 8): each ask
of the worker, in a container on its task's workspace, in which
Kindling's MCP server runs the worker's commands; and each ask of the
workshop that seals a patch of a project with a check, whose check runs in
a container of its own.  The workshop's listener of ``Dispatching`` takes one of
``containers`` slots for such an ask, waiting while none is free, starts
the worker's container, goes on to the actor, and at the ask's end removes
the container and gives the slot back.  A container that Docker does not
start fails the ask with ``ContainerNotStarted`` (a ``TransientError``).
At its mount the workshop removes each container of its deployment that is
left, provides ``WorkshopInfo`` for sibling plugins (such as ``ShellMcp``),
and on startup (``ctx.ready``) resumes any returned pass whose successor
was not yet opened.

Its routes:

    GET /workspaces/{task}/patch?commit=    the difference from the commit that the workspace began from up to a commit of the task's branch, for a role of Work whose record has the task
    GET /workspaces/{task}/check?commit=    the check of a sealed commit, with its output, for the same roles
"""

# No ``from __future__ import annotations``: FastAPI reads the annotations of a route as they are.

import asyncio
from dataclasses import dataclass
import json
import logging
import re
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Path as InPath, Query
from firebox import Context, Next
from charter.engine import Engine
from charter.engine.types import Template
from charter.model.protocol import Protocol
from pydantic import BaseModel, Field

from tinderbox.host import Actor, Turn
from tinderbox.knowledge import NotFoundError
from tinderbox.limits import Slots
from tinderbox.rest import RestApp
from tinderbox.rest.deps import Caller
from tinderbox.runtime import DispatchFinished, Dispatching, RoleActor, RoleConfig, Runtime

from kindling.sandbox import DOCKER, Containers, NoImage, NoSandbox, Place, Rules, deployment_of
from kindling.workspace import (
    Directory,
    Git,
    MergeRefused,
    NoRepository,
    NoWorkspace,
    NotOfTheBranch,
    NotOnBranch,
    Workspace,
    WorkspaceError,
    parse_pass_id,
    pass_id,
    unlocked,
)

log = logging.getLogger(__name__)

COMMIT = re.compile(r"[0-9a-f]{7,64}")
"""What a commit's id is that a take names: a few hex digits, and no option of git's."""


class Repository(BaseModel):
    path: str
    """The repository, taken from the deployment's directory."""
    branch: str = "main"
    """The project's branch: a take merges into it, and it must be the one that is checked out."""
    check: str | None = None
    """The project's check, a shell command that the workshop runs on each sealed commit; none when the project has no check."""
    image: str | None = None
    """The image of the project's containers; the workshop's ``image`` when none."""


@dataclass(frozen=True)
class WorkshopInfo:
    """Typed Firebox service provided by ``Workshop`` so sibling plugins
    (such as ``ShellMcp``, ``ReviewMcp``, and ``Integrator``) share its
    workspace directory, docker program, repository configuration, and
    container concurrency slots without duplicating them in YAML."""

    directory: Path
    docker: str
    repositories: dict[str, Repository]
    root: Path | None = None
    containers: Containers | None = None
    slots: Slots | None = None
    default_image: str | None = None
    limit: float = 120.0
    contained: bool = False


class WorkshopConfig(RoleConfig):
    directory: str = ".data/workspaces"
    """Where the workspaces are kept, taken from the deployment's directory."""
    repositories: dict[str, Repository] = {}
    """The repository of each project, by the project's id."""
    lead: str = "Work/lead"
    """The role under which the workshop submits follow-up passes after a return."""
    worker: str = "Work/worker"
    """The role whose every ask begins at the last commit of its task's workspace, and runs in a container."""
    passes: int = Field(default=3, ge=1)
    """Maximum number of passes a task may take before a Return ends it as ``not_done``."""
    limit: float = 120.0
    """The seconds that a check may take."""
    docker: str = DOCKER
    """The ``docker`` program: a name on ``PATH``, or a path."""
    image: str | None = None
    """The image of every container, unless a project names its own.  It is never pulled."""
    containers: int = Field(default=2, ge=1)
    """How many containers exist at once."""
    memory: str = "1g"
    """The memory of one container, with no swap beyond it, in Docker's words."""
    processes: int = Field(default=256, ge=1)
    """The processes of one container."""
    processors: float = Field(default=2.0, gt=0)
    """The processors of one container."""


class Checked(BaseModel):
    """The project's check of one sealed commit, as the workshop keeps it."""

    task: str
    commit: str
    check: str
    """The command, as the deployment names it."""
    result: str
    """``passed`` or ``failed``."""
    status: int | None
    """The exit status; none when the check was ended at its time limit."""
    output: str
    """What the reviewer reads: the status or the time limit, then the end of what the check printed."""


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

    def __init__(
        self,
        directory: Directory,
        repositories: dict[str, Repository],
        root: Path,
        containers: Containers,
        limit: float,
        image: str | None = None,
        passes: int = 3,
    ) -> None:
        self.directory = directory
        self.repositories = repositories
        self.root = root
        self.containers = containers
        self.limit = limit
        self.default = image
        """The image of a project that names none."""
        self.passes = passes

    async def __call__(self, turn: Turn) -> Any:
        by: dict[str, Template] = {template["message"]: template for template in turn["templates"]}
        if "Ready" in by:
            return await asyncio.to_thread(self.prepare, by["Ready"], by["Unavailable"])
        if "Sealed" in by:
            return await self.seal(by["Sealed"])
        if "Merged" in by:
            return await asyncio.to_thread(self.merge, by["Merged"], by["MergeFailed"])
        if "Returned" in by:
            return await asyncio.to_thread(self.returned, by["Returned"])
        if "Dropped" in by:
            return await asyncio.to_thread(self.drop, by["Dropped"])
        raise UnknownTurn(f"the workshop has no step for a turn with {sorted(by)}")

    # -- the turns --------------------------------------------------------------------

    def prepare(self, ready: Template, unavailable: Template) -> Any:
        """``Ready`` with the task's branch, or ``Unavailable`` with why not."""
        task: str = ready["in"]["taskId"]
        project: str = unavailable["in"]["projectId"]
        try:
            workspace = self.made(task, project)
        except WorkspaceError as error:
            log.info("no workspace for %s: %s", task, error)
            return Engine.fill(unavailable, {"reason": str(error), "outcome": "not_done"})
        return Engine.fill(ready, {"workspace": workspace.branch})

    async def seal(self, sealed: Template) -> Any:
        """Commit what the worker changed and run the project's check on
        it; ``Sealed`` with the commit's id and the check's result.  With
        nothing changed, the commit is the branch's last one."""
        task: str = sealed["in"]["taskId"]
        attempt: int = sealed["in"]["attempt"]
        workspace = self.directory.open(task)
        commit = await asyncio.to_thread(self.committed, workspace, attempt)
        result = await self.checked(workspace, commit)
        return Engine.fill(sealed, {"commit": commit, "check": result})

    def merge(self, merged: Template, failed: Template) -> Any:
        """``Merged`` with the merge's commit, or ``MergeFailed`` with why
        not.  Either way the workspace ends."""
        task: str = merged["in"]["taskId"]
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

    def returned(self, returned: Template) -> Any:
        """After ``Return``: if ``attempt < passes`` keep the worktree alive
        and send ``Returned(outcome="fixes")``; otherwise remove the worktree
        and send ``Returned(outcome="not_done")``."""
        task: str = returned["in"]["taskId"]
        attempt: int = returned["in"]["attempt"]
        if attempt < self.passes:
            return Engine.fill(returned, {"outcome": "fixes"})
        self.ended(self.kept(task))
        return Engine.fill(returned, {"outcome": "not_done"})

    def drop(self, dropped: Template) -> Any:
        """End the workspace; ``Dropped``."""
        task: str = dropped["in"]["taskId"]
        self.ended(self.kept(task))
        return Engine.fill(dropped, {"outcome": "not_done"})

    # -- the check --------------------------------------------------------------------

    async def checked(self, workspace: Workspace, commit: str) -> str:
        """The result of the project's check on *commit*: the one kept, or
        a new run of it in a worktree of its own at that commit."""
        check = self.repositories[workspace.project].check
        if check is None:
            return "none"
        kept = self.kept_check(workspace.task, commit)
        if kept is not None:
            return kept.result
        image = self.image(workspace.project)
        if image is None:
            raise NoImage(f"the project {workspace.project} names a check and no image: the workshop's mount refuses that")
        place = await asyncio.to_thread(self.checkout, workspace, commit)
        name = self.containers.name("check", workspace.task)
        try:
            await self.containers.start(name, image, place)
            ran = await self.containers.run(name, check, place.workspace, self.limit)
        finally:
            await self.containers.remove(name)
            await asyncio.to_thread(self.cleared, workspace, place)
        done = Checked(task=workspace.task, commit=commit, check=check, result="passed" if ran.status == 0 else "failed", status=ran.status, output=ran.said())
        await asyncio.to_thread(self.keep_check, done)
        log.info("the check of %s at %s: %s", workspace.task, commit[:12], done.result)
        return done.result

    def image(self, project: str) -> str | None:
        """The image of *project*'s containers, or ``None`` when neither the project nor the workshop names one."""
        given = self.repositories.get(project)
        return (given.image if given is not None else None) or self.default

    def checkout(self, workspace: Workspace, commit: str) -> Place:
        """A detached worktree at *commit* for the check, new: what an ask
        before left is gone."""
        place = Place(workspace=self.directory.checks(workspace.task) / commit, repository=Path(workspace.repository))
        self.cleared(workspace, place)
        place.workspace.parent.mkdir(parents=True, exist_ok=True)
        Git(Path(workspace.repository)).run("worktree", "add", "-q", "--detach", str(place.workspace), commit)
        return place

    def cleared(self, workspace: Workspace, place: Place) -> None:
        """Take the check's worktree away."""
        repository = Git(Path(workspace.repository))
        if place.workspace.exists():
            unlocked(place.workspace)
            repository.run("worktree", "remove", "--force", str(place.workspace))
        repository.run("worktree", "prune")

    def check_file(self, task: str, commit: str) -> Path:
        return self.directory.checks(task) / f"{commit}.json"

    def kept_check(self, task: str, commit: str) -> Checked | None:
        file = self.check_file(task, commit)
        return Checked.model_validate_json(file.read_text(encoding="utf-8")) if file.exists() else None

    def keep_check(self, done: Checked) -> None:
        file = self.check_file(done.task, done.commit)
        written = file.with_suffix(".json.new")
        written.write_text(json.dumps(done.model_dump(), indent=2), encoding="utf-8")
        written.replace(file)

    # -- the git work -----------------------------------------------------------------

    def committed(self, workspace: Workspace, attempt: int) -> str:
        """Commit what is in the workspace; the id of the branch's last commit."""
        tree = Git(Path(workspace.tree))
        if tree.commit(f"Patch {attempt} of {workspace.task}"):
            log.info("committed Patch %d of %s", attempt, workspace.task)
        return tree.head()

    def made(self, task: str, project: str) -> Workspace:
        """The task's workspace: the open one that is there, or a new worktree
        on the branch ``kindling/<task>`` from the project's branch."""
        found = self.directory.get(task)
        if found is not None:
            if found.ended:
                raise NoWorkspace(f"the task {task} has ended, and its workspace with it")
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
            unlocked(Path(workspace.tree))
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


class NoWorkspaceYet(NotFoundError):
    """A patch asked of a task that has no workspace, or up to a commit that is not of its branch: 404, as the app answers ``NotFoundError``."""


class NotOfTheTask(PermissionError):
    """A patch asked by a role that is no role of ``Work`` with the task in its record: 403, as the app answers a ``PermissionError``."""  # friction 025


class Workshop(RoleActor[WorkshopConfig]):
    """Gives ``Work/workshop`` its actor, puts a workspace back before each
    ask of the worker, gives each ask that runs commands its container
    under a limit, opens follow-up passes after a ``Return`` within the
    configured pass budget, provides ``WorkshopInfo`` for sibling plugins,
    and gives each task's patch to the roles of ``Work`` that take part in
    it.

    One step for each thing that a subclass might change: the actor, the
    repositories that are checked, the containers, the reset before an
    ask, the hold of an ask, pass continuation, the routes."""

    needs = (Runtime, RestApp)
    provides = (WorkshopInfo,)
    slots: Slots
    """The containers that may exist at once, counted."""
    contained: bool
    """Whether the asks that run commands have containers: this machine has Docker."""

    async def mount(self, ctx: Context) -> None:
        await asyncio.to_thread(self.checked, ctx.root)
        bench = self.bench(ctx)
        self.contained = await asyncio.to_thread(self.confined, bench.containers)
        self.slots = Slots(self.config.containers)
        bench.directory.root.mkdir(parents=True, exist_ok=True)
        if self.contained:
            left = await bench.containers.remove_left()
            if left:
                log.info("removed the containers that a deployment before left: %s", ", ".join(left))
            # A task that the kernel left behind may still have one.
            ctx.defer(bench.containers.remove_left)
        else:
            log.warning("no containers: the program %r is not there or its daemon does not answer, so no command runs", self.config.docker)
        await super().mount(ctx)  # friction 031
        runtime = ctx.get(Runtime)
        protocol, role = runtime.role(self.config.role)
        ctx.provide(
            WorkshopInfo,
            WorkshopInfo(
                directory=bench.directory.root,
                docker=self.config.docker,
                repositories=dict(self.config.repositories),
                root=ctx.root,
                containers=bench.containers,
                slots=self.slots,
                default_image=self.config.image,
                limit=self.config.limit,
                contained=self.contained,
            ),
        )
        ctx.on(Dispatching, lambda dispatching, next: self.held(bench, dispatching, next))
        ctx.on(DispatchFinished, lambda finished: self.continued(runtime, protocol, role, finished))
        ctx.ready(lambda: self.resume_passes(runtime, bench.directory))
        await ctx.enter(ctx.get(RestApp).include(self.router(runtime, bench.directory)))

    def actor(self, ctx: Context, protocol: Protocol, role: str) -> Actor:
        return self.bench(ctx)

    def directory(self, ctx: Context) -> Directory:
        return Directory((ctx.root / self.config.directory).resolve())

    def bench(self, ctx: Context) -> Bench:
        return Bench(
            self.directory(ctx),
            self.config.repositories,
            ctx.root,
            self.containers(ctx),
            self.config.limit,
            self.config.image,
            self.config.passes,
        )

    def containers(self, ctx: Context) -> Containers:
        """The containers of this deployment, by its directory of workspaces, with the limits of the entry."""
        rules = Rules(memory=self.config.memory, processes=self.config.processes, processors=self.config.processors)
        return Containers(deployment_of(self.directory(ctx).root), self.config.docker, rules)

    def confined(self, containers: Containers) -> bool:
        """Whether the asks have containers.  A project that names a check
        needs Docker and an image: without them the workshop is not
        mounted, and no check runs outside a container.  Each image that
        is named must be on this machine, since none is pulled."""
        named = sorted(project for project, given in self.config.repositories.items() if given.check is not None)
        if not containers.available():
            if named:
                raise NoSandbox(f"the projects {', '.join(named)} name a check, and the program {containers.program!r} is not there or its daemon does not answer")
            return False
        images = {one for one in (self.config.image, *(given.image for given in self.config.repositories.values())) if one is not None}
        missing = sorted(image for image in images if not containers.has(image))
        if missing:
            raise NoImage(f"the images {', '.join(missing)} are not on this machine, and none is pulled")
        bare = [project for project in named if (self.config.repositories[project].image or self.config.image) is None]
        if bare:
            raise NoImage(f"the projects {', '.join(bare)} name a check and no image, and the workshop names none")
        return True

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

    # -- pass continuation ------------------------------------------------------------

    def continued(self, runtime: Runtime, protocol: Protocol, role: str, finished: DispatchFinished) -> None:
        """After ``Work/workshop`` completes a dispatch, if it accepted
        ``Returned(outcome="fixes")`` with ``attempt < passes``, submit
        ``Assign`` for the next pass."""
        result = finished.result
        if result["protocol"] != protocol.content_hash or result["role"] != role:
            return
        submitted = result["submitted"]
        if submitted is None or submitted["outcome"]["outcome"] != "accepted":
            return
        self.maybe_open_next(runtime, result["keys"])

    def resume_passes(self, runtime: Runtime, directory: Directory) -> None:
        """On startup (``ctx.ready``), scan open workspaces and open the
        successor pass for any returned pass whose next pass was not yet
        submitted before a crash."""
        workshop = runtime.acting(self.config.role)
        for workspace in directory.open_workspaces():
            attempt = 1
            while attempt < self.config.passes:
                keys = {"passId": pass_id(workspace.task, attempt)}
                if workshop.record(keys) is None:
                    break
                self.maybe_open_next(runtime, keys)
                attempt += 1

    def maybe_open_next(self, runtime: Runtime, keys: dict[str, Any]) -> bool:
        """Open pass ``attempt + 1`` when *keys* holds ``Returned(outcome="fixes")``
        with ``attempt < passes`` and the successor pass does not exist yet."""
        record = runtime.acting(self.config.role).record(keys)
        if record is None:
            return False
        sent_messages = {message for cell in record["cells"] for message in cell["messages"]}
        if "Returned" not in sent_messages:
            return False
        vals: dict[str, Any] = {name: value for cell in record["cells"] for name, value in cell["values"].items()}
        if vals.get("outcome") != "fixes":
            return False
        attempt: int = vals["attempt"]
        if attempt >= self.config.passes:
            return False
        task: str = vals["taskId"]
        next_id = pass_id(task, attempt + 1)
        lead = runtime.acting(self.config.lead)
        if lead.record({"passId": next_id}) is not None:
            return False
        opening = lead.opening()
        if opening is None:
            return False
        [template] = [template for template in opening["templates"] if template["message"] == "Assign"]
        tx = Engine.fill(
            template,
            {
                "passId": next_id,
                "taskId": task,
                "projectId": vals["projectId"],
                "title": vals["title"],
                "brief": vals["brief"],
                "assignedBy": vals["assignedBy"],
                "attempt": attempt + 1,
                "priorCommit": vals["commit"],
                "priorFix": vals["fix"],
            },
        )
        submitted = lead.submit(tx, by="workshop")
        log.info("opened pass %s for %s (attempt %d): %s", next_id, task, attempt + 1, submitted["outcome"]["outcome"])
        return submitted["outcome"]["outcome"] == "accepted"

    # -- containers and reset around asks ---------------------------------------------

    async def held(self, bench: Bench, dispatching: Dispatching, next: Next[Dispatching]) -> Any:
        """Before an ask of the worker, its task's workspace is put back to
        its last commit; the worker is asked only after ``Ready``, so the
        workspace is there.  An ask that runs commands then waits for a
        slot, has its container, and gives both back at its end."""
        if dispatching.role == self.config.worker:
            [given] = {template["keys"]["passId"] for template in dispatching.turn["templates"]}
            task, _ = parse_pass_id(given)
            await asyncio.to_thread(bench.reset, task)
            workspace = bench.directory.open(task)
            image = bench.image(workspace.project)
            if self.contained and image is not None:
                return await self.held_in(bench, "work", workspace, image, next)
            return await next()
        if dispatching.role == self.config.role and self.contained:
            workspace = self.sealing_a_check(bench, dispatching)
            if workspace is not None:
                # The check's container is started by the actor, on the worktree that it makes.
                return await self.held_in(bench, "check", workspace, None, next)
        return await next()

    def sealing_a_check(self, bench: Bench, dispatching: Dispatching) -> Workspace | None:
        """The workspace of an ask of the workshop that seals a patch of a project with a check, or ``None``."""
        if not any(template["message"] == "Sealed" for template in dispatching.turn["templates"]):
            return None
        [given] = {template["keys"]["passId"] for template in dispatching.turn["templates"]}
        task, _ = parse_pass_id(given)
        workspace = bench.directory.get(task)
        given_repo = self.config.repositories.get(workspace.project) if workspace is not None else None
        return workspace if given_repo is not None and given_repo.check is not None else None

    async def held_in(self, bench: Bench, kind: str, workspace: Workspace, image: str | None, next: Next[Dispatching]) -> Any:
        """The ask with a slot and the container *kind* of its task: the
        container is started here when *image* is given, and removed here
        in any case, when the ask has ended, failed or been cancelled."""
        name = bench.containers.name(kind, workspace.task)
        await self.slots.acquire()
        try:
            if image is not None:
                starting = asyncio.ensure_future(bench.containers.start(name, image, Place(Path(workspace.tree), Path(workspace.repository))))
                try:
                    await asyncio.shield(starting)
                except asyncio.CancelledError:
                    # The start is let end, so that the container that it made is removed below.
                    await asyncio.wait({starting})
                    if not starting.cancelled():
                        starting.exception()
                    raise
            return await next()
        finally:
            await bench.containers.remove(name)
            self.slots.release()

    # -- HTTP routes ------------------------------------------------------------------

    def has_task(self, runtime: Runtime, work: str, role: str, task: str) -> bool:
        """Whether *role* is a role of *work* whose record has any pass of *task*."""
        if not role.startswith(f"{work}/"):
            return False
        client = runtime.acting(role)
        return any(client.record({"passId": pass_id(task, attempt)}) is not None for attempt in range(1, self.config.passes + 1))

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
            if not any(self.has_task(runtime, work, role_name, task) for role_name in caller.roles):
                raise NotOfTheTask(f"{caller.role} has no record of the task {task} of {work}")
            return await asyncio.to_thread(self.patch, directory, task, commit)

        @router.get("/workspaces/{task}/check", responses={403: {"description": "The caller's role is no role of Work with the task in its record"}, 404: {"description": "The commit has no check that was run: the project names none, or it is not a sealed commit of the task"}})
        async def check(
            task: Annotated[str, InPath(description="The task's id")],
            caller: Caller,
            commit: Annotated[str, Query(description="A sealed commit of the task, as a sealed patch names it")],
        ) -> Checked:
            """The project's check of a sealed commit of a task: its command,
            its result and its output.  For the roles that read the patch."""
            if not any(self.has_task(runtime, work, role_name, task) for role_name in caller.roles):
                raise NotOfTheTask(f"{caller.role} has no record of the task {task} of {work}")
            return await asyncio.to_thread(self.check, directory, task, commit)

        return router

    def check(self, directory: Directory, task: str, commit: str) -> Checked:
        file = directory.checks(task) / f"{commit}.json" if COMMIT.fullmatch(commit) is not None else None
        if file is None or not file.exists():
            raise NoWorkspaceYet(f"no check was run on {commit!r} of the task {task}")
        return Checked.model_validate_json(file.read_text(encoding="utf-8"))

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
