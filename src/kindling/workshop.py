"""``Work/workshop`` service actor, container lifecycle middleware, and patch/check HTTP routes.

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

Each enactment of ``Work`` represents one pass (``passId = <taskId>.p<attempt>``).
``Workshop`` handles every git and check operation as a protocol turn:

    after Assign      Create or reuse worktree on kindling/<task>  -> Ready (or Unavailable)
    after Patch       Commit worktree changes and run project check -> Sealed (commit + check result)
    after Checkpoint  Commit partial progress, keep/end tree        -> Checkpointed (opens attempt+1 if fixes)
    after Take        Merge commit into target branch, remove tree  -> Merged (or MergeFailed)
    after Return      Keep tree if attempt < passes, else remove    -> Returned (opens attempt+1 if fixes)
    after Drop        Remove worktree (branch stays)                -> Dropped (outcome="not_done")

Project checks run in a detached worktree under ``checks/<task>/`` inside a
dedicated Docker container (``kindling.sandbox``) with a wall-clock timeout.
Results are persisted per commit SHA as ``passed``, ``failed`` (including
timeouts), or ``none``. Mount fails fast if any project configures a ``check``
without local Docker and the required image.

Every turn is idempotent across retries: re-running a turn reuses any existing
worktree, commit, check result, or merge. Before each ``Work/worker`` dispatch,
the middleware resets the worktree to ``HEAD``, acquires a container slot,
starts the container, and cleans up both on exit.

HTTP routes (accessible to ``Work`` roles participating in the task):

    GET /workspaces/{task}/patch?commit=    Unified diff from workspace base up to commit (or branch HEAD)
    GET /workspaces/{task}/check?commit=    Saved check command, result, exit status, and output for a commit
"""

# Omit ``from __future__ import annotations`` so FastAPI evaluates route annotations at runtime.

import asyncio
from dataclasses import dataclass, field
import json
import logging
import re
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Path as InPath, Query
from firebox import Context, Next
from charter.engine import Engine
from charter.engine.types import Template
from charter.model.protocol import Protocol
from pydantic import BaseModel, Field

from tinderbox.actors.memory import MemoryStore
from tinderbox.host import Actor, Turn
from tinderbox.knowledge import NotFoundError
from tinderbox.limits import Slots
from tinderbox.rest import RestApp
from tinderbox.rest.deps import Caller
from tinderbox.runtime import DispatchFinished, Dispatching, RoleActor, RoleConfig, Runtime

from kindling.delta import check_disjoint_target_files, parse_delta_from_mapping
from kindling.sandbox import DOCKER, Containers, NoImage, NoSandbox, Place, Rules, deployment_of, python_entry_points_setup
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
    parse_round_id,
    pass_id,
    round_pass_id,
    unlocked,
)

log = logging.getLogger(__name__)

COMMIT = re.compile(r"[0-9a-f]{7,64}")
"""Valid hex commit SHA pattern (prevents git flag injection)."""
REVIEW_CWD_FILE = ".review-cwd"
"""Pointer file under ``checks/<task>/`` recording the active unique throwaway review worktree path."""


class Repository(BaseModel):
    path: str
    """Repository path, resolved relative to the deployment root."""
    branch: str = "main"
    """Target branch for merges (must be checked out in the repository)."""
    check: str | None = None
    """Authoritative shell check run on sealed commits and root slice reduces inside a container."""
    fast_check: str | None = None
    """Optional fast mechanical syntax/compile check for internal slices (e.g. ``cargo check --tests --offline``)."""
    scoped_check: str | None = None
    """Optional mechanical diff-scoped test template using ``{test_files}`` / ``{files}`` for internal reduces."""
    image: str | None = None
    """Docker image for this project's containers (falls back to ``WorkshopConfig.image``)."""
    tools: list[str] = Field(default_factory=list)
    """Optional preinstalled toolchain commands declared for this project (merged with image ``kindling.tools`` label)."""
    env: dict[str, str] = Field(default_factory=dict)
    """Optional per-project container environment variables."""
    setup: list[str] = Field(default_factory=list)
    """Optional offline startup commands run inside fresh containers before agent/check commands."""
    memory: str | None = None
    """Optional per-project container memory limit override (e.g. ``2g``)."""
    processes: int | None = Field(default=None, ge=1)
    """Optional per-project container PID limit override."""
    processors: float | None = Field(default=None, gt=0)
    """Optional per-project container CPU limit override."""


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
    passes: int = 3
    image_tools: dict[str, list[str]] = field(default_factory=dict)
    task_profiles: dict[str, Any] = field(default_factory=dict)
    merge_gates: dict[str, tuple[bool, str]] = field(default_factory=dict)

    def passes_for(self, task_id: str) -> int:
        """Return the effective pass budget for *task_id* (honoring any resolved ``OperatingProfile``)."""
        profile = self.task_profiles.get(task_id)
        if profile is not None:
            resolved = getattr(profile, "passes", None)
            if isinstance(resolved, int) and resolved >= 1:
                return resolved
        return self.passes

    def register_repository(self, project: str, repository: Repository) -> None:
        """Hot-register or update *project*'s repository config across Workshop and SliceBench."""
        self.repositories[project] = repository

    def unregister_repository(self, project: str) -> None:
        """Remove a dynamically registered repository for *project*."""
        self.repositories.pop(project, None)

    def container_spec(self, project: str) -> tuple[str | None, Rules | None, dict[str, str], tuple[str, ...]]:
        """Return ``(image, rules_override, extra_env, setup_commands)`` for *project*."""
        repo = self.repositories.get(project)
        image = (repo.image if repo is not None else None) or self.default_image
        if repo is None:
            return image, None, {}, ()
        rules: Rules | None = None
        if any(v is not None for v in (repo.memory, repo.processes, repo.processors)):
            base = self.containers.rules if self.containers is not None else Rules()
            rules = Rules(
                memory=repo.memory or base.memory,
                processes=repo.processes or base.processes,
                processors=repo.processors or base.processors,
                scratch=base.scratch,
            ).checked()
        raw_path = Path(repo.path)
        repo_path = (self.root / raw_path).resolve() if (self.root is not None and not raw_path.is_absolute()) else raw_path
        env, setup = python_entry_points_setup(repo_path, existing_env=repo.env, existing_setup=repo.setup)
        return image, rules, env, setup

    def sandbox_summary(self, project: str) -> str | None:
        """Return a concise one-line summary of *project*'s container image and preinstalled tools."""
        repo = self.repositories.get(project)
        image = (repo.image if repo is not None else None) or self.default_image
        if not image:
            return None
        merged: list[str] = []
        for tok in [*(self.image_tools.get(image) or ()), *(repo.tools if repo is not None else ())]:
            if tok and tok not in merged:
                merged.append(tok)
        tools_part = f" | tools={', '.join(merged)}" if merged else ""
        check_part = f" | repo_check={repo.check}" if (repo is not None and repo.check) else ""
        return f"image={image}{tools_part}{check_part} | network=disabled"


