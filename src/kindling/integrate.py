"""Batched merge train and agent conflict resolution (``Integrate`` protocol).

``Integrator`` is Kindling's ``RoleActor`` plugin at ``Integrate/coordinator``.
It owns a persistent per-project merge queue, packs queued task commits into
disjoint-file batches (up to ``batch_size``), merges each batch in an isolated
integration worktree, runs the project's containerized ``check`` once, and
handles failures through two deterministic + agent layers:

1. **Deterministic fast path (0 LLM tokens):** clean merge + passing check
   fast-forwards the project's target branch and emits ``Landed``.
2. **Smart split & bisection (0 LLM tokens):** multi-task batches that hit a
   textual conflict split into clean subset vs. conflicting task; multi-task
   batches that merge cleanly yet fail ``check`` (semantic conflict) binary
   split into ``.L`` and ``.R`` child batches, run sequentially so ``.R``
   rebases against the updated target branch after ``.L`` lands.
3. **Agent conflict resolver + mandatory Reviewer gate:** single-task textual
   conflicts or isolated semantic failures leave the integration worktree
   prepared for ``Integrate/resolver`` (confined to ``ShellMcp`` + a
   ``--network none`` Docker container sharing ``Workshop``'s concurrency
   slots). After ``Resolved``, ``coordinator`` scans for leftover git conflict
   markers, seals a real merge commit, runs the containerized check, and sends
   ``SealedResolution`` to ``Integrate/reviewer``. No agent-edited resolution
   can reach ``LandedResolved`` without reviewer ``ApproveResolution``.

HTTP routes (noun ``integrate.queue``):

    GET  /integrate/queue     Current queue items, active batches, and batch history
    POST /integrate/enqueue   Add a task commit to a project's merge train
    POST /integrate/flush     Start the next batch for one or all projects
"""

# No ``from __future__ import annotations``: FastAPI reads route annotations at runtime.

import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from firebox import Context, Next
from charter.engine import Engine
from charter.engine.types import Template
from charter.model.protocol import Protocol
from pydantic import BaseModel, Field

from tinderbox.gate import Gate
from tinderbox.host import Actor, Turn
from tinderbox.knowledge import NotFoundError
from tinderbox.rest import RestApp
from tinderbox.rest.deps import Caller
from tinderbox.runtime import DispatchFinished, Dispatching, RoleActor, RoleConfig, Runtime
from tinderbox.service import KnowledgeService

from kindling.sandbox import Containers, NoImage, Place
from kindling.workshop import COMMIT, Checked, Repository, WorkshopInfo
from kindling.workspace import (
    AUTHOR,
    Directory,
    Git,
    GitFailed,
    MergeRefused,
    NoRepository,
    NotOnBranch,
    Workspace,
    WorkspaceError,
    batch_workspace_id,
    unlocked,
)

log = logging.getLogger(__name__)

OWNER = "integrate"
NOUN = "integrate.queue"

_CONFLICT_MARKER_RE = re.compile(rb"^(?:<{7}(?: |$)|={7}$|>{7}(?: |$))", re.MULTILINE)


# -- Models ---------------------------------------------------------------------------


class IntegratorConfig(RoleConfig):
    """Configuration for ``Integrator`` (``Integrate/coordinator``)."""

    role: str = "Integrate/coordinator"
    lead: str = "Integrate/lead"
    """Role under which the merge train opens batches."""
    resolver: str = "Integrate/resolver"
    """Role whose turns run inside a conflict worktree and container."""
    work_role: str = "Work/workshop"
    """``Work`` service role watched for ``MergeFailed`` when ``auto_resolve_conflicts`` is true."""
    batch_size: int = Field(default=4, ge=1, le=32)
    """Maximum tasks combined into one deterministic merge batch."""
    auto_resolve_conflicts: bool = False
    """When true, a ``Work/MergeFailed`` automatically enqueues the task into the merge train."""
    max_requeue_on_branch_move: int = Field(default=3, ge=0, le=10)
    """Maximum automatic re-queues if the project's target branch moved while a batch ran."""
    kb_role: str = "bridge"
    """Knowledge-base role used to mark landed tasks ``outcome="done"`` with their merge SHA."""


class QueueItem(BaseModel):
    """One task commit tracked by a project's merge queue."""

    task_id: str
    project: str
    commit: str
    branch: str
    touched_files: list[str] = []
    status: Literal["queued", "in_batch", "landed", "failed"] = "queued"
    batch_id: str | None = None
    merge_sha: str | None = None
    reason: str | None = None
    requeues: int = 0
    enqueued_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class PendingSplit(BaseModel):
    """A child batch queued behind its sibling so it rebases on fresh target HEAD."""

    batch_id: str
    task_ids: list[str]
    commits: dict[str, str]


class QueueState(BaseModel):
    """Persistent per-project queue state saved under ``<directory>/queue/<project>.json``."""

    project: str
    next_seq: int = 1
    active_batch: str | None = None
    pending_splits: list[PendingSplit] = []
    items: list[QueueItem] = []


class BatchSummary(BaseModel):
    """Live view of one ``Integrate`` enactment."""

    batch_id: str
    project: str
    target_branch: str
    base_sha: str
    task_ids: list[str]
    status: Literal["open", "resolving", "in_review", "landed", "split", "failed"]
    outcome: str | None = None
    merge_sha: str | None = None
    check: str | None = None
    conflict_task: str | None = None
    conflict_files: list[str] = []
    conflict_reason: str | None = None
    resolution_summary: str | None = None
    resolved_commit: str | None = None
    resolved_check: str | None = None
    split_left: list[str] = []
    split_right: list[str] = []
    reason: str | None = None


class EnqueueRequest(BaseModel):
    project: str
    task_id: str
    commit: str | None = None
    flush: bool = True


class EnqueueResponse(BaseModel):
    item: QueueItem
    batch_id: str | None = None


class FlushRequest(BaseModel):
    project: str | None = None


class FlushResponse(BaseModel):
    started: list[str]


class QueueSnapshot(BaseModel):
    projects: dict[str, list[QueueItem]]
    active_batches: dict[str, str | None]
    batches: list[BatchSummary]