class WorkshopConfig(RoleConfig):
    directory: str = ".data/workspaces"
    """Workspace storage directory, resolved relative to the deployment root."""
    repositories: dict[str, Repository] = {}
    """Project repositories keyed by project ID."""
    lead: str = "Work/lead"
    """Role used to submit follow-up passes after a ``Return``."""
    worker: str = "Work/worker"
    """Worker role whose dispatches reset the worktree and run inside a container."""
    reviewer: str = "Work/reviewer"
    """Reviewer role whose dispatches receive a throwaway detached-worktree container at the sealed commit."""
    passes: int = Field(default=3, ge=1)
    """Maximum number of passes before a ``Return`` ends the task as ``not_done``."""
    max_delegation_depth: int = Field(default=2, ge=0)
    """Maximum recursive nesting depth for in-band fractal ``Delegate`` pulls."""
    max_delegation_rounds: int = Field(default=3, ge=1)
    """Maximum number of ``Delegate`` rounds allowed per pass of a builder."""
    max_delegation_children: int = Field(default=4, ge=1)
    """Maximum number of parallel children spawned by a single ``Delegate`` pull."""
    limit: float = 120.0
    """Timeout in seconds for project check commands."""
    docker: str = DOCKER
    """Docker CLI binary name on ``PATH`` or explicit filesystem path."""
    image: str | None = None
    """Default Docker image for containers (never pulled)."""
    containers: int = Field(default=2, ge=1)
    """Maximum concurrent sandbox containers across the deployment."""
    memory: str = "1g"
    """Per-container memory limit (no swap) in Docker syntax."""
    processes: int = Field(default=256, ge=1)
    """Per-container PID limit."""
    processors: float = Field(default=2.0, gt=0)
    """Per-container CPU limit."""


class Checked(BaseModel):
    """Persisted result of running a project's check command on a sealed commit."""

    task: str
    commit: str
    check: str
    """Configured shell command that was executed."""
    result: str
    """``passed`` or ``failed``."""
    status: int | None
    """Process exit status, or ``None`` if terminated at the timeout."""
    output: str
    """Formatted status header followed by the trailing command output."""


class NotARepository(RuntimeError):
    """Raised when a configured project path is not a git repo root or lacks its target branch."""


class TheFactoryItself(RuntimeError):
    """Raised when a configured project repository points to the Kindling checkout itself."""


class UnknownTurn(RuntimeError):
    """Raised when ``Bench`` receives a turn with no recognized ``Work/workshop`` template."""


@dataclass
class _ChildSpec:
    """Metadata recorded for a delegated child ``Work`` enactment."""

    parent_pass_id: str
    parent_task: str
    project: str
    depth: int
    mode: str
    title: str
    base_commit: str


@dataclass
class _PendingDelegation:
    """In-flight fan-out awaiting child ``Work`` enactments before resuming the parent round."""

    parent_pass_id: str
    parent_task: str
    project: str
    title: str
    brief: str
    assigned_by: str
    attempt: int
    round_num: int
    wip_commit: str
    child_tasks: list[str]
    results: dict[str, dict[str, Any]] = field(default_factory=dict)


def _parse_delegations(raw: str) -> list[dict[str, Any]]:
    """Parse ``Delegate.delegations`` JSON (or fenced JSON) into normalized child specs
    with optional typed Delta-Spec slots (``targetFiles``, ``added``, ``modified``,
    ``removed``, ``unchanged``, ``verifyCmd``)."""
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    data = json.loads(text)
    if isinstance(data, dict) and isinstance(data.get("children"), list):
        data = data["children"]
    if not isinstance(data, list) or not data:
        raise ValueError("delegations must be a non-empty JSON list of {mode, title, brief} objects")
    parsed: list[dict[str, Any]] = []
    for idx, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"delegation item {idx} must be an object")
        mode = str(item.get("mode") or "scout").strip().lower()
        if mode not in ("scout", "builder"):
            mode = "scout"
        title = str(item.get("title") or f"Subtask {idx}").strip()
        delta = parse_delta_from_mapping(item)
        brief = str(item.get("brief") or item.get("query") or "").strip()
        if not brief and delta.is_empty():
            raise ValueError(f"delegation item {idx} is missing a non-empty 'brief' (or Delta contract)")
        parsed.append(
            {
                "mode": mode,
                "title": title,
                "brief": brief or title,
                "target_files": delta.target_files,
                "delta_section": delta.format_brief_section(),
            }
        )
    return parsed


def _format_delegation_results(pending: _PendingDelegation) -> str:
    """Format strictly factual child results (commits, checks, cited findings) for the resumed parent builder."""
    lines = [
        f"## Delegated Results (Round {pending.round_num + 1})",
        "Your WIP edits are still on disk at HEAD. Inspect or integrate any verified child commits below, then verify and submit `Patch` (or delegate again if needed):",
        "",
    ]
    for idx, child_task in enumerate(pending.child_tasks, start=1):
        res = pending.results.get(child_task, {})
        mode = res.get("mode", "scout")
        title = res.get("title", child_task)
        status = res.get("status", "unknown")
        branch = res.get("branch", "")
        commit = res.get("commit", "")
        check = res.get("check", "none")
        summary = str(res.get("summary") or "").strip()
        lines.append(f"### Child {idx}: {title} (`{child_task}`, mode=`{mode}`, status=`{status}`)")
        if mode == "builder" and commit:
            lines.append(f"- **Branch / Commit:** `{branch}` (`{commit}`) | **Check:** `{check}`")
            lines.append(f"- **To inspect or integrate:** `git diff {pending.wip_commit[:12]}..{commit[:12]}` / `git cherry-pick {commit[:12]}` / `git merge --no-commit {commit[:12]}`")
        if summary:
            lines.append(summary)
        lines.append("")
    return "\n".join(lines).strip()