# -- Pure helpers ---------------------------------------------------------------------


def parse_csv(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def select_batch(items: list[QueueItem], batch_size: int) -> list[QueueItem]:
    """Pack up to *batch_size* queued items whose ``touched_files`` are mutually
    disjoint, starting from the oldest queued item.

    Items with empty ``touched_files`` are treated as non-conflicting with
    known file sets, while two items sharing any path are kept in separate
    batches so clean disjoint work lands immediately in one check cycle.
    """
    queued = [item for item in items if item.status == "queued"]
    if not queued:
        return []
    picked: list[QueueItem] = [queued[0]]
    claimed: set[str] = set(queued[0].touched_files)
    for item in queued[1:]:
        if len(picked) >= batch_size:
            break
        files = set(item.touched_files)
        if claimed and files and (claimed & files):
            continue
        picked.append(item)
        claimed.update(files)
    return picked


def find_conflict_markers(tree: Path, paths: list[str] | None = None) -> list[str]:
    """Return relative paths of files in *tree* that still contain unresolved
    git conflict markers (``<<<<<<<``, ``=======``, ``>>>>>>>``)."""
    candidates: list[Path]
    if paths is not None:
        candidates = [tree / rel for rel in paths]
    else:
        git = Git(tree)
        tracked = git.out("ls-files").splitlines()
        untracked = git.out("ls-files", "--others", "--exclude-standard").splitlines()
        candidates = [tree / rel for rel in sorted(set(tracked) | set(untracked))]

    dirty: list[str] = []
    for path in candidates:
        if not path.is_file() or path.is_symlink():
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:8192]:
            continue
        if _CONFLICT_MARKER_RE.search(raw):
            dirty.append(str(path.relative_to(tree).as_posix()))
    return dirty


def resolver(turn: Turn) -> Any:
    """Deterministic fallback actor for ``Integrate/resolver``.

    Used in offline deployments without ``integrate-agent.yml``. Reports the
    conflict context without modifying files so the coordinator's conflict-marker
    guard and check gate safely fail unresolved conflicts rather than landing
    broken code.
    """
    [template] = [one for one in turn["templates"] if one["message"] == "Resolved"]
    task = template["in"].get("conflictTask", "")
    files = template["in"].get("conflictFiles", "")
    return Engine.fill(
        template,
        {
            "resolutionSummary": f"Offline fallback resolver inspected conflict for {task} ({files or 'semantic check failure'}); no automated edits applied.",
        },
    )


# -- Queue Store ----------------------------------------------------------------------


class QueueStore:
    """Crash-safe JSON store for per-project merge queues under ``<directory>/queue/``."""

    def __init__(self, root: Path) -> None:
        self.dir = root / "queue"

    def path(self, project: str) -> Path:
        return self.dir / f"{project}.json"

    def load(self, project: str) -> QueueState:
        file = self.path(project)
        if not file.exists():
            return QueueState(project=project)
        return QueueState.model_validate_json(file.read_text(encoding="utf-8"))

    def save(self, state: QueueState) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        file = self.path(state.project)
        tmp = file.with_suffix(".json.new")
        tmp.write_text(json.dumps(state.model_dump(), indent=2), encoding="utf-8")
        tmp.replace(file)

    def projects(self) -> list[str]:
        if not self.dir.exists():
            return []
        return sorted(p.stem for p in self.dir.glob("*.json"))


# -- Coordinator Actor (Train) --------------------------------------------------------


class BranchMoved(WorkspaceError):
    """The project's target branch advanced while this integration batch ran."""