class Bench:
    """Actor implementation for ``Work/workshop``.

    Dispatches each protocol turn (``prepare``, ``seal``, ``merge``, ``returned``,
    ``drop``) and executes blocking git operations in a worker thread.
    """

    def __init__(
        self,
        directory: Directory,
        repositories: dict[str, Repository],
        root: Path,
        containers: Containers,
        limit: float,
        image: str | None = None,
        passes: int = 3,
        task_profiles: dict[str, Any] | None = None,
        merge_gates: dict[str, tuple[bool, str]] | None = None,
        delegation_children: dict[str, _ChildSpec] | None = None,
        max_delegation_rounds: int = 3,
    ) -> None:
        self.directory = directory
        self.repositories = repositories
        self.root = root
        self.containers = containers
        self.limit = limit
        self.default = image
        """Default Docker image when a project does not specify its own."""
        self.passes = passes
        self.task_profiles: dict[str, Any] = task_profiles if task_profiles is not None else {}
        self.merge_gates: dict[str, tuple[bool, str]] = merge_gates if merge_gates is not None else {}
        self.delegation_children: dict[str, _ChildSpec] = delegation_children if delegation_children is not None else {}
        self.max_delegation_rounds = max_delegation_rounds

    def effective_passes(self, task: str) -> int:
        """Return resolved ``OperatingProfile.passes`` for *task* when present, else ``self.passes``."""
        profile = self.task_profiles.get(task)
        if profile is not None:
            resolved = getattr(profile, "passes", None)
            if isinstance(resolved, int) and resolved >= 1:
                return resolved
        return self.passes

    async def __call__(self, turn: Turn) -> Any:
        by: dict[str, Template] = {template["message"]: template for template in turn["templates"]}
        if "Ready" in by:
            return await asyncio.to_thread(self.prepare, by["Ready"], by["Unavailable"])
        if "Delegated" in by:
            return await asyncio.to_thread(self.delegated, by["Delegated"])
        if "Sealed" in by or "ChildDone" in by:
            return await self.seal(by.get("Sealed"), by.get("ChildDone"))
        if "Checkpointed" in by:
            return await asyncio.to_thread(self.checkpointed, by["Checkpointed"])
        if "Merged" in by:
            return await asyncio.to_thread(self.merge, by["Merged"], by["MergeFailed"])
        if "Returned" in by:
            return await asyncio.to_thread(self.returned, by["Returned"])
        if "Dropped" in by:
            return await asyncio.to_thread(self.drop, by["Dropped"])
        raise UnknownTurn(f"the workshop has no step for a turn with {sorted(by)}")

    # -- protocol turns ---------------------------------------------------------------

    def prepare(self, ready: Template, unavailable: Template) -> Any:
        """Create or reuse the task workspace and return ``Ready`` or ``Unavailable``."""
        task: str = ready["in"]["taskId"]
        project: str = unavailable["in"]["projectId"]
        try:
            workspace = self.made(task, project)
        except WorkspaceError as error:
            log.info("no workspace for %s: %s", task, error)
            return Engine.fill(unavailable, {"reason": str(error), "outcome": "not_done"})
        return Engine.fill(ready, {"workspace": workspace.branch})

    def delegated(self, delegated: Template) -> Any:
        """Handle in-band fractal ``Delegate``: commit builder WIP and keep the worktree
        alive while child ``Work`` enactments run (``outcome='fixes'``), or terminate cleanly
        (``outcome='not_done'``) once ``max_delegation_rounds`` is exhausted."""
        task: str = delegated["in"]["taskId"]
        attempt: int = delegated["in"]["attempt"]
        _, _, round_num = parse_round_id(str(delegated["keys"]["passId"]))
        workspace = self.kept(task)
        if not workspace.ended:
            commit = self.committed(workspace, attempt, label="Delegate WIP")
        else:
            commit = Git(Path(workspace.repository)).head(workspace.branch)
        if round_num >= self.max_delegation_rounds:
            if not workspace.ended:
                self.ended(workspace)
            return Engine.fill(delegated, {"commit": commit, "outcome": "not_done"})
        return Engine.fill(delegated, {"commit": commit, "outcome": "fixes"})

    async def seal(self, sealed: Template | None, child_done: Template | None = None) -> Any:
        """Commit worktree changes and run the project check.

        Root tasks return ``Sealed`` to the mandatory adversarial breaker (``Work/reviewer``).
        Delegated child tasks return ``ChildDone`` directly to parent orchestration without
        mutating the target branch or burning an extra reviewer turn.
        """
        active = sealed or child_done
        assert active is not None
        task: str = active["in"]["taskId"]
        attempt: int = active["in"]["attempt"] if "attempt" in active["in"] else 1
        workspace = self.directory.open(task)
        child_spec = self.delegation_children.get(task)
        if child_spec is not None and child_done is not None:
            if child_spec.mode == "scout":
                commit = await asyncio.to_thread(lambda: Git(Path(workspace.tree)).head())
                result = "none"
            else:
                commit = await asyncio.to_thread(self.committed, workspace, attempt)
                result = await self.checked(workspace, commit)
            await asyncio.to_thread(self.ended, workspace)
            patch_summary = str(child_done["in"].get("patch") or "")
            return Engine.fill(
                child_done,
                {"commit": commit, "check": result, "childResult": patch_summary, "outcome": "done"},
            )
        assert sealed is not None
        commit = await asyncio.to_thread(self.committed, workspace, attempt)
        result = await self.checked(workspace, commit)
        return Engine.fill(sealed, {"commit": commit, "check": result})

    def merge(self, merged: Template, failed: Template) -> Any:
        """Merge the taken commit into the target branch, remove the worktree,
        and return ``Merged`` or ``MergeFailed``."""
        task: str = merged["in"]["taskId"]
        taken: str = merged["in"]["taken"]
        workspace = self.kept(task)
        gate = self.merge_gates.get(f"{task}:{taken}") or self.merge_gates.get(task)
        if gate is not None and gate[0]:
            log.warning("blast-radius merge gate blocked autonomous merge of %s (%s): %s", task, taken[:12], gate[1])
            self.ended(workspace)
            return Engine.fill(failed, {"reason": f"blast_radius merge gate: {gate[1]}", "outcome": "not_done"})
        try:
            merge = self.merged(workspace, taken)
        except WorkspaceError as error:
            log.info("did not merge %s of %s: %s", taken, task, error)
            self.ended(workspace)
            return Engine.fill(failed, {"reason": str(error), "outcome": "not_done"})
        self.ended(workspace)
        return Engine.fill(merged, {"merge": merge, "outcome": "done"})

    def checkpointed(self, checkpointed: Template) -> Any:
        """Handle ``Checkpoint``: commit partial progress, keep the worktree and
        return ``outcome='fixes'`` while ``attempt < passes``; otherwise remove
        it with ``outcome='not_done'``."""
        task: str = checkpointed["in"]["taskId"]
        attempt: int = checkpointed["in"]["attempt"]
        workspace = self.kept(task)
        if not workspace.ended:
            commit = self.committed(workspace, attempt, label="Checkpoint")
        else:
            commit = Git(Path(workspace.repository)).head(workspace.branch)
        if attempt < self.effective_passes(task):
            return Engine.fill(checkpointed, {"commit": commit, "outcome": "fixes"})
        self.ended(workspace)
        return Engine.fill(checkpointed, {"commit": commit, "outcome": "not_done"})

    def returned(self, returned: Template) -> Any:
        """Handle ``Return``: keep the worktree and return ``outcome='fixes'``
        while ``attempt < passes``; otherwise remove it with ``outcome='not_done'``."""
        task: str = returned["in"]["taskId"]
        attempt: int = returned["in"]["attempt"]
        if attempt < self.effective_passes(task):
            return Engine.fill(returned, {"outcome": "fixes"})
        self.ended(self.kept(task))
        return Engine.fill(returned, {"outcome": "not_done"})

    def drop(self, dropped: Template) -> Any:
        """Remove the task worktree and return ``Dropped(outcome='not_done')``."""
        task: str = dropped["in"]["taskId"]
        self.ended(self.kept(task))
        return Engine.fill(dropped, {"outcome": "not_done"})

    # -- check execution --------------------------------------------------------------

    async def checked(self, workspace: Workspace, commit: str) -> str:
        """Return the cached or freshly computed check result (``passed``,
        ``failed``, or ``none``) for *commit*."""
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
        repo_cfg = self.repositories[workspace.project]
        rules: Rules | None = None
        if any(v is not None for v in (repo_cfg.memory, repo_cfg.processes, repo_cfg.processors)):
            base = self.containers.rules
            rules = Rules(
                memory=repo_cfg.memory or base.memory,
                processes=repo_cfg.processes or base.processes,
                processors=repo_cfg.processors or base.processors,
                scratch=base.scratch,
            ).checked()
        extra_env, setup_cmds = python_entry_points_setup(
            Path(workspace.repository), existing_env=repo_cfg.env, existing_setup=repo_cfg.setup
        )
        try:
            await self.containers.start(name, image, place, rules=rules, extra_env=extra_env, setup=setup_cmds)
            ran = await self.containers.run(name, check, place.workspace, self.limit)
        finally:
            await self.containers.remove(name)
            await asyncio.to_thread(self.cleared, workspace, place)
        done = Checked(task=workspace.task, commit=commit, check=check, result="passed" if ran.status == 0 else "failed", status=ran.status, output=ran.said())
        await asyncio.to_thread(self.keep_check, done)
        log.info("the check of %s at %s: %s", workspace.task, commit[:12], done.result)
        return done.result

    def image(self, project: str) -> str | None:
        """Return the Docker image configured for *project*, falling back to ``self.default``."""
        given = self.repositories.get(project)
        return (given.image if given is not None else None) or self.default

    def checkout(self, workspace: Workspace, commit: str) -> Place:
        """Create a clean detached worktree at *commit* for running the project check."""
        place = Place(workspace=self.directory.checks(workspace.task) / commit, repository=Path(workspace.repository))
        self.cleared(workspace, place)
        place.workspace.parent.mkdir(parents=True, exist_ok=True)
        Git(Path(workspace.repository)).run("worktree", "add", "-q", "--detach", str(place.workspace), commit)
        return place

    def checkout_review(self, workspace: Workspace, commit: str) -> Place:
        """Create a unique throwaway detached worktree at *commit* for executable adversarial review.

        Using a unique directory name per invocation avoids Docker Desktop VirtioFS
        stale negative-dentry collisions when Pass 2 re-mounts a review worktree after
        Pass 1's directory was unmounted and removed.
        """
        checks_dir = self.directory.checks(workspace.task)
        checks_dir.mkdir(parents=True, exist_ok=True)
        unique_name = f"review-{commit[:12]}-{uuid4().hex[:8]}"
        place = Place(workspace=checks_dir / unique_name, repository=Path(workspace.repository))
        Git(Path(workspace.repository)).run("worktree", "add", "-q", "--detach", str(place.workspace), commit)
        resolved = place.workspace.resolve()
        if not resolved.is_dir():
            raise WorkspaceError(f"throwaway review worktree was not created at {resolved}")
        (checks_dir / REVIEW_CWD_FILE).write_text(str(resolved), encoding="utf-8")
        return Place(workspace=resolved, repository=Path(workspace.repository))

    def cleared_review(self, workspace: Workspace, place: Place) -> None:
        """Remove a throwaway review worktree and its ``.review-cwd`` pointer."""
        pointer = self.directory.checks(workspace.task) / REVIEW_CWD_FILE
        pointer.unlink(missing_ok=True)
        self.cleared(workspace, place)

    def cleared(self, workspace: Workspace, place: Place) -> None:
        """Remove the temporary check worktree and prune stale git worktree entries."""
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

    # -- git operations ---------------------------------------------------------------

    def committed(self, workspace: Workspace, attempt: int, *, label: str = "Patch") -> str:
        """Commit any pending changes in *workspace* and return the branch ``HEAD`` SHA."""
        tree = Git(Path(workspace.tree))
        if tree.commit(f"{label} {attempt} of {workspace.task}"):
            log.info("committed %s %d of %s", label, attempt, workspace.task)
        return tree.head()

    def made(self, task: str, project: str) -> Workspace:
        """Return the open workspace for *task*, creating its worktree on
        ``kindling/<task>`` if it does not yet exist."""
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
            # Retry after branch creation: reattach the worktree to the existing branch.
            base = git.out("merge-base", given.branch, branch).strip()
            if not tree.exists():
                git.run("worktree", "add", "-q", str(tree), branch)
        else:
            child_spec = self.delegation_children.get(task)
            if child_spec is not None and child_spec.base_commit and COMMIT.fullmatch(child_spec.base_commit):
                base = git.head(child_spec.base_commit)
            else:
                base = git.head(given.branch)
            git.run("worktree", "add", "-q", "-b", branch, str(tree), base)
        workspace = Workspace(task=task, project=project, repository=str(repository), target=given.branch, branch=branch, base=base, tree=str(tree))
        self.directory.put(workspace)
        log.info("made the workspace of %s on %s, from %s of %s", task, branch, base[:12], project)
        return workspace

    def merged(self, workspace: Workspace, taken: str) -> str:
        """Merge *taken* into ``workspace.target`` and return the resulting commit
        SHA (idempotent if *taken* is already reachable from the target branch)."""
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
        """Return the merge commit on ``workspace.target`` that brought in *taken*,
        or the target branch ``HEAD`` if *taken* was fast-forwarded."""
        for line in repository.out("rev-list", "--merges", "--parents", workspace.target).splitlines():
            commit, *parents = line.split()
            if taken in parents[1:]:
                return commit
        return repository.head(workspace.target)

    def kept(self, task: str) -> Workspace:
        """Return persisted workspace metadata for *task* (whether open or ended)."""
        workspace = self.directory.get(task)
        if workspace is None:
            raise UnknownTurn(f"the task {task} has no workspace, and the workshop's record says that it sent Ready for it")
        return workspace

    def ended(self, workspace: Workspace) -> None:
        """Remove the worktree and mark *workspace* ended (keeping its git branch)."""
        if workspace.ended:
            return
        if Path(workspace.tree).exists():
            unlocked(Path(workspace.tree))
            Git(Path(workspace.repository)).run("worktree", "remove", "--force", workspace.tree)
        self.directory.put(Workspace(**{**workspace.__dict__, "ended": True}))

    def reset(self, task: str) -> None:
        """Reset *task*'s open worktree to ``HEAD``."""
        Git(Path(self.directory.open(task).tree)).reset()


class Patch(BaseModel):
    """Git diff of a task branch from its workspace base commit up to ``head``."""

    task: str
    project: str
    base: str
    """Base commit SHA from which the workspace branched."""
    head: str
    """Commit SHA at the end of the diff (requested commit or branch ``HEAD``)."""
    ended: bool
    files: list[str]
    diff: str


class NoWorkspaceYet(NotFoundError):
    """Raised when a task has no workspace or the requested commit is not on its branch (HTTP 404)."""


class NotOfTheTask(PermissionError):
    """Raised when the caller holds no ``Work`` role with *task* in its record (HTTP 403)."""  # friction 025


class Workshop(RoleActor[WorkshopConfig]):
    """Firebox plugin managing ``Work/workshop`` turns, container lifecycles,
    pass continuation, ``WorkshopInfo``, and ``/workspaces`` HTTP routes."""

    needs = (Runtime, RestApp, MemoryStore)
    provides = (WorkshopInfo,)
    slots: Slots
    """Concurrency semaphore capping active sandbox containers."""
    contained: bool
    """True when Docker is available for running sandboxed commands."""

    async def mount(self, ctx: Context) -> None:
        await asyncio.to_thread(self.checked, ctx.root)
        self._task_profiles: dict[str, Any] = {}
        self._merge_gates: dict[str, tuple[bool, str]] = {}
        self._delegation_children: dict[str, _ChildSpec] = {}
        self._pending_delegations: dict[str, _PendingDelegation] = {}
        self._memory_store: MemoryStore | None = ctx.get(MemoryStore)
        bench = self.bench(ctx)
        self.contained = await asyncio.to_thread(self.confined, bench.containers)
        self.slots = Slots(self.config.containers)
        bench.directory.root.mkdir(parents=True, exist_ok=True)
        image_tools: dict[str, list[str]] = {}
        if self.contained:
            left = await bench.containers.remove_left()
            if left:
                log.info("removed the containers that a deployment before left: %s", ", ".join(left))
            # A task that the kernel left behind may still have one.
            ctx.defer(bench.containers.remove_left)
            all_images = sorted(
                {img for img in (self.config.image, *(r.image for r in self.config.repositories.values())) if img}
            )
            for img in all_images:
                image_tools[img] = await asyncio.to_thread(bench.containers.image_tools, img)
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
                repositories=self.config.repositories,
                root=ctx.root,
                containers=bench.containers,
                slots=self.slots,
                default_image=self.config.image,
                limit=self.config.limit,
                contained=self.contained,
                passes=self.config.passes,
                image_tools=image_tools,
                task_profiles=self._task_profiles,
                merge_gates=self._merge_gates,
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
            task_profiles=getattr(self, "_task_profiles", None),
            merge_gates=getattr(self, "_merge_gates", None),
            delegation_children=getattr(self, "_delegation_children", None),
            max_delegation_rounds=self.config.max_delegation_rounds,
        )

    def containers(self, ctx: Context) -> Containers:
        """Build the deployment's ``Containers`` client with configured resource limits."""
        rules = Rules(memory=self.config.memory, processes=self.config.processes, processors=self.config.processors)
        return Containers(deployment_of(self.directory(ctx).root), self.config.docker, rules)

    def confined(self, containers: Containers) -> bool:
        """Verify Docker availability and local presence of every configured image.

        Returns ``False`` if Docker is unavailable and no project configures a
        ``check`` command; raises ``NoSandbox`` or ``NoImage`` otherwise.
        """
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
        """Validate that every configured project path is a git repo root with
        its target branch and is not the Kindling checkout itself."""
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
        """After ``Work/workshop`` completes a dispatch:
        - handle ``Delegated`` (spawn parallel child enactments or resume with limit note),
        - handle delegated child completion (``ChildDone`` / terminal failure) and resume parent when all children finish,
        - open the next pass for ``Returned(outcome="fixes")`` or ``Checkpointed(outcome="fixes")``.
        """
        result = finished.result
        if result["protocol"] != protocol.content_hash or result["role"] != role:
            return
        submitted = result["submitted"]
        if submitted is None or submitted["outcome"]["outcome"] != "accepted":
            return
        keys = result["keys"]
        if self._maybe_handle_delegation(runtime, protocol, keys):
            return
        if self._maybe_complete_child(runtime, protocol, keys):
            return
        self._maybe_clear_terminal_memory(runtime, protocol, keys)
        self.maybe_open_next(runtime, keys, protocol=protocol)

    def _maybe_clear_terminal_memory(self, runtime: Runtime, protocol: Protocol, keys: dict[str, Any]) -> None:
        mem_store = getattr(self, "_memory_store", None)
        if mem_store is None:
            return
        record = runtime.acting(self.config.role).record(keys)
        if record is None:
            return
        sent_messages = {message for cell in record["cells"] for message in cell["messages"]}
        if not (sent_messages & {"Merged", "MergeFailed", "Dropped", "Unavailable"}):
            return
        vals: dict[str, Any] = {name: value for cell in record["cells"] for name, value in cell["values"].items()}
        task = vals.get("taskId")
        if isinstance(task, str) and task:
            _, worker_short = runtime.role(self.config.worker)
            mem_store.clear(MemoryStore.session_key(protocol.content_hash, worker_short, task))

    def _submit_assign(
        self,
        runtime: Runtime,
        *,
        next_pass_id: str,
        task_id: str,
        project_id: str,
        title: str,
        brief: str,
        assigned_by: str,
        attempt: int,
        prior_commit: str,
        prior_fix: str,
    ) -> bool:
        lead = runtime.acting(self.config.lead)
        if lead.record({"passId": next_pass_id}) is not None:
            return False
        opening = lead.opening()
        if opening is None:
            return False
        [template] = [t for t in opening["templates"] if t["message"] == "Assign"]
        tx = Engine.fill(
            template,
            {
                "passId": next_pass_id,
                "taskId": task_id,
                "projectId": project_id,
                "title": title,
                "brief": brief,
                "assignedBy": assigned_by,
                "attempt": attempt,
                "priorCommit": prior_commit,
                "priorFix": prior_fix,
            },
        )
        submitted = lead.submit(tx, by="workshop")
        return submitted["outcome"]["outcome"] == "accepted"

    def _maybe_handle_delegation(self, runtime: Runtime, protocol: Protocol, keys: dict[str, Any]) -> bool:
        record = runtime.acting(self.config.role).record(keys)
        if record is None:
            return False
        sent_messages = {message for cell in record["cells"] for message in cell["messages"]}
        if "Delegated" not in sent_messages:
            return False
        vals: dict[str, Any] = {name: value for cell in record["cells"] for name, value in cell["values"].items()}
        if vals.get("outcome") != "fixes":
            return False
        parent_pass_id: str = str(keys["passId"])
        parent_task, attempt, round_num = parse_round_id(parent_pass_id)
        project: str = vals["projectId"]
        wip_commit: str = vals.get("commit") or vals.get("priorCommit") or ""
        parent_child = self._delegation_children.get(parent_task)
        parent_depth = parent_child.depth if parent_child is not None else 0

        def _resume_with_note(note: str) -> bool:
            next_id = round_pass_id(parent_task, attempt, round_num + 1)
            return self._submit_assign(
                runtime,
                next_pass_id=next_id,
                task_id=parent_task,
                project_id=project,
                title=vals["title"],
                brief=vals["brief"],
                assigned_by=vals["assignedBy"],
                attempt=attempt,
                prior_commit=wip_commit,
                prior_fix=note,
            )

        if parent_depth >= self.config.max_delegation_depth:
            _resume_with_note(
                f"Delegation refused: max_delegation_depth ({self.config.max_delegation_depth}) reached. Solve locally and submit `Patch`."
            )
            return True
        if round_num >= self.config.max_delegation_rounds:
            _resume_with_note(
                f"Delegation refused: max_delegation_rounds ({self.config.max_delegation_rounds}) reached for this pass. Finish locally and submit `Patch`."
            )
            return True
        try:
            items = _parse_delegations(str(vals.get("delegations") or ""))
        except Exception as err:
            _resume_with_note(f"Delegation refused (invalid JSON): {err}. Proceed locally and submit `Patch`.")
            return True

        items = items[: self.config.max_delegation_children]
        conflicts = check_disjoint_target_files(items)
        if conflicts:
            details = "; ".join(f"{c.child_a} ({c.path_a}) <-> {c.child_b} ({c.path_b})" for c in conflicts)
            _resume_with_note(
                f"Delegation refused (overlapping builder targetFiles): {details}. "
                "Assign disjoint `targetFiles` per sibling builder or solve locally and submit `Patch`."
            )
            return True
        child_tasks: list[str] = []
        pending = _PendingDelegation(
            parent_pass_id=parent_pass_id,
            parent_task=parent_task,
            project=project,
            title=vals["title"],
            brief=vals["brief"],
            assigned_by=vals["assignedBy"],
            attempt=attempt,
            round_num=round_num,
            wip_commit=wip_commit,
            child_tasks=child_tasks,
        )
        self._pending_delegations[parent_pass_id] = pending
        for idx, item in enumerate(items, start=1):
            child_task = f"{parent_task}.r{round_num}c{idx}"
            child_tasks.append(child_task)
            mode = item["mode"]
            self._delegation_children[child_task] = _ChildSpec(
                parent_pass_id=parent_pass_id,
                parent_task=parent_task,
                project=project,
                depth=parent_depth + 1,
                mode=mode,
                title=item["title"],
                base_commit=wip_commit,
            )
            child_brief = str(item["brief"])
            delta_section = str(item.get("delta_section") or "").strip()
            if delta_section:
                child_brief = f"{child_brief}\n\n{delta_section}"
            if mode == "scout":
                child_brief = (
                    "[READ-ONLY SCOUT: Gather strictly factual codebase evidence (file:line citations, symbol signatures, "
                    "callers, test module names). Do NOT edit files. Report concise findings in `Patch`.]\n\n"
                    + child_brief
                )
            ok = self._submit_assign(
                runtime,
                next_pass_id=pass_id(child_task, 1),
                task_id=child_task,
                project_id=project,
                title=item["title"],
                brief=child_brief,
                assigned_by=f"delegate:{parent_task}",
                attempt=1,
                prior_commit=wip_commit,
                prior_fix="",
            )
            if not ok:
                pending.results[child_task] = {
                    "task": child_task,
                    "mode": mode,
                    "title": item["title"],
                    "status": "refused",
                    "branch": "",
                    "commit": "",
                    "check": "none",
                    "summary": "Child Assign was refused by protocol.",
                }
        log.info("spawned %d delegated child(ren) for %s: %s", len(child_tasks), parent_pass_id, ", ".join(child_tasks))
        if len(pending.results) == len(pending.child_tasks):
            self._resume_parent_after_delegation(runtime, parent_pass_id)
        return True

    def _maybe_complete_child(self, runtime: Runtime, protocol: Protocol, keys: dict[str, Any]) -> bool:
        given = str(keys.get("passId") or "")
        try:
            task, _, _ = parse_round_id(given)
        except Exception:
            return False
        child_spec = self._delegation_children.get(task)
        if child_spec is None:
            return False
        record = runtime.acting(self.config.role).record(keys)
        if record is None:
            return False
        sent_messages = {message for cell in record["cells"] for message in cell["messages"]}
        terminal_msgs = {"ChildDone", "Unavailable", "Dropped", "MergeFailed"}
        vals: dict[str, Any] = {name: value for cell in record["cells"] for name, value in cell["values"].items()}
        is_terminal = bool(sent_messages & terminal_msgs) or (
            bool(sent_messages & {"Checkpointed", "Returned", "Delegated"}) and vals.get("outcome") == "not_done"
        )
        if not is_terminal:
            return False
        mem_store = getattr(self, "_memory_store", None)
        if mem_store is not None:
            _, worker_short = runtime.role(self.config.worker)
            mem_store.clear(MemoryStore.session_key(protocol.content_hash, worker_short, task))
        pending = self._pending_delegations.get(child_spec.parent_pass_id)
        if pending is None:
            return True
        status = "done" if "ChildDone" in sent_messages else "failed"
        summary = vals.get("childResult") or vals.get("patch") or vals.get("reason") or vals.get("dropReason") or vals.get("checkpoint") or ""
        pending.results[task] = {
            "task": task,
            "mode": child_spec.mode,
            "title": child_spec.title,
            "status": status,
            "branch": f"kindling/{task}",
            "commit": vals.get("commit", ""),
            "check": vals.get("check", "none"),
            "summary": summary,
        }
        if len(pending.results) >= len(pending.child_tasks):
            self._resume_parent_after_delegation(runtime, child_spec.parent_pass_id)
        return True

    def _resume_parent_after_delegation(self, runtime: Runtime, parent_pass_id: str) -> None:
        pending = self._pending_delegations.pop(parent_pass_id, None)
        if pending is None:
            return
        next_id = round_pass_id(pending.parent_task, pending.attempt, pending.round_num + 1)
        formatted = _format_delegation_results(pending)
        ok = self._submit_assign(
            runtime,
            next_pass_id=next_id,
            task_id=pending.parent_task,
            project_id=pending.project,
            title=pending.title,
            brief=pending.brief,
            assigned_by=pending.assigned_by,
            attempt=pending.attempt,
            prior_commit=pending.wip_commit,
            prior_fix=formatted,
        )
        log.info("resumed %s -> %s after %d child(ren): accepted=%s", parent_pass_id, next_id, len(pending.child_tasks), ok)

    def resume_passes(self, runtime: Runtime, directory: Directory) -> None:
        """On startup (``ctx.ready``), scan open workspaces and open the
        successor pass for any returned or checkpointed pass whose next pass
        was not yet submitted before a crash."""
        workshop = runtime.acting(self.config.role)
        for workspace in directory.open_workspaces():
            attempt = 1
            while attempt < self.config.passes:
                keys = {"passId": pass_id(workspace.task, attempt)}
                if workshop.record(keys) is None:
                    break
                self.maybe_open_next(runtime, keys)
                attempt += 1

    def maybe_open_next(self, runtime: Runtime, keys: dict[str, Any], *, protocol: Protocol | None = None) -> bool:
        """Open pass ``attempt + 1`` when *keys* holds ``Returned(outcome="fixes")``
        or ``Checkpointed(outcome="fixes")`` with ``attempt < passes`` and the
        successor pass does not exist yet."""
        record = runtime.acting(self.config.role).record(keys)
        if record is None:
            return False
        sent_messages = {message for cell in record["cells"] for message in cell["messages"]}
        if "Returned" not in sent_messages and "Checkpointed" not in sent_messages:
            return False
        vals: dict[str, Any] = {name: value for cell in record["cells"] for name, value in cell["values"].items()}
        if vals.get("outcome") != "fixes":
            return False
        attempt: int = vals["attempt"]
        task: str = vals["taskId"]
        profile = getattr(self, "_task_profiles", {}).get(task)
        max_passes = getattr(profile, "passes", None) if profile is not None else None
        effective_passes = max_passes if isinstance(max_passes, int) and max_passes >= 1 else self.config.passes
        if attempt >= effective_passes:
            return False
        # Flush enactment memory across pass boundaries so Pass attempt+1 starts as a fresh Goldfish
        # while intra-pass Delegate rounds preserve conversation history via session_field="taskId".
        mem_store = getattr(self, "_memory_store", None)
        if mem_store is not None and protocol is not None:
            _, worker_short = runtime.role(self.config.worker)
            mem_store.clear(MemoryStore.session_key(protocol.content_hash, worker_short, task))
        next_id = pass_id(task, attempt + 1)
        prior_fix = vals["fix"] if "Returned" in sent_messages else vals["checkpoint"]
        accepted = self._submit_assign(
            runtime,
            next_pass_id=next_id,
            task_id=task,
            project_id=vals["projectId"],
            title=vals["title"],
            brief=vals["brief"],
            assigned_by=vals["assignedBy"],
            attempt=attempt + 1,
            prior_commit=vals["commit"],
            prior_fix=prior_fix,
        )
        log.info("opened pass %s for %s (attempt %d): accepted=%s", next_id, task, attempt + 1, accepted)
        return accepted

    # -- containers and reset around dispatches ---------------------------------------

    async def held(self, bench: Bench, dispatching: Dispatching, next: Next[Dispatching]) -> Any:
        """Reset the worktree before every ``Work/worker`` dispatch and wrap
        command-running dispatches in a slot-gated sandbox container."""
        if dispatching.role == self.config.worker:
            [given] = {template["keys"]["passId"] for template in dispatching.turn["templates"]}
            task, attempt = parse_pass_id(given)
            await asyncio.to_thread(bench.reset, task)
            workspace = bench.directory.open(task)
            image = bench.image(workspace.project)
            if self.contained and image is not None:
                return await self.held_in(bench, "work", workspace, image, next)
            return await next()
        if dispatching.role == self.config.reviewer and self.contained:
            [given] = {template["keys"]["passId"] for template in dispatching.turn["templates"]}
            task, _ = parse_pass_id(given)
            workspace = bench.directory.get(task)
            image = bench.image(workspace.project) if workspace is not None else None
            commit: str | None = None
            for t in dispatching.turn["templates"]:
                in_vals = t.get("in")
                if isinstance(in_vals, dict) and isinstance(in_vals.get("commit"), str) and in_vals["commit"]:
                    commit = in_vals["commit"]
                    break
            if workspace is not None and image is not None and isinstance(commit, str) and COMMIT.fullmatch(commit):
                place = await asyncio.to_thread(bench.checkout_review, workspace, commit)
                try:
                    return await self.held_in(bench, "review", workspace, image, next, place=place)
                finally:
                    await asyncio.to_thread(bench.cleared_review, workspace, place)
            return await next()
        if dispatching.role == self.config.role and self.contained:
            workspace = self.sealing_a_check(bench, dispatching)
            if workspace is not None:
                # Bench starts the check container itself after creating the detached check worktree.
                return await self.held_in(bench, "check", workspace, None, next)
        return await next()

    def sealing_a_check(self, bench: Bench, dispatching: Dispatching) -> Workspace | None:
        """Return the ``Workspace`` if *dispatching* is sealing a patch for a
        project with a configured ``check`` command, otherwise ``None``."""
        if not any(template["message"] == "Sealed" for template in dispatching.turn["templates"]):
            return None
        [given] = {template["keys"]["passId"] for template in dispatching.turn["templates"]}
        task, _ = parse_pass_id(given)
        workspace = bench.directory.get(task)
        given_repo = self.config.repositories.get(workspace.project) if workspace is not None else None
        return workspace if given_repo is not None and given_repo.check is not None else None

    async def held_in(
        self,
        bench: Bench,
        kind: str,
        workspace: Workspace,
        image: str | None,
        next: Next[Dispatching],
        *,
        place: Place | None = None,
    ) -> Any:
        """Acquire a container slot, optionally start container *kind* for
        *workspace* (mounted at *place* or ``workspace.tree``), run *next*, and
        always remove the container and release the slot."""
        name = bench.containers.name(kind, workspace.task)
        await self.slots.acquire()
        try:
            if image is not None:
                repo_cfg = self.config.repositories.get(workspace.project)
                rules: Rules | None = None
                extra_env: dict[str, str] = {}
                setup_cmds: tuple[str, ...] = ()
                if repo_cfg is not None:
                    extra_env, setup_cmds = python_entry_points_setup(
                        Path(workspace.repository), existing_env=repo_cfg.env, existing_setup=repo_cfg.setup
                    )
                    if any(v is not None for v in (repo_cfg.memory, repo_cfg.processes, repo_cfg.processors)):
                        base = bench.containers.rules
                        rules = Rules(
                            memory=repo_cfg.memory or base.memory,
                            processes=repo_cfg.processes or base.processes,
                            processors=repo_cfg.processors or base.processors,
                            scratch=base.scratch,
                        ).checked()
                mount_place = place if place is not None else Place(Path(workspace.tree), Path(workspace.repository))
                starting = asyncio.ensure_future(
                    bench.containers.start(
                        name,
                        image,
                        mount_place,
                        rules=rules,
                        extra_env=extra_env,
                        setup=setup_cmds,
                    )
                )
                try:
                    await asyncio.shield(starting)
                except asyncio.CancelledError:
                    # Wait for docker run to finish so the finally block removes any started container.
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
        """Return whether *role* belongs to *work* and has a record for any pass of *task*."""
        if not role.startswith(f"{work}/"):
            return False
        client = runtime.acting(role)
        return any(client.record({"passId": pass_id(task, attempt)}) is not None for attempt in range(1, self.config.passes + 1))

    def router(self, runtime: Runtime, directory: Directory) -> APIRouter:
        router = APIRouter(tags=["workspaces"])
        work = runtime.role(self.config.role)[0].name

        @router.get("/workspaces/{task}/patch", responses={403: {"description": "Caller holds no Work role with this task in its record"}, 404: {"description": "Task has no workspace, or commit is not on its branch"}})
        async def patch(
            task: Annotated[str, InPath(description="Task ID")],
            caller: Caller,
            commit: Annotated[str | None, Query(description="Commit SHA on the task branch (defaults to branch HEAD)")] = None,
        ) -> Patch:
            """Return the unified git diff from the workspace base commit up to
            *commit* (or branch ``HEAD``) for ``Work`` roles participating in *task*."""
            if not any(self.has_task(runtime, work, role_name, task) for role_name in caller.roles):
                raise NotOfTheTask(f"{caller.role} has no record of the task {task} of {work}")
            return await asyncio.to_thread(self.patch, directory, task, commit)

        @router.get("/workspaces/{task}/check", responses={403: {"description": "Caller holds no Work role with this task in its record"}, 404: {"description": "No check result exists for this commit"}})
        async def check(
            task: Annotated[str, InPath(description="Task ID")],
            caller: Caller,
            commit: Annotated[str, Query(description="Sealed commit SHA on the task branch")],
        ) -> Checked:
            """Return the saved check command, result, exit status, and output
            for a sealed commit of *task*."""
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