class Train:
    """Service actor for ``Integrate/coordinator``: executes deterministic
    multi-task merges, containerized checks, smart splits, conflict worktree
    setup, resolution sealing, and fast-forward landing."""

    def __init__(
        self,
        directory: Directory,
        repositories: dict[str, Repository],
        root: Path,
        containers: Containers | None,
        slots: Any,
        limit: float,
        default_image: str | None,
        contained: bool,
    ) -> None:
        self.directory = directory
        self.repositories = repositories
        self.root = root
        self.containers = containers
        self.slots = slots
        self.limit = limit
        self.default_image = default_image
        self.contained = contained

    async def __call__(self, turn: Turn) -> Any:
        by: dict[str, Template] = {t["message"]: t for t in turn["templates"]}
        if "Landed" in by and "Split" in by and "NeedsResolve" in by:
            return await self.evaluate_batch(by["Landed"], by["Split"], by["NeedsResolve"], by["Aborted"])
        if "SealedResolution" in by:
            return await self.seal_resolution(by["SealedResolution"])
        if "LandedResolved" in by and "LandFailed" in by:
            return await asyncio.to_thread(self.land_resolved, by["LandedResolved"], by["LandFailed"])
        if "Rejected" in by:
            return await asyncio.to_thread(self.reject_resolution, by["Rejected"])
        raise RuntimeError(f"Integrate/coordinator has no handler for turn templates {sorted(by)}")

    # -- helpers ----------------------------------------------------------------------

    def repo_path(self, project: str) -> tuple[Path, Repository]:
        if project not in self.repositories:
            raise NoRepository(f"project {project!r} has no configured repository")
        given = self.repositories[project]
        return (self.root / given.path).resolve(), given

    def image_for(self, project: str) -> str | None:
        given = self.repositories.get(project)
        return (given.image if given is not None else None) or self.default_image

    def batch_branch(self, batch_id: str) -> str:
        return f"kindling/integrate/{batch_id}"

    def make_workspace(self, batch_id: str, project: str, target_branch: str, base_sha: str) -> Workspace:
        ws_id = batch_workspace_id(batch_id)
        existing = self.directory.get(ws_id)
        repo, _ = self.repo_path(project)
        git = Git(repo)
        branch = self.batch_branch(batch_id)
        tree = self.directory.tree(ws_id)
        if existing is not None and not existing.ended and tree.exists():
            return existing
        tree.parent.mkdir(parents=True, exist_ok=True)
        if tree.exists():
            unlocked(tree)
            git.run("worktree", "remove", "--force", str(tree), check=False)
        git.run("worktree", "prune", check=False)
        if git.run("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
            git.run("branch", "-D", branch, check=False)
        git.run("worktree", "add", "-q", "-b", branch, str(tree), base_sha)
        workspace = Workspace(
            task=ws_id,
            project=project,
            repository=str(repo),
            target=target_branch,
            branch=branch,
            base=base_sha,
            tree=str(tree),
            ended=False,
            kind="integrate",
        )
        self.directory.put(workspace)
        return workspace

    def end_workspace(self, batch_id: str, *, delete_branch: bool = False) -> None:
        ws_id = batch_workspace_id(batch_id)
        workspace = self.directory.get(ws_id)
        if workspace is None:
            return
        repo = Git(Path(workspace.repository))
        tree = Path(workspace.tree)
        if tree.exists():
            unlocked(tree)
            repo.run("worktree", "remove", "--force", str(tree), check=False)
        repo.run("worktree", "prune", check=False)
        if delete_branch:
            repo.run("branch", "-D", workspace.branch, check=False)
        if not workspace.ended:
            self.directory.put(Workspace(**{**workspace.__dict__, "ended": True}))

    def land_fast_forward(self, workspace: Workspace, target_commit: str) -> str:
        repo = Git(Path(workspace.repository))
        current_branch = repo.out("symbolic-ref", "--short", "HEAD").strip()
        if current_branch != workspace.target:
            raise NotOnBranch(f"repository of {workspace.project} has {current_branch} checked out, expected {workspace.target}")
        current_head = repo.head(workspace.target)
        if repo.holds(target_commit, workspace.target):
            return current_head
        if current_head != workspace.base:
            raise BranchMoved(f"{workspace.target} moved from {workspace.base[:12]} to {current_head[:12]}")
        try:
            repo.run("merge", "--ff-only", "-q", target_commit)
        except GitFailed as err:
            raise MergeRefused(f"fast-forward of {workspace.target} to {target_commit[:12]} refused: {err}") from None
        return repo.head(workspace.target)

    async def run_check(self, workspace: Workspace, commit: str, *, forced_failure: str | None = None) -> Checked | None:
        given = self.repositories[workspace.project]
        check_cmd = given.check
        if forced_failure is not None:
            done = Checked(
                task=workspace.task,
                commit=commit,
                check=check_cmd or "conflict-marker-guard",
                result="failed",
                status=1,
                output=forced_failure,
            )
            await asyncio.to_thread(self._save_check, done)
            return done
        if check_cmd is None:
            return None
        kept = await asyncio.to_thread(self._load_check, workspace.task, commit)
        if kept is not None:
            return kept
        if not self.contained or self.containers is None:
            raise NoImage(f"project {workspace.project} requires Docker check execution, but containers are unavailable")
        image = self.image_for(workspace.project)
        if image is None:
            raise NoImage(f"project {workspace.project} names a check and no container image")
        place = await asyncio.to_thread(self._checkout_check, workspace, commit)
        name = self.containers.name("icheck", workspace.task)
        if self.slots is not None:
            await self.slots.acquire()
        try:
            await self.containers.start(name, image, place)
            ran = await self.containers.run(name, check_cmd, place.workspace, self.limit)
        finally:
            await self.containers.remove(name)
            if self.slots is not None:
                self.slots.release()
            await asyncio.to_thread(self._clear_check, workspace, place)
        done = Checked(
            task=workspace.task,
            commit=commit,
            check=check_cmd,
            result="passed" if ran.status == 0 else "failed",
            status=ran.status,
            output=ran.said(),
        )
        await asyncio.to_thread(self._save_check, done)
        return done

    def _checkout_check(self, workspace: Workspace, commit: str) -> Place:
        place = Place(workspace=self.directory.checks(workspace.task) / commit, repository=Path(workspace.repository))
        self._clear_check(workspace, place)
        place.workspace.parent.mkdir(parents=True, exist_ok=True)
        Git(Path(workspace.repository)).run("worktree", "add", "-q", "--detach", str(place.workspace), commit)
        return place

    def _clear_check(self, workspace: Workspace, place: Place) -> None:
        repo = Git(Path(workspace.repository))
        if place.workspace.exists():
            unlocked(place.workspace)
            repo.run("worktree", "remove", "--force", str(place.workspace), check=False)
        repo.run("worktree", "prune", check=False)

    def _check_file(self, ws_id: str, commit: str) -> Path:
        return self.directory.checks(ws_id) / f"{commit}.json"

    def _load_check(self, ws_id: str, commit: str) -> Checked | None:
        file = self._check_file(ws_id, commit)
        return Checked.model_validate_json(file.read_text(encoding="utf-8")) if file.exists() else None

    def _save_check(self, done: Checked) -> None:
        file = self._check_file(done.task, done.commit)
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(".json.new")
        tmp.write_text(json.dumps(done.model_dump(), indent=2), encoding="utf-8")
        tmp.replace(file)

    def prepare_conflict_tree(self, workspace: Workspace, task_id: str, commit: str) -> tuple[bool, list[str], str]:
        """Reset *workspace* to ``workspace.base`` and attempt ``git merge --no-commit --no-ff <commit>``.

        Returns ``(had_conflict, conflict_files, detail)``:
        - When ``had_conflict`` is True, real git conflict markers remain in the
          worktree and ``MERGE_HEAD`` is present so ``Resolved`` commits a true
          2-parent merge commit.
        - When ``had_conflict`` is False, the merge succeeded cleanly (used for
          semantic check failures where the merged tree is committed and left
          ready for the resolver to fix).
        """
        tree = Git(Path(workspace.tree))
        if tree.run("rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).returncode == 0:
            tree.run("merge", "--abort", check=False)
        tree.reset()
        tree.run("reset", "-q", "--hard", workspace.base)
        tree.run("clean", "-q", "-f", "-d", "-x")
        name, mail = AUTHOR
        done = tree.run(
            "-c", f"user.name={name}",
            "-c", f"user.email={mail}",
            "merge", "--no-commit", "--no-ff", "--no-verify", commit,
            check=False,
        )
        if done.returncode != 0:
            files = [f for f in tree.out("diff", "--name-only", "--diff-filter=U").splitlines() if f.strip()]
            detail = (done.stdout + "\n" + done.stderr).strip() or f"merge conflict merging {task_id} ({commit[:12]})"
            return True, files, detail
        # Clean textual merge (semantic conflict path): commit merge so resolver edits on top.
        tree.run(
            "-c", f"user.name={name}",
            "-c", f"user.email={mail}",
            "commit", "--no-verify", "-q", "-m", f"Merge {task_id} for semantic resolution",
            check=False,
        )
        return False, [], ""

    # -- turns ------------------------------------------------------------------------

    async def evaluate_batch(
        self,
        landed: Template,
        split: Template,
        needs_resolve: Template,
        aborted: Template,
    ) -> Any:
        batch_id: str = landed["keys"]["batchId"]
        project: str = landed["in"]["projectId"]
        target_branch: str = landed["in"]["targetBranch"]
        base_sha: str = landed["in"]["baseSha"]
        task_ids = parse_csv(landed["in"]["taskIds"])
        commits: dict[str, str] = json.loads(landed["in"]["commitsJson"])

        if not task_ids:
            return Engine.fill(aborted, {"abortReason": "empty batch", "outcome": "failed"})

        try:
            workspace = await asyncio.to_thread(self.make_workspace, batch_id, project, target_branch, base_sha)
        except WorkspaceError as err:
            return Engine.fill(aborted, {"abortReason": str(err), "outcome": "failed"})

        # Validate commits exist in repository
        repo = Git(Path(workspace.repository))
        for tid in task_ids:
            sha = commits.get(tid, "")
            if not sha or COMMIT.fullmatch(sha) is None or repo.run("rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}", check=False).returncode != 0:
                await asyncio.to_thread(self.end_workspace, batch_id, delete_branch=True)
                return Engine.fill(aborted, {"abortReason": f"commit {sha!r} for task {tid} not found in repository", "outcome": "failed"})

        # Single-task vs multi-task deterministic merge
        if len(task_ids) == 1:
            tid = task_ids[0]
            sha = commits[tid]
            had_conflict, conflict_files, conflict_detail = await asyncio.to_thread(self.prepare_conflict_tree, workspace, tid, sha)
            if had_conflict:
                log.info("batch %s (%s): textual conflict in %s", batch_id, tid, ", ".join(conflict_files))
                return Engine.fill(
                    needs_resolve,
                    {
                        "conflictTask": tid,
                        "conflictFiles": ",".join(conflict_files),
                        "conflictWorkspace": workspace.branch,
                        "conflictReason": conflict_detail[:4000],
                    },
                )
            head_sha = await asyncio.to_thread(Git(Path(workspace.tree)).head)
            checked = await self.run_check(workspace, head_sha)
            check_result = checked.result if checked is not None else "none"
            if check_result == "failed":
                changed_files = await asyncio.to_thread(lambda: Git(Path(workspace.tree)).out("diff", "--name-only", workspace.base, head_sha).splitlines())
                reason = f"Merged cleanly against {target_branch}@{base_sha[:12]}, but project check failed:\n{checked.output if checked else 'check failed'}"
                log.info("batch %s (%s): semantic check failure after clean merge", batch_id, tid)
                return Engine.fill(
                    needs_resolve,
                    {
                        "conflictTask": tid,
                        "conflictFiles": ",".join(f for f in changed_files if f.strip()),
                        "conflictWorkspace": workspace.branch,
                        "conflictReason": reason[:4000],
                    },
                )
            try:
                merge_sha = await asyncio.to_thread(self.land_fast_forward, workspace, head_sha)
            except WorkspaceError as err:
                await asyncio.to_thread(self.end_workspace, batch_id, delete_branch=True)
                return Engine.fill(aborted, {"abortReason": str(err), "outcome": "failed"})
            await asyncio.to_thread(self.end_workspace, batch_id, delete_branch=True)
            log.info("batch %s (%s): landed cleanly at %s (check=%s)", batch_id, tid, merge_sha[:12], check_result)
            return Engine.fill(landed, {"mergeSha": merge_sha, "check": check_result, "outcome": "landed"})

        # Multi-task batch: try merging all N commits in sequence.
        def merge_all() -> tuple[str | None, str | None]:
            tree = Git(Path(workspace.tree))
            tree.run("reset", "-q", "--hard", workspace.base)
            tree.run("clean", "-q", "-f", "-d", "-x")
            name, mail = AUTHOR
            for tid in task_ids:
                sha = commits[tid]
                res = tree.run(
                    "-c", f"user.name={name}",
                    "-c", f"user.email={mail}",
                    "merge", "--no-ff", "--no-verify", "-q", "-m", f"Integrate {tid} ({batch_id})", sha,
                    check=False,
                )
                if res.returncode != 0:
                    if tree.run("rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).returncode == 0:
                        tree.run("merge", "--abort", check=False)
                    return None, tid
            return tree.head(), None

        merged_head, conflicted_tid = await asyncio.to_thread(merge_all)
        if conflicted_tid is not None:
            # Smart split: keep all non-conflicting tasks on the left so they land immediately,
            # isolate the conflicting task on the right so it goes straight to NeedsResolve.
            left = [t for t in task_ids if t != conflicted_tid]
            right = [conflicted_tid]
            await asyncio.to_thread(self.end_workspace, batch_id, delete_branch=True)
            log.info("batch %s: textual conflict on %s -> smart split left=%s right=%s", batch_id, conflicted_tid, left, right)
            return Engine.fill(
                split,
                {
                    "splitLeft": ",".join(left),
                    "splitRight": ",".join(right),
                    "check": "none",
                    "outcome": "split",
                },
            )

        assert merged_head is not None
        checked = await self.run_check(workspace, merged_head)
        check_result = checked.result if checked is not None else "none"
        if check_result == "failed":
            mid = len(task_ids) // 2
            left = task_ids[:mid]
            right = task_ids[mid:]
            await asyncio.to_thread(self.end_workspace, batch_id, delete_branch=True)
            log.info("batch %s: semantic check failure -> binary split left=%s right=%s", batch_id, left, right)
            return Engine.fill(
                split,
                {
                    "splitLeft": ",".join(left),
                    "splitRight": ",".join(right),
                    "check": "failed",
                    "outcome": "split",
                },
            )

        try:
            merge_sha = await asyncio.to_thread(self.land_fast_forward, workspace, merged_head)
        except WorkspaceError as err:
            await asyncio.to_thread(self.end_workspace, batch_id, delete_branch=True)
            return Engine.fill(aborted, {"abortReason": str(err), "outcome": "failed"})
        await asyncio.to_thread(self.end_workspace, batch_id, delete_branch=True)
        log.info("batch %s (%s): landed %d tasks cleanly at %s (check=%s)", batch_id, ",".join(task_ids), len(task_ids), merge_sha[:12], check_result)
        return Engine.fill(landed, {"mergeSha": merge_sha, "check": check_result, "outcome": "landed"})

    async def seal_resolution(self, sealed: Template) -> Any:
        batch_id: str = sealed["keys"]["batchId"]
        task_id: str = sealed["in"]["conflictTask"]
        ws_id = batch_workspace_id(batch_id)
        workspace = self.directory.open(ws_id)

        def commit_resolution() -> tuple[str, list[str]]:
            tree_path = Path(workspace.tree)
            markers = find_conflict_markers(tree_path)
            tree = Git(tree_path)
            name, mail = AUTHOR
            has_merge_head = tree.run("rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).returncode == 0
            tree.run("add", "-A")
            if has_merge_head:
                tree.run(
                    "-c", f"user.name={name}",
                    "-c", f"user.email={mail}",
                    "commit", "--no-verify", "-q", "-m", f"Resolve conflict for {task_id} ({batch_id})",
                )
            elif tree.run("diff", "--cached", "--quiet", check=False).returncode != 0:
                tree.run(
                    "-c", f"user.name={name}",
                    "-c", f"user.email={mail}",
                    "commit", "--no-verify", "-q", "-m", f"Resolve integration check failure for {task_id} ({batch_id})",
                )
            return tree.head(), markers

        commit_sha, leftover_markers = await asyncio.to_thread(commit_resolution)
        if leftover_markers:
            msg = f"Unresolved git conflict markers remain in: {', '.join(leftover_markers)}"
            checked = await self.run_check(workspace, commit_sha, forced_failure=msg)
            result = checked.result if checked is not None else "failed"
        else:
            checked = await self.run_check(workspace, commit_sha)
            result = checked.result if checked is not None else "none"
        log.info("batch %s (%s): sealed resolution at %s (check=%s)", batch_id, task_id, commit_sha[:12], result)
        return Engine.fill(sealed, {"resolvedCommit": commit_sha, "resolvedCheck": result})

    def land_resolved(self, landed: Template, failed: Template) -> Any:
        batch_id: str = landed["keys"]["batchId"]
        taken: str = landed["in"]["takenCommit"]
        ws_id = batch_workspace_id(batch_id)
        workspace = self.directory.get(ws_id)
        if workspace is None:
            return Engine.fill(failed, {"landError": f"integration workspace for {batch_id} is missing", "outcome": "failed"})
        repo = Git(Path(workspace.repository))
        if COMMIT.fullmatch(taken) is None or not repo.holds(taken, workspace.branch):
            self.end_workspace(batch_id)
            return Engine.fill(failed, {"landError": f"{taken!r} is not a commit on {workspace.branch}", "outcome": "failed"})
        taken = repo.head(taken)
        try:
            merge_sha = self.land_fast_forward(workspace, taken)
        except WorkspaceError as err:
            self.end_workspace(batch_id)
            log.info("batch %s: land_resolved failed: %s", batch_id, err)
            return Engine.fill(failed, {"landError": str(err), "outcome": "failed"})
        self.end_workspace(batch_id)
        log.info("batch %s: landed approved resolution at %s", batch_id, merge_sha[:12])
        return Engine.fill(landed, {"mergeSha": merge_sha, "outcome": "landed"})

    def reject_resolution(self, rejected: Template) -> Any:
        batch_id: str = rejected["keys"]["batchId"]
        self.end_workspace(batch_id)
        log.info("batch %s: resolution rejected by reviewer", batch_id)
        return Engine.fill(rejected, {"outcome": "failed"})


# -- Plugin ---------------------------------------------------------------------------


class Integrator(RoleActor[IntegratorConfig]):
    """Kindling's batched merge-train plugin: mounts ``Integrate/coordinator``,
    manages conflict resolver containers on shared ``Workshop`` slots,
    automatically progresses split child batches and queued items, watches
    ``Work/MergeFailed`` when ``auto_resolve_conflicts`` is enabled, and serves
    ``/integrate/*`` routes."""

    needs = (Runtime, RestApp, Gate, WorkshopInfo, KnowledgeService)

    async def mount(self, ctx: Context) -> None:
        info = ctx.get(WorkshopInfo)
        self._info = info
        self._kb = ctx.get(KnowledgeService)
        self._directory = Directory(info.directory)
        self._store = QueueStore(info.directory)
        self._locks: dict[str, asyncio.Lock] = {}
        self._train = Train(
            directory=self._directory,
            repositories=info.repositories,
            root=info.root or ctx.root,
            containers=info.containers,
            slots=info.slots,
            limit=info.limit,
            default_image=info.default_image,
            contained=info.contained,
        )

        await super().mount(ctx)

        runtime = ctx.get(Runtime)
        gate = ctx.get(Gate)
        self._runtime = runtime
        integrate_proto, integrate_role = runtime.role(self.config.role)
        self._protocol = integrate_proto

        await ctx.enter(gate.own(OWNER, ["queue"]))
        ctx.on(Dispatching, lambda dispatching, next: self._held(dispatching, next))
        ctx.on(DispatchFinished, lambda finished: self._after_dispatch(runtime, integrate_proto, integrate_role, finished))
        ctx.ready(lambda: self._recover(runtime))
        await ctx.enter(ctx.get(RestApp).include(self._router(runtime, gate)))

    def actor(self, ctx: Context, protocol: Protocol, role: str) -> Actor:
        return self._train

    def _lock(self, project: str) -> asyncio.Lock:
        lock = self._locks.get(project)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[project] = lock
        return lock

    # -- Container & retry reset for Integrate/resolver -------------------------------

    async def _held(self, dispatching: Dispatching, next: Next[Dispatching]) -> Any:
        if dispatching.role != self.config.resolver:
            return await next()
        [batch_id] = {t["keys"]["batchId"] for t in dispatching.turn["templates"]}
        ws_id = batch_workspace_id(batch_id)
        workspace = self._directory.open(ws_id)
        # On retry of a failed resolver turn, restore the exact conflict state cleanly.
        t0 = dispatching.turn["templates"][0]
        task_id = str(t0["in"].get("conflictTask", ""))
        commits = json.loads(str(t0["in"].get("commitsJson", "{}"))) if "commitsJson" in t0["in"] else {}
        if not commits:
            rec = self._runtime.acting(self.config.role).record({"batchId": batch_id})
            if rec is not None:
                vals = {**rec["entry"], **{k: v for c in rec["cells"] for k, v in c["values"].items()}}
                commits = json.loads(str(vals.get("commitsJson", "{}")))
        commit = commits.get(task_id)
        if commit:
            await asyncio.to_thread(self._train.prepare_conflict_tree, workspace, task_id, commit)

        image = self._train.image_for(workspace.project)
        if self._info.contained and self._info.containers is not None and image is not None:
            name = self._info.containers.name("resolve", workspace.task)
            if self._info.slots is not None:
                await self._info.slots.acquire()
            try:
                starting = asyncio.ensure_future(
                    self._info.containers.start(name, image, Place(Path(workspace.tree), Path(workspace.repository)))
                )
                try:
                    await asyncio.shield(starting)
                except asyncio.CancelledError:
                    await asyncio.wait({starting})
                    if not starting.cancelled():
                        starting.exception()
                    raise
                return await next()
            finally:
                await self._info.containers.remove(name)
                if self._info.slots is not None:
                    self._info.slots.release()
        return await next()

    # -- Queue operations -------------------------------------------------------------

    def _resolve_task_commit(self, project: str, task_id: str, commit: str | None) -> tuple[str, str, list[str]]:
        repo_path, repo_cfg = self._train.repo_path(project)
        git = Git(repo_path)
        branch = self._directory.branch(task_id)
        ws = self._directory.get(task_id)
        if ws is not None:
            branch = ws.branch
        if commit is not None:
            if COMMIT.fullmatch(commit) is None or git.run("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", check=False).returncode != 0:
                raise WorkspaceError(f"commit {commit!r} does not exist in repository of {project}")
            sha = git.head(commit)
        else:
            if git.run("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode != 0:
                raise WorkspaceError(f"branch {branch!r} does not exist in repository of {project}")
            sha = git.head(branch)
        base = git.out("merge-base", repo_cfg.branch, sha).strip()
        touched = [f for f in git.out("diff", "--name-only", base, sha).splitlines() if f.strip()]
        return sha, branch, touched

    async def enqueue(self, project: str, task_id: str, commit: str | None = None, *, flush: bool = True) -> EnqueueResponse:
        async with self._lock(project):
            sha, branch, touched = await asyncio.to_thread(self._resolve_task_commit, project, task_id, commit)
            state = await asyncio.to_thread(self._store.load, project)
            # Replace an existing non-landed entry for the same task, or skip if already queued at same commit
            existing = next((it for it in state.items if it.task_id == task_id and it.status in ("queued", "in_batch")), None)
            if existing is not None:
                item = existing
            else:
                item = QueueItem(
                    task_id=task_id,
                    project=project,
                    commit=sha,
                    branch=branch,
                    touched_files=touched,
                    status="queued",
                )
                state.items.append(item)
                await asyncio.to_thread(self._store.save, state)
            started: str | None = None
            if flush:
                started = await self._maybe_start_next_locked(project)
            return EnqueueResponse(item=item, batch_id=started)

    async def flush(self, project: str | None = None) -> list[str]:
        projects = [project] if project is not None else sorted(set(self._store.projects()) | set(self._info.repositories.keys()))
        started: list[str] = []
        for proj in projects:
            async with self._lock(proj):
                bid = await self._maybe_start_next_locked(proj)
                if bid is not None:
                    started.append(bid)
        return started

    async def _maybe_start_next_locked(self, project: str) -> str | None:
        state = await asyncio.to_thread(self._store.load, project)
        if state.active_batch is not None:
            return None
        if project not in self._info.repositories:
            return None

        repo_path, repo_cfg = self._train.repo_path(project)
        base_sha = await asyncio.to_thread(lambda: Git(repo_path).head(repo_cfg.branch))

        batch_id: str
        task_ids: list[str]
        commits: dict[str, str]

        if state.pending_splits:
            pending = state.pending_splits.pop(0)
            batch_id = pending.batch_id
            task_ids = list(pending.task_ids)
            commits = dict(pending.commits)
        else:
            picked = select_batch(state.items, self.config.batch_size)
            if not picked:
                return None
            batch_id = f"{project}-b{state.next_seq}"
            state.next_seq += 1
            task_ids = [it.task_id for it in picked]
            commits = {it.task_id: it.commit for it in picked}

        for it in state.items:
            if it.task_id in task_ids and it.status == "queued":
                it.status = "in_batch"
                it.batch_id = batch_id
            elif it.task_id in task_ids and it.status == "in_batch":
                it.batch_id = batch_id

        state.active_batch = batch_id
        await asyncio.to_thread(self._store.save, state)

        lead = self._runtime.acting(self.config.lead)
        if lead.record({"batchId": batch_id}) is not None:
            return batch_id
        opening = lead.opening()
        if opening is None:
            state.active_batch = None
            await asyncio.to_thread(self._store.save, state)
            return None
        [template] = [t for t in opening["templates"] if t["message"] == "OpenBatch"]
        tx = Engine.fill(
            template,
            {
                "batchId": batch_id,
                "projectId": project,
                "targetBranch": repo_cfg.branch,
                "baseSha": base_sha,
                "taskIds": ",".join(task_ids),
                "commitsJson": json.dumps(commits, sort_keys=True),
            },
        )
        submitted = lead.submit(tx, by="integrator")
        if submitted["outcome"]["outcome"] != "accepted":
            log.warning("failed to open Integrate batch %s: %s", batch_id, submitted["outcome"])
            state.active_batch = None
            await asyncio.to_thread(self._store.save, state)
            return None
        log.info("opened Integrate batch %s for %s: tasks=%s base=%s", batch_id, project, task_ids, base_sha[:12])
        return batch_id

    # -- Dispatch lifecycle reactions -------------------------------------------------

    async def _after_dispatch(
        self,
        runtime: Runtime,
        integrate_proto: Protocol,
        integrate_role: str,
        finished: DispatchFinished,
    ) -> None:
        result = finished.result
        submitted = result["submitted"]
        if submitted is None or submitted["outcome"]["outcome"] != "accepted":
            return

        # 1. Watch Integrate/coordinator terminal messages
        if result["protocol"] == integrate_proto.content_hash and result["role"] == integrate_role:
            await self._on_coordinator_finished(runtime, dict(result["keys"]))
            return

        # 2. Optionally watch Work/workshop MergeFailed to auto-enqueue conflicts
        if self.config.auto_resolve_conflicts:
            try:
                work_proto, work_role = runtime.role(self.config.work_role)
            except Exception:
                return
            if result["protocol"] == work_proto.content_hash and result["role"] == work_role:
                await self._on_work_finished(runtime, dict(result["keys"]))

    async def _on_work_finished(self, runtime: Runtime, keys: dict[str, Any]) -> None:
        record = runtime.acting(self.config.work_role).record(keys)
        if record is None:
            return
        sent = {m for cell in record["cells"] for m in cell["messages"]}
        if "MergeFailed" not in sent:
            return
        vals = {**record["entry"], **{k: v for cell in record["cells"] for k, v in cell["values"].items()}}
        project = str(vals.get("projectId", ""))
        task_id = str(vals.get("taskId", ""))
        taken = str(vals.get("taken", ""))
        if not project or not task_id or not taken:
            return
        log.info("Work/MergeFailed for %s (%s): auto-enqueueing into Integrate merge train", task_id, taken[:12])
        try:
            await self.enqueue(project, task_id, taken, flush=True)
        except WorkspaceError as err:
            log.warning("could not auto-enqueue %s after MergeFailed: %s", task_id, err)

    async def _on_coordinator_finished(self, runtime: Runtime, keys: dict[str, Any]) -> None:
        record = runtime.acting(self.config.role).record(keys)
        if record is None:
            return
        sent = {m for cell in record["cells"] for m in cell["messages"]}
        vals = {**record["entry"], **{k: v for cell in record["cells"] for k, v in cell["values"].items()}}
        batch_id = str(vals.get("batchId", ""))
        project = str(vals.get("projectId", ""))
        if not batch_id or not project:
            return

        terminal = sent & {"Landed", "LandedResolved", "Split", "Aborted", "LandFailed", "Rejected"}
        if not terminal:
            return

        task_ids = parse_csv(str(vals.get("taskIds", "")))
        commits: dict[str, str] = json.loads(str(vals.get("commitsJson", "{}")))

        async with self._lock(project):
            state = await asyncio.to_thread(self._store.load, project)
            if "Landed" in sent or "LandedResolved" in sent:
                merge_sha = str(vals.get("mergeSha", ""))
                for it in state.items:
                    if it.task_id in task_ids and it.batch_id == batch_id:
                        it.status = "landed"
                        it.merge_sha = merge_sha
                        it.reason = None
                if state.active_batch == batch_id:
                    state.active_batch = None
                await asyncio.to_thread(self._store.save, state)
                await self._mark_tasks_landed(task_ids, merge_sha)
                await self._maybe_start_next_locked(project)
                return

            if "Split" in sent:
                left = parse_csv(str(vals.get("splitLeft", "")))
                right = parse_csv(str(vals.get("splitRight", "")))
                # Queue .L ahead of .R at the front of pending_splits so .L runs and lands first,
                # then .R automatically opens against the fresh target branch HEAD.
                children: list[PendingSplit] = []
                if left:
                    children.append(PendingSplit(batch_id=f"{batch_id}.L", task_ids=left, commits={t: commits[t] for t in left if t in commits}))
                if right:
                    children.append(PendingSplit(batch_id=f"{batch_id}.R", task_ids=right, commits={t: commits[t] for t in right if t in commits}))
                existing_ids = {p.batch_id for p in state.pending_splits}
                new_children = [c for c in children if c.batch_id not in existing_ids]
                state.pending_splits = new_children + state.pending_splits
                if state.active_batch == batch_id:
                    state.active_batch = None
                await asyncio.to_thread(self._store.save, state)
                await self._maybe_start_next_locked(project)
                return

            # Aborted, LandFailed, or Rejected
            reason = str(vals.get("abortReason") or vals.get("landError") or vals.get("dropReason") or "integration failed")
            branch_moved = "moved from" in reason
            for it in state.items:
                if it.task_id in task_ids and it.batch_id == batch_id:
                    if branch_moved and it.requeues < self.config.max_requeue_on_branch_move:
                        it.status = "queued"
                        it.batch_id = None
                        it.requeues += 1
                        it.reason = f"requeued ({it.requeues}): {reason}"
                    else:
                        it.status = "failed"
                        it.reason = reason
            if state.active_batch == batch_id:
                state.active_batch = None
            await asyncio.to_thread(self._store.save, state)
            await self._maybe_start_next_locked(project)

    async def _mark_tasks_landed(self, task_ids: list[str], merge_sha: str) -> None:
        """Update any existing KB ``Task`` entities in *task_ids* to ``outcome="done"``
        with the landed ``merge`` SHA (clearing any earlier ``Work/MergeFailed`` reason)."""
        try:
            view = await self._kb.for_role(self.config.kb_role)
        except Exception as err:
            log.warning("could not open KB view as %s to mark landed tasks: %s", self.config.kb_role, err)
            return
        for tid in task_ids:
            try:
                await view.patch("Task", tid, {"outcome": "done", "merge": merge_sha, "reason": ""})
            except NotFoundError:
                continue
            except Exception as err:
                log.warning("could not mark Task %s as done in KB: %s", tid, err)

    def _recover(self, runtime: Runtime) -> None:
        """On startup, clear stale active_batch markers whose enactment already
        reached a terminal outcome so queued items resume cleanly."""
        coord = runtime.acting(self.config.role)
        for project in self._store.projects():
            state = self._store.load(project)
            if state.active_batch is None:
                continue
            rec = coord.record({"batchId": state.active_batch})
            if rec is None:
                state.active_batch = None
                self._store.save(state)
                continue
            sent = {m for cell in rec["cells"] for m in cell["messages"]}
            if sent & {"Landed", "LandedResolved", "Split", "Aborted", "LandFailed", "Rejected"}:
                state.active_batch = None
                self._store.save(state)

    # -- Read model for UI & CLI ------------------------------------------------------

    def _list_batches(self, runtime: Runtime, project_filter: str | None = None) -> list[BatchSummary]:
        seen_ids: list[str] = []
        offset = 0
        while True:
            entries = runtime.log.read(offset, 200)
            if not entries:
                break
            for entry in entries:
                value = entry.value
                if not isinstance(value, dict) or value.get("kind") != "sent":
                    continue
                msg = value.get("message")
                if not isinstance(msg, dict) or msg.get("protocol") != self._protocol.content_hash:
                    continue
                bid = (msg.get("keys") or {}).get("batchId")
                if isinstance(bid, str) and bid not in seen_ids:
                    seen_ids.append(bid)
            offset = entries[-1].offset + 1

        coord = runtime.acting(self.config.role)
        out: list[BatchSummary] = []
        for bid in seen_ids:
            rec = coord.record({"batchId": bid})
            if rec is None:
                continue
            sent = {m for cell in rec["cells"] for m in cell["messages"]}
            vals = {**rec["entry"], **{k: v for cell in rec["cells"] for k, v in cell["values"].items()}}
            proj = str(vals.get("projectId", ""))
            if project_filter and proj != project_filter:
                continue
            outcome = vals.get("outcome")
            if "Landed" in sent or "LandedResolved" in sent:
                status: Literal["open", "resolving", "in_review", "landed", "split", "failed"] = "landed"
            elif "Split" in sent:
                status = "split"
            elif "Aborted" in sent or "LandFailed" in sent or "Rejected" in sent:
                status = "failed"
            elif "SealedResolution" in sent:
                status = "in_review"
            elif "NeedsResolve" in sent:
                status = "resolving"
            else:
                status = "open"
            out.append(
                BatchSummary(
                    batch_id=bid,
                    project=proj,
                    target_branch=str(vals.get("targetBranch", "")),
                    base_sha=str(vals.get("baseSha", "")),
                    task_ids=parse_csv(str(vals.get("taskIds", ""))),
                    status=status,
                    outcome=str(outcome) if outcome is not None else None,
                    merge_sha=str(vals["mergeSha"]) if vals.get("mergeSha") else None,
                    check=str(vals["check"]) if vals.get("check") else None,
                    conflict_task=str(vals["conflictTask"]) if vals.get("conflictTask") else None,
                    conflict_files=parse_csv(str(vals.get("conflictFiles", ""))),
                    conflict_reason=str(vals["conflictReason"]) if vals.get("conflictReason") else None,
                    resolution_summary=str(vals["resolutionSummary"]) if vals.get("resolutionSummary") else None,
                    resolved_commit=str(vals["resolvedCommit"]) if vals.get("resolvedCommit") else None,
                    resolved_check=str(vals["resolvedCheck"]) if vals.get("resolvedCheck") else None,
                    split_left=parse_csv(str(vals.get("splitLeft", ""))),
                    split_right=parse_csv(str(vals.get("splitRight", ""))),
                    reason=str(vals.get("abortReason") or vals.get("landError") or vals.get("dropReason") or "") or None,
                )
            )
        return out

    # -- HTTP routes ------------------------------------------------------------------

    def _router(self, runtime: Runtime, gate: Gate) -> APIRouter:
        router = APIRouter(tags=["integrate"])

        async def can_read(caller: Caller) -> None:
            (await gate.effective_scopes_for(caller.roles)).require("read", NOUN)

        async def can_write(caller: Caller) -> None:
            (await gate.effective_scopes_for(caller.roles)).require("write", NOUN)

        @router.get("/integrate/queue", dependencies=[Depends(can_read)])
        async def get_queue(project: str | None = Query(default=None)) -> QueueSnapshot:
            names = [project] if project else sorted(set(self._store.projects()) | set(self._info.repositories.keys()))
            projects: dict[str, list[QueueItem]] = {}
            active: dict[str, str | None] = {}
            for name in names:
                st = await asyncio.to_thread(self._store.load, name)
                projects[name] = st.items
                active[name] = st.active_batch
            batches = await asyncio.to_thread(self._list_batches, runtime, project)
            return QueueSnapshot(projects=projects, active_batches=active, batches=batches)

        @router.post("/integrate/enqueue", dependencies=[Depends(can_write)])
        async def post_enqueue(body: EnqueueRequest) -> EnqueueResponse:
            try:
                return await self.enqueue(body.project, body.task_id, body.commit, flush=body.flush)
            except WorkspaceError as err:
                raise HTTPException(status_code=400, detail=str(err)) from None

        @router.post("/integrate/flush", dependencies=[Depends(can_write)])
        async def post_flush(body: FlushRequest | None = None) -> FlushResponse:
            proj = body.project if body is not None else None
            started = await self.flush(proj)
            return FlushResponse(started=started)

        return router
