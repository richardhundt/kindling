"""Recursive ``Slice`` protocol coordinator, DAG scheduler, git fusion, and LID depth capability.

Implements the formally verified ``protocols/slice.charter`` protocol so tasks can
execute as either:

- **Flat leaf** (``max_depth=0``): single-level ``AssignSlice -> Ready -> Implemented -> SliceDone``.
- **Up-front DAG Decomposer** (``max_depth=1, force_root_decompose=True``): root
  decomposes into a DAG of leaf slices, parallel disjoint-file siblings run
  concurrently, dependent slices inherit fused commits, and root ``Slice/reducer``
  reviews/seals (or triggers surgical ``RepairSlice`` rounds).
- **Dynamic Recursive Fan-Out / Reduce** (``max_depth>=2, force_root_decompose=False``):
  every node chooses ``Implemented`` (base case) or ``Decompose`` (recursive DAG
  fan-out) within ``max_depth`` and ``max_slices``, with local review/reduce at
  every internal node.

Every coordinator turn is strictly non-blocking: ``Decompose`` returns
``Decomposed(outcome="decomposed")`` immediately, and ``DispatchFinished`` +
crash-recovery ``ctx.ready`` advance DAG scheduling, git fusion, reduce rounds,
and surgical repair leaves asynchronously.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from charter.engine import Engine
from charter.engine.types import Template
from charter.model.protocol import Protocol
from firebox import Context, Next
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestContext

from tinderbox.host import Actor, Turn
from tinderbox.runtime import DispatchFinished, Dispatching, RoleActor, RoleConfig, Runtime

from kindling.capabilities import _narrow_tools
from kindling.sandbox import HEAD_CAP, Place
from kindling.skills import SkillCatalog
from kindling.workshop import Checked, Repository, WorkshopInfo
from kindling.workspace import (
    Directory,
    Git,
    GitFailed,
    NoRepository,
    NoWorkspace,
    Workspace,
    WorkspaceError,
    slice_workspace_id,
    unlocked,
)

log = logging.getLogger(__name__)

_LOCAL_CHILD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_RESERVED_CHILD_RE = re.compile(r"^(r\d+|fix\d+|spec|__spec)$")
_REDUCE_SUFFIX_RE = re.compile(r"\.r([1-9]\d*)$")
_NON_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")


def root_slice_id(task_id: str) -> str:
    """Return the root slice identifier ``<task_id>.s0``."""
    return f"{task_id}.s0"


def spec_slice_id(base_id: str) -> str:
    """Return the scope-specification enactment key ``<base_id>.__spec`` (``round = -1``)."""
    return f"{base_slice_id(base_id)}.__spec"


def exec_slice_id_from_spec(slice_id: str) -> str:
    """Strip a trailing ``.__spec`` (or legacy ``.spec``) suffix to obtain the execution slice ID."""
    if slice_id.endswith(".__spec"):
        return slice_id[:-7]
    return slice_id[:-5] if slice_id.endswith(".spec") else slice_id


def reduce_slice_id(base_id: str, round_num: int) -> str:
    """Return the enactment key ``<base_id>.r<round_num>`` for reduce round *round_num* (>= 1)."""
    if round_num < 1:
        raise ValueError(f"reduce round must be >= 1, got {round_num}")
    return f"{base_id}.r{round_num}"


def repair_slice_id(base_id: str, round_num: int) -> str:
    """Return the leaf repair slice key ``<base_id>.fix<round_num>``."""
    if round_num < 1:
        raise ValueError(f"repair round must be >= 1, got {round_num}")
    return f"{base_id}.fix{round_num}"


def base_slice_id(slice_id: str) -> str:
    """Strip any trailing ``.r<N>`` reduce-round suffix to obtain the logical slice ID."""
    return _REDUCE_SUFFIX_RE.sub("", slice_id)


def child_slice_id(parent_id: str, local_id: str) -> str:
    """Return the full hierarchical slice ID ``<parent_id>.<local_id>``."""
    return f"{base_slice_id(parent_id)}.{local_id}"


# -- DAG & repair schemas -------------------------------------------------------------


class ChildSliceSpec(BaseModel):
    """One child node inside a ``Decompose`` DAG."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    goal: str
    target_files: list[str] = Field(default_factory=list, alias="targetFiles")
    contract: str = ""
    depends_on: list[str] = Field(default_factory=list, alias="dependsOn")


class RepairSpec(BaseModel):
    """Surgical repair request emitted in ``RepairSlice.repair``."""

    model_config = ConfigDict(populate_by_name=True)

    fix: str
    goal: str = ""
    target_files: list[str] = Field(default_factory=list, alias="targetFiles")


_TEST_FILE_SUFFIXES = (
    "_test.py",
    "_test.go",
    "_test.rs",
    ".test.ts",
    ".test.tsx",
    ".test.js",
    ".test.jsx",
    ".spec.ts",
    ".spec.tsx",
    ".spec.js",
    ".spec.jsx",
)


def _is_test_path(path: str) -> bool:
    """Return True only for executable test source files (never JSON/YAML/fixture data or conftest.py)."""
    p = Path(path.strip("/"))
    name = p.name
    if name.startswith("test_") and p.suffix == ".py":
        return True
    if name.endswith(_TEST_FILE_SUFFIXES):
        return True
    # Rust integration tests live under tests/*.rs without a _test suffix.
    if "tests" in p.parts and p.suffix == ".rs":
        return True
    return False


def resolve_mechanical_check(
    repo: Repository | None,
    *,
    tier: Literal["leaf", "internal_reduce", "root"],
    changed_files: Sequence[str] = (),
) -> str | None:
    """Resolve the strictly operator-configured mechanical check for a slice tier.

    The coordinator never executes LLM-authored shell commands as pass/fail gates:
    - ``root``: authoritative ``repo.check`` (root reduce or flat root leaf).
    - ``internal_reduce``: ``repo.scoped_check`` with shell-quoted ``{test_files}`` /
      ``{files}`` from ``git diff --name-only`` when matching files changed, else ``repo.fast_check``.
    - ``leaf``: optional ``repo.fast_check`` (fast compile/syntax check), else ``None``.
    """
    if repo is None:
        return None
    if tier == "root":
        return repo.check
    if tier == "internal_reduce":
        if repo.scoped_check:
            files = [f for f in changed_files if f]
            test_files = [f for f in files if _is_test_path(f)]
            needs_tests = "{test_files}" in repo.scoped_check
            needs_files = "{files}" in repo.scoped_check
            if (not needs_tests or test_files) and (not needs_files or files):
                return repo.scoped_check.format(
                    test_files=" ".join(shlex.quote(f) for f in test_files),
                    files=" ".join(shlex.quote(f) for f in files),
                )
        return repo.fast_check
    return repo.fast_check


class DagValidationError(ValueError):
    """Raised when a submitted ``Decompose`` DAG is malformed, cyclic, or over budget."""


def _normalize_child_id(raw_id: str, *, parent_id: str = "", task_id: str = "") -> str:
    """Map an arbitrary LLM-chosen child handle into a collision-free local slice segment.

    Strips redundant ``<parent>.`` or ``<task>.`` prefixes, slugifies punctuation/slashes/dots,
    and namespaces coordinator-reserved segments (``spec``, ``__spec``, ``r1``, ``fix1``)
    with a ``c-`` prefix so model-chosen labels can never collide with internal enactments.
    """
    cid = raw_id.strip()
    for prefix in (base_slice_id(parent_id) if parent_id else "", task_id):
        if prefix and cid.startswith(f"{prefix}."):
            cid = cid[len(prefix) + 1 :]
            break
    cid = _NON_SLUG_RE.sub("-", cid).strip("-_")
    if not cid or not _LOCAL_CHILD_RE.fullmatch(cid) or _RESERVED_CHILD_RE.fullmatch(cid):
        cid = f"c-{cid}" if cid else ""
    return cid


def parse_and_validate_dag(
    raw: str | list[dict[str, Any]] | dict[str, Any],
    *,
    depth: int,
    max_depth: int,
    existing_slices: int,
    max_slices: int,
    max_children: int = 5,
    parent_id: str = "",
    task_id: str = "",
) -> list[ChildSliceSpec]:
    """Parse and validate a ``Decompose`` DAG payload (native Charter ``ChildSlice[]``
    list or JSON string) against depth, per-node fan-out (``max_children``),
    circuit-breaker (``max_slices``), naming, reference, and acyclicity constraints."""
    if depth >= max_depth:
        raise DagValidationError(f"cannot decompose at depth {depth}: max_depth is {max_depth}")
    if isinstance(raw, str):
        try:
            parsed: Any = json.loads(raw)
        except ValueError as err:
            raise DagValidationError(f"dag is not valid JSON: {err}") from None
    else:
        parsed = raw

    if isinstance(parsed, dict) and isinstance(parsed.get("slices"), list):
        items = parsed["slices"]
    elif isinstance(parsed, list):
        items = parsed
    else:
        raise DagValidationError("dag must be a list of child slices")

    if not items:
        raise DagValidationError("DAG must contain at least one child slice")
    if len(items) > max_children:
        raise DagValidationError(
            f"DAG requests {len(items)} child slice(s), exceeding per-node max_children={max_children}"
        )
    if existing_slices + len(items) > max_slices:
        raise DagValidationError(
            f"DAG requests {len(items)} child slice(s), exceeding circuit-breaker max_slices={max_slices} "
            f"(already allocated {existing_slices})"
        )

    raw_specs: list[ChildSliceSpec] = []
    raw_to_norm: dict[str, str] = {}
    seen_raw: set[str] = set()
    seen: set[str] = set()
    for idx, item in enumerate(items):
        try:
            spec = ChildSliceSpec.model_validate(item)
        except ValidationError as err:
            raise DagValidationError(f"invalid child slice at index {idx}: {err}") from None
        raw_key = spec.id.strip()
        if not raw_key:
            raise DagValidationError(f"child slice at index {idx} must specify a non-empty id")
        if raw_key in seen_raw:
            raise DagValidationError(f"duplicate child slice id {raw_key!r}")
        seen_raw.add(raw_key)
        norm_id = _normalize_child_id(raw_key, parent_id=parent_id, task_id=task_id) or f"c{idx + 1}"
        if norm_id in seen:
            suffix = 2
            while f"{norm_id}-{suffix}" in seen:
                suffix += 1
            norm_id = f"{norm_id}-{suffix}"
        if not spec.goal.strip():
            raise DagValidationError(f"child slice {norm_id!r} must specify a non-empty goal")
        seen.add(norm_id)
        raw_to_norm[spec.id] = norm_id
        raw_to_norm[raw_key] = norm_id
        raw_specs.append(spec)

    specs: list[ChildSliceSpec] = [
        spec.model_copy(
            update={
                "id": raw_to_norm[spec.id],
                "depends_on": [
                    raw_to_norm.get(
                        dep,
                        raw_to_norm.get(dep.strip(), _normalize_child_id(dep, parent_id=parent_id, task_id=task_id)),
                    )
                    for dep in spec.depends_on
                ],
            }
        )
        for spec in raw_specs
    ]

    # Validate dependency references and acyclicity via Kahn's topological sort.
    indegree: dict[str, int] = {s.id: 0 for s in specs}
    dependents: dict[str, list[str]] = {s.id: [] for s in specs}
    for spec in specs:
        for dep in spec.depends_on:
            if dep not in seen:
                raise DagValidationError(f"child slice {spec.id!r} depends on unknown sibling {dep!r}")
            if dep == spec.id:
                raise DagValidationError(f"child slice {spec.id!r} cannot depend on itself")
            indegree[spec.id] += 1
            dependents[dep].append(spec.id)

    queue: deque[str] = deque(cid for cid, deg in indegree.items() if deg == 0)
    visited = 0
    while queue:
        cur = queue.popleft()
        visited += 1
        for nxt in dependents[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    if visited != len(specs):
        raise DagValidationError("DAG contains a dependency cycle")

    return specs


def parse_repair_spec(raw: str | dict[str, Any]) -> RepairSpec:
    """Parse ``RepairSlice.repair`` (native Charter ``RepairSpec`` dict or string fallback)."""
    if isinstance(raw, dict):
        try:
            return RepairSpec.model_validate(raw)
        except ValidationError:
            return RepairSpec(fix=str(raw.get("fix") or raw))
    text = raw.strip()
    if text.startswith("{"):
        try:
            return RepairSpec.model_validate_json(text)
        except ValidationError:
            pass
    return RepairSpec(fix=text or "Address issues identified during slice reduction.")


# -- Durable slice tree store ---------------------------------------------------------


@dataclass
class ChildState:
    local_id: str
    full_slice_id: str
    goal: str
    target_files: list[str]
    contract: str
    depends_on: list[str]
    status: str = "pending"  # pending | dispatched | sealed | failed
    commit: str = ""
    check: str = "none"
    summary: str = ""
    error: str = ""


@dataclass
class SliceTreeState:
    slice_id: str  # logical base slice ID (no .rN suffix)
    task_id: str
    project_id: str
    parent_id: str
    depth: int
    base_commit: str
    goal: str
    target_files: list[str]
    contract: str
    parent_spec: str = ""
    children: list[ChildState] = field(default_factory=list)
    merged_children: list[str] = field(default_factory=list)
    merge_errors: list[str] = field(default_factory=list)
    active_round: int = 0
    pending_repair_id: str | None = None
    repair_history: list[dict[str, Any]] = field(default_factory=list)
    status: str = "decomposed"  # decomposed | reducing | repairing | sealed | failed
    combined_commit: str = ""
    combined_check: str = "none"
    final_summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SliceTreeState:
        child_fields = set(ChildState.__dataclass_fields__)
        tree_fields = set(cls.__dataclass_fields__)
        raw_children = [ChildState(**{k: v for k, v in c.items() if k in child_fields}) for c in data.get("children", [])]
        cleaned = {k: v for k, v in data.items() if k in tree_fields and k != "children"}
        return cls(**cleaned, children=raw_children)


class SliceStore:
    """Atomic JSON persistence for decomposed slice DAG states under ``<workspaces>/slices/``."""

    def __init__(self, root: Path) -> None:
        self.root = root / "slices"

    def _file(self, slice_id: str) -> Path:
        return self.root / f"{base_slice_id(slice_id)}.json"

    def get(self, slice_id: str) -> SliceTreeState | None:
        path = self._file(slice_id)
        if not path.exists():
            return None
        return SliceTreeState.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def put(self, state: SliceTreeState) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._file(state.slice_id)
        tmp = path.with_suffix(".json.new")
        tmp.write_text(json.dumps(state.to_dict(), indent=2), encoding="utf-8")
        tmp.replace(path)

    def all_states(self) -> list[SliceTreeState]:
        if not self.root.exists():
            return []
        return [SliceTreeState.from_dict(json.loads(p.read_text(encoding="utf-8"))) for p in sorted(self.root.glob("*.json"))]

    def count_for_task(self, task_id: str) -> int:
        """Count logical slices already allocated for *task_id* (1 root + all decomposed children)."""
        total = 1
        for state in self.all_states():
            if state.task_id == task_id:
                total += len(state.children)
        return total


# -- Configuration & Firebox service metadata -----------------------------------------


@dataclass(frozen=True)
class SliceInfo:
    """Typed Firebox service provided by ``SliceCoordinator`` for capabilities and tools."""

    max_depth: int
    max_children: int
    max_slices: int
    max_repairs: int
    force_root_decompose: bool
    specify_root: bool = True
    count_for_task: Callable[[str], int] | None = None


class SliceCoordinatorConfig(RoleConfig):
    role: str = "Slice/coordinator"
    lead: str = "Slice/lead"
    specifier: str = "Slice/specifier"
    worker: str = "Slice/worker"
    reducer: str = "Slice/reducer"
    max_depth: int = Field(default=2, ge=0)
    """Maximum recursion depth (0 = flat leaves only, 1 = up-front DAG, 2+ = recursive)."""
    max_children: int = Field(default=5, ge=1)
    """Maximum child slices per single ``Decompose`` fan-out (primary compositional bound)."""
    max_slices: int = Field(default=20, ge=1)
    """Task-wide safety circuit breaker capping total slices (degrades gracefully to leaf execution)."""
    max_repairs: int = Field(default=2, ge=0)
    """Maximum ``RepairSlice`` rounds per decomposed node before ending as failed."""
    force_root_decompose: bool = False
    """When ``True`` (and ``max_depth >= 1``), instructs root (depth 0) to always decompose."""
    specify_root: bool = True
    """When ``True``, run read-only ``Slice/specifier`` (`round=-1`) before root execution/decomposition."""
    merge_root_to_target: bool = False
    """When ``True``, merges a sealed root slice commit onto the project's target branch."""
    max_parallel_slices: int = Field(default=0, ge=0)
    """Optional cap on simultaneously dispatched child slices per parent DAG (0 = unlimited)."""


# -- Slice actor & coordinator --------------------------------------------------------


class SliceBench:
    """Deterministic actor handling every ``Slice/coordinator`` turn."""

    def __init__(
        self,
        directory: Directory,
        store: SliceStore,
        info: WorkshopInfo,
        *,
        max_depth: int = 2,
        max_children: int = 5,
        max_slices: int = 20,
        max_repairs: int = 2,
        merge_root_to_target: bool = False,
    ) -> None:
        self.directory = directory
        self.store = store
        self.info = info
        self.max_depth = max_depth
        self.max_children = max_children
        self.max_slices = max_slices
        self.max_repairs = max_repairs
        self.merge_root_to_target = merge_root_to_target

    async def __call__(self, turn: Turn) -> Any:
        by: dict[str, Template] = {tpl["message"]: tpl for tpl in turn["templates"]}
        if "Ready" in by and "ReadyToReduce" in by and "ReadyToSpecify" in by:
            return await self.prepare(by["Ready"], by["ReadyToSpecify"], by["ReadyToReduce"], by["Unavailable"])
        if "SliceSpecified" in by:
            return await asyncio.to_thread(self.finish_specify, by["SliceSpecified"])
        if "SliceDone" in by:
            return await self.finish_leaf(by["SliceDone"])
        if "Decomposed" in by:
            return await asyncio.to_thread(self.accept_decompose, by["Decomposed"], by["DecomposeFailed"])
        if "SliceSealed" in by:
            return await asyncio.to_thread(self.seal_reduced, by["SliceSealed"])
        if "SliceRepaired" in by:
            return await asyncio.to_thread(self.accept_repair, by["SliceRepaired"])
        if "SliceFailed" in by:
            return await asyncio.to_thread(self.fail_reduced, by["SliceFailed"])
        raise RuntimeError(f"SliceBench has no step for turn templates {sorted(by)}")

    async def prepare(
        self,
        ready: Template,
        to_specify: Template,
        to_reduce: Template,
        unavailable: Template,
    ) -> Any:
        given = ready["in"]
        sid: str = ready["keys"]["sliceId"]
        round_num: int = given["round"]
        project: str = unavailable["in"]["projectId"]
        base_commit: str = given["baseCommit"]

        # Specification round (round < 0): create temporary read-only inspection worktree for Slice/specifier.
        if round_num < 0:
            try:
                workspace = await asyncio.to_thread(self.make_workspace, sid, project, base_commit)
            except WorkspaceError as err:
                log.info("no slice specify workspace for %s: %s", sid, err)
                return Engine.fill(unavailable, {"unavailableReason": str(err), "outcome": "failed"})
            return Engine.fill(to_specify, {"specWorkspace": workspace.branch})

        # Reduce round (round >= 1): jump directly to Slice/reducer with the fused slice state.
        if round_num >= 1:
            tree_state = self.store.get(sid)
            if tree_state is None:
                return Engine.fill(
                    unavailable,
                    {"unavailableReason": f"no decomposed tree state found for reduce slice {sid}", "outcome": "failed"},
                )
            child_summary: list[dict[str, str]] = [
                {
                    "id": c.local_id,
                    "sliceId": c.full_slice_id,
                    "status": c.status,
                    "commit": c.commit,
                    "check": c.check,
                    "summary": c.summary,
                    "error": c.error,
                }
                for c in tree_state.children
            ]
            for rep in tree_state.repair_history:
                child_summary.append(
                    {
                        "id": str(rep.get("repairId", "repair")),
                        "sliceId": str(rep.get("repairId", "")),
                        "status": str(rep.get("outcome", "")),
                        "commit": str(rep.get("commit", "")),
                        "check": str(rep.get("check", "none")),
                        "summary": str(rep.get("summary", "")),
                        "error": str(rep.get("error", "")),
                    }
                )
            for idx, merr in enumerate(tree_state.merge_errors, 1):
                child_summary.append(
                    {
                        "id": f"merge-error-{idx}",
                        "sliceId": tree_state.slice_id,
                        "status": "failed",
                        "commit": tree_state.combined_commit,
                        "check": "failed",
                        "summary": "",
                        "error": merr,
                    }
                )
            return Engine.fill(
                to_reduce,
                {
                    "childResults": child_summary,
                    "combinedCommit": tree_state.combined_commit,
                    "combinedCheck": tree_state.combined_check,
                },
            )

        # Execution round (round == 0): create or reuse the slice's isolated git worktree.
        try:
            workspace = await asyncio.to_thread(self.make_workspace, sid, project, base_commit)
        except WorkspaceError as err:
            log.info("no slice workspace for %s: %s", sid, err)
            return Engine.fill(unavailable, {"unavailableReason": str(err), "outcome": "failed"})
        return Engine.fill(ready, {"workspace": workspace.branch})

    def finish_specify(self, spec_tpl: Template) -> Any:
        sid: str = spec_tpl["keys"]["sliceId"]
        ws = self.directory.get(slice_workspace_id(sid))
        if ws is not None:
            self.end_workspace(ws)
        return Engine.fill(spec_tpl, {"outcome": "specified"})

    async def finish_leaf(self, done_tpl: Template) -> Any:
        sid: str = done_tpl["keys"]["sliceId"]
        parent_id: str = done_tpl["in"]["parentId"]
        ws_key = slice_workspace_id(sid)
        workspace = self.directory.open(ws_key)
        commit = await asyncio.to_thread(self._commit_tree, workspace, f"Slice {sid}")
        # Strictly operator-configured mechanical check: full repo.check on flat root leaf,
        # optional fast_check on internal child leaves (never LLM-authored commands).
        repo_cfg = self.info.repositories.get(workspace.project)
        tier: Literal["leaf", "root"] = "root" if parent_id == "" else "leaf"
        check_cmd = resolve_mechanical_check(repo_cfg, tier=tier)
        check_result = await self._run_check(workspace, commit, check_cmd)
        outcome = "failed" if check_result == "failed" else "sealed"
        if outcome == "sealed" and not parent_id and self.merge_root_to_target:
            await asyncio.to_thread(self._merge_to_target, workspace, commit, f"Slice {sid}")
        await asyncio.to_thread(self.end_workspace, workspace)
        return Engine.fill(done_tpl, {"commit": commit, "check": check_result, "outcome": outcome})

    def accept_decompose(self, ok_tpl: Template, err_tpl: Template) -> Any:
        given = ok_tpl["in"]
        sid: str = ok_tpl["keys"]["sliceId"]
        task_id: str = given["taskId"]
        parent_id: str = given["parentId"]
        depth: int = given["depth"]
        dag: list[dict[str, Any]] = given["dag"]

        ws_key = slice_workspace_id(sid)
        workspace = self.directory.get(ws_key)
        if workspace is None:
            return Engine.fill(err_tpl, {"decomposeError": f"missing workspace for {sid}", "outcome": "failed"})

        # Idempotent retry: if already decomposed and saved, accept cleanly.
        existing = self.store.get(sid)
        if existing is not None:
            return Engine.fill(ok_tpl, {"outcome": "decomposed"})

        prof = self.info.task_profiles.get(task_id)
        eff_max_depth = prof.max_depth if (prof is not None and isinstance(getattr(prof, "max_depth", None), int)) else self.max_depth
        eff_max_children = prof.max_children if (prof is not None and isinstance(getattr(prof, "max_children", None), int)) else self.max_children
        try:
            specs = parse_and_validate_dag(
                dag,
                depth=depth,
                max_depth=eff_max_depth,
                existing_slices=self.store.count_for_task(task_id),
                max_slices=self.max_slices,
                max_children=eff_max_children,
                parent_id=sid,
                task_id=task_id,
            )
        except DagValidationError as err:
            log.info("rejected DAG for %s: %s", sid, err)
            self.end_workspace(workspace)
            return Engine.fill(err_tpl, {"decomposeError": str(err), "outcome": "failed"})

        # Commit any preparatory state on the slice branch (usually clean) so branch HEAD is authoritative.
        base_head = self._commit_tree(workspace, f"Slice {sid} base")
        children = [
            ChildState(
                local_id=s.id,
                full_slice_id=child_slice_id(sid, s.id),
                goal=s.goal,
                target_files=list(s.target_files),
                contract=s.contract,
                depends_on=list(s.depends_on),
            )
            for s in specs
        ]
        # Store metadata from AssignSlice (recovered later when opening reduce rounds).
        meta = self._read_slice_meta(sid)
        state = SliceTreeState(
            slice_id=base_slice_id(sid),
            task_id=task_id,
            project_id=workspace.project,
            parent_id=parent_id,
            depth=depth,
            base_commit=base_head,
            goal=meta.get("goal", ""),
            target_files=list(meta.get("targetFiles") or []),
            contract=meta.get("contract", ""),
            parent_spec=meta.get("parentSpec", ""),
            children=children,
            combined_commit=base_head,
        )
        self.store.put(state)
        return Engine.fill(ok_tpl, {"outcome": "decomposed"})

    def seal_reduced(self, sealed_tpl: Template) -> Any:
        given = sealed_tpl["in"]
        sid: str = sealed_tpl["keys"]["sliceId"]
        parent_id: str = given["parentId"]
        commit: str = given["combinedCommit"]
        combined_check: str = str(given.get("combinedCheck") or "none")
        summary: str = given["sealSummary"]
        logical = base_slice_id(sid)
        state = self.store.get(logical)
        # Mechanical invariant: never seal or merge a commit whose authoritative check failed.
        if combined_check == "failed":
            log.warning("refusing SealSlice on %s: combinedCheck is 'failed'", sid)
            if state is not None:
                state.status = "failed"
                state.final_summary = f"SealSlice refused: authoritative check failed ({summary})"
                state.combined_commit = commit
                self.store.put(state)
            ws = self.directory.get(slice_workspace_id(logical))
            if ws is not None:
                self.end_workspace(ws)
            return Engine.fill(sealed_tpl, {"commit": commit, "outcome": "failed"})
        if state is not None:
            state.status = "sealed"
            state.final_summary = summary
            state.combined_commit = commit
            self.store.put(state)
        ws = self.directory.get(slice_workspace_id(logical))
        if ws is not None:
            if not parent_id and self.merge_root_to_target:
                self._merge_to_target(ws, commit, f"Slice {logical}")
            self.end_workspace(ws)
        return Engine.fill(sealed_tpl, {"commit": commit, "outcome": "sealed"})

    def accept_repair(self, rep_tpl: Template) -> Any:
        given = rep_tpl["in"]
        sid: str = rep_tpl["keys"]["sliceId"]
        round_num: int = given["round"]
        logical = base_slice_id(sid)
        state = self.store.get(logical)
        if round_num <= self.max_repairs and state is not None:
            state.status = "repairing"
            state.pending_repair_id = repair_slice_id(logical, round_num)
            self.store.put(state)
            return Engine.fill(rep_tpl, {"outcome": "repairing"})
        if state is not None:
            state.status = "failed"
            self.store.put(state)
        ws = self.directory.get(slice_workspace_id(logical))
        if ws is not None:
            self.end_workspace(ws)
        return Engine.fill(rep_tpl, {"outcome": "failed"})

    def fail_reduced(self, fail_tpl: Template) -> Any:
        given = fail_tpl["in"]
        sid: str = fail_tpl["keys"]["sliceId"]
        reason: str = given["failReason"]
        logical = base_slice_id(sid)
        state = self.store.get(logical)
        if state is not None:
            state.status = "failed"
            state.final_summary = reason
            self.store.put(state)
        ws = self.directory.get(slice_workspace_id(logical))
        if ws is not None:
            self.end_workspace(ws)
        return Engine.fill(fail_tpl, {"outcome": "failed"})

    # -- workspace, metadata, git, and check helpers ----------------------------------

    def _meta_file(self, slice_id: str) -> Path:
        return self.directory.root / "slice_meta" / f"{base_slice_id(slice_id)}.json"

    def save_slice_meta(self, slice_id: str, values: dict[str, Any]) -> None:
        path = self._meta_file(slice_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values, indent=2), encoding="utf-8")

    def _read_slice_meta(self, slice_id: str) -> dict[str, Any]:
        path = self._meta_file(slice_id)
        if not path.exists():
            return {}
        return dict(json.loads(path.read_text(encoding="utf-8")))

    def make_workspace(self, slice_id: str, project: str, base_commit: str) -> Workspace:
        ws_key = slice_workspace_id(slice_id)
        found = self.directory.get(ws_key)
        if found is not None:
            if found.ended:
                raise NoWorkspace(f"slice workspace {slice_id} has already ended")
            return found
        if project not in self.info.repositories:
            raise NoRepository(f"the project {project} has no repository in this deployment")
        given = self.info.repositories[project]
        root = self.info.root or Path.cwd()
        repository = (root / given.path).resolve()
        git = Git(repository)
        branch = self.directory.branch(ws_key)
        tree = self.directory.tree(ws_key)
        tree.parent.mkdir(parents=True, exist_ok=True)
        if git.run("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
            base = git.head(base_commit) if base_commit else git.out("merge-base", given.branch, branch).strip()
            if not tree.exists():
                git.run("worktree", "add", "-q", str(tree), branch)
        else:
            base = git.head(base_commit) if base_commit else git.head(given.branch)
            git.run("worktree", "add", "-q", "-b", branch, str(tree), base)
        workspace = Workspace(
            task=ws_key,
            project=project,
            repository=str(repository),
            target=given.branch,
            branch=branch,
            base=base,
            tree=str(tree),
            kind="slice",
        )
        self.directory.put(workspace)
        return workspace

    def end_workspace(self, workspace: Workspace) -> None:
        if workspace.ended:
            return
        if Path(workspace.tree).exists():
            unlocked(Path(workspace.tree))
            Git(Path(workspace.repository)).run("worktree", "remove", "--force", workspace.tree)
        self.directory.put(replace(workspace, ended=True))

    def _commit_tree(self, workspace: Workspace, message: str) -> str:
        tree = Git(Path(workspace.tree))
        tree.commit(message)
        return tree.head()

    def _merge_to_target(self, workspace: Workspace, commit: str, message: str) -> None:
        repo = Git(Path(workspace.repository))
        if repo.holds(commit, workspace.target):
            return
        repo.merge(commit, message)

    def changed_files(self, workspace: Workspace, base_commit: str, head_commit: str) -> list[str]:
        if not base_commit or not head_commit or base_commit == head_commit:
            return []
        git = Git(Path(workspace.repository))
        return git.out("diff", "--name-only", base_commit, head_commit).split()

    def _keep_check(self, task_key: str, done: Checked) -> None:
        file = self.directory.checks(task_key) / f"{done.commit}.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(".json.new")
        tmp.write_text(json.dumps(done.model_dump(), indent=2), encoding="utf-8")
        tmp.replace(file)

    def copy_check(self, from_task_key: str, from_commit: str, to_task_key: str, to_commit: str) -> None:
        """Mirror a child/repair leaf's persisted ``Checked`` record onto the parent slice's
        fused commit so ``review_check(combinedCommit)`` always shows the latest check output."""
        src = self.directory.checks(from_task_key) / f"{from_commit}.json"
        if not src.exists():
            return
        done = Checked.model_validate_json(src.read_text(encoding="utf-8"))
        self._keep_check(to_task_key, done.model_copy(update={"task": to_task_key, "commit": to_commit}))

    async def _run_check(self, workspace: Workspace, commit: str, check_cmd: str | None) -> str:
        if not check_cmd:
            return "none"
        if not self.info.contained or self.info.containers is None or self.info.slots is None:
            return "none"
        image, rules, extra_env, setup_cmds = self.info.container_spec(workspace.project)
        if image is None:
            return "none"
        place = Place(workspace=Path(workspace.tree), repository=Path(workspace.repository))
        cname = self.info.containers.name("slice-check", workspace.task)
        await self.info.slots.acquire()
        try:
            await self.info.containers.start(cname, image, place, rules=rules, extra_env=extra_env, setup=setup_cmds)
            ran = await self.info.containers.run(cname, check_cmd, place.workspace, self.info.limit, head_bytes=HEAD_CAP)
            result = "passed" if ran.status == 0 else "failed"
            done = Checked(
                task=workspace.task,
                commit=commit,
                check=check_cmd,
                result=result,
                status=ran.status,
                output=ran.said(),
            )
            await asyncio.to_thread(self._keep_check, workspace.task, done)
            return result
        finally:
            await self.info.containers.remove(cname)
            self.info.slots.release()

    def fuse_child_commit(self, parent_logical_id: str, child_commit: str, child_label: str) -> tuple[str, str | None]:
        """Merge *child_commit* onto *parent_logical_id*'s slice worktree.

        Returns ``(new_head_sha, None)`` on clean merge/fast-forward, or
        ``(current_head_sha, error_message)`` if git refuses the merge.
        """
        parent_ws = self.directory.open(slice_workspace_id(parent_logical_id))
        tree = Git(Path(parent_ws.tree))
        if tree.holds(child_commit, "HEAD"):
            return tree.head(), None
        try:
            tree.merge(child_commit, f"Fuse {child_label} into {parent_logical_id}")
            return tree.head(), None
        except GitFailed as err:
            if tree.run("rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).returncode == 0:
                tree.run("merge", "--abort", check=False)
            return tree.head(), f"merge conflict fusing {child_label} ({child_commit[:10]}): {err}"


class SliceCoordinator(RoleActor[SliceCoordinatorConfig]):
    """Firebox plugin running ``Slice/coordinator`` with DAG scheduling, git fusion,
    container lifecycle middleware, and crash-safe resume."""

    needs = (Runtime, WorkshopInfo)
    provides = (SliceInfo,)

    def __init__(self, config: SliceCoordinatorConfig) -> None:
        super().__init__(config)
        self._locks: dict[str, asyncio.Lock] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    def _lock(self, logical_id: str) -> asyncio.Lock:
        lock = self._locks.get(logical_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[logical_id] = lock
        return lock

    async def mount(self, ctx: Context) -> None:
        info = ctx.get(WorkshopInfo)
        directory = Directory(info.directory)
        store = SliceStore(info.directory)
        self._bench = SliceBench(
            directory,
            store,
            info,
            max_depth=self.config.max_depth,
            max_children=self.config.max_children,
            max_slices=self.config.max_slices,
            max_repairs=self.config.max_repairs,
            merge_root_to_target=self.config.merge_root_to_target,
        )
        await super().mount(ctx)
        runtime = ctx.get(Runtime)
        protocol, role = runtime.role(self.config.role)
        ctx.provide(
            SliceInfo,
            SliceInfo(
                max_depth=self.config.max_depth,
                max_children=self.config.max_children,
                max_slices=self.config.max_slices,
                max_repairs=self.config.max_repairs,
                force_root_decompose=self.config.force_root_decompose,
                specify_root=self.config.specify_root,
                count_for_task=store.count_for_task,
            ),
        )
        ctx.on(Dispatching, lambda dispatching, next: self._on_dispatching(info, directory, dispatching, next))
        ctx.on(DispatchFinished, lambda finished: self._on_finished(runtime, protocol, role, finished))
        ctx.ready(lambda: self._schedule_bg(self._resume_all(runtime)))
        ctx.defer(self._cancel_bg)

    def actor(self, ctx: Context, protocol: Protocol, role: str) -> Actor:
        return self._bench

    def _schedule_bg(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _cancel_bg(self) -> None:
        for t in list(self._bg_tasks):
            t.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)

    async def _on_dispatching(
        self,
        info: WorkshopInfo,
        directory: Directory,
        dispatching: Dispatching,
        next: Next[Dispatching],
    ) -> Any:
        # Capture AssignSlice metadata right before coordinator handles Prepare so
        # accept_decompose / finish_leaf always have goal/checkCmd/contract.
        if dispatching.role == self.config.role:
            unavailable_in: dict[str, Any] = {}
            for tpl in dispatching.turn["templates"]:
                if tpl["message"] == "Unavailable":
                    unavailable_in = dict(tpl["in"])
                    break
            for tpl in dispatching.turn["templates"]:
                if tpl["message"] in ("Ready", "ReadyToSpecify"):
                    sid = tpl["keys"]["sliceId"]
                    self._bench.save_slice_meta(sid, {**unavailable_in, **dict(tpl["keys"]), **dict(tpl["in"])})
                    break
            return await next()

        if dispatching.role == self.config.worker:
            [sid] = {tpl["keys"]["sliceId"] for tpl in dispatching.turn["templates"]}
            ws_key = slice_workspace_id(sid)
            workspace = directory.open(ws_key)
            await asyncio.to_thread(Git(Path(workspace.tree)).reset)
            image, rules, extra_env, setup_cmds = info.container_spec(workspace.project)
            if info.contained and image is not None and info.containers is not None and info.slots is not None:
                cname = info.containers.name("slice", workspace.task)
                await info.slots.acquire()
                try:
                    await info.containers.start(
                        cname,
                        image,
                        Place(Path(workspace.tree), Path(workspace.repository)),
                        rules=rules,
                        extra_env=extra_env,
                        setup=setup_cmds,
                    )
                    return await next()
                finally:
                    await info.containers.remove(cname)
                    info.slots.release()
        return await next()

    def _on_finished(self, runtime: Runtime, protocol: Protocol, role: str, finished: DispatchFinished) -> None:
        result = finished.result
        if result["protocol"] != protocol.content_hash or result["role"] != role:
            return
        submitted = result["submitted"]
        if submitted is None or submitted["outcome"]["outcome"] != "accepted":
            return
        self._schedule_bg(self._handle_coordinator_event(runtime, result["keys"]))

    async def _resume_all(self, runtime: Runtime) -> None:
        for state in self._bench.store.all_states():
            if state.status in ("decomposed", "repairing"):
                await self._advance_tree(runtime, state.slice_id)

    async def _handle_coordinator_event(self, runtime: Runtime, keys: dict[str, Any]) -> None:
        rec = runtime.acting(self.config.role).record(keys)
        if rec is None:
            return
        sent = {m for cell in rec["cells"] for m in cell["messages"]}
        vals: dict[str, Any] = {k: v for cell in rec["cells"] for k, v in cell["values"].items()}
        sid: str = str(keys.get("sliceId") or vals["sliceId"])
        parent_id: str = vals.get("parentId", "")
        logical = base_slice_id(sid)

        # 0. Root (or slice) scope specification finished: open execution slice (round=0) with parentSpec.
        if "SliceSpecified" in sent and vals.get("outcome") == "specified":
            meta = self._bench._read_slice_meta(sid)
            exec_sid = exec_slice_id_from_spec(sid)
            self._submit_assign(
                runtime,
                slice_id=exec_sid,
                task_id=str(meta.get("taskId") or vals.get("taskId") or ""),
                project_id=str(meta.get("projectId") or ""),
                parent_id=str(meta.get("parentId") or vals.get("parentId") or ""),
                depth=int(meta.get("depth", vals.get("depth", 0))),
                round_num=0,
                base_commit=str(meta.get("baseCommit") or ""),
                goal=str(meta.get("goal") or ""),
                target_files=list(meta.get("targetFiles") or []),
                contract=str(meta.get("contract") or ""),
                prior_context=str(meta.get("priorContext") or ""),
                parent_spec=str(vals.get("spec") or ""),
            )
            return

        # 1. This slice just decomposed: launch all ready children.
        if "Decomposed" in sent and vals.get("outcome") == "decomposed":
            await self._advance_tree(runtime, logical)
            return

        # 2. This slice requested a surgical repair leaf: dispatch it now.
        if "SliceRepaired" in sent and vals.get("outcome") == "repairing":
            await self._dispatch_repair_leaf(runtime, logical, vals)
            return

        # 3. Terminal slice completion: if it belongs to a parent DAG (or is a repair leaf), notify parent.
        if any(m in sent for m in ("SliceDone", "SliceSealed", "SliceFailed", "DecomposeFailed", "Unavailable")) or (
            "SliceRepaired" in sent and vals.get("outcome") == "failed"
        ):
            if parent_id:
                await self._on_child_completed(runtime, parent_id, logical, sent, vals)

    async def _dispatch_repair_leaf(self, runtime: Runtime, parent_logical: str, vals: dict[str, Any]) -> None:
        async with self._lock(parent_logical):
            state = self._bench.store.get(parent_logical)
            if state is None or not state.pending_repair_id:
                return
            rep_id = state.pending_repair_id
            spec = parse_repair_spec(vals.get("repair") or {})
            self._submit_assign(
                runtime,
                slice_id=rep_id,
                task_id=state.task_id,
                project_id=state.project_id,
                parent_id=parent_logical,
                depth=self.config.max_depth,  # Force leaf execution on repair slices.
                round_num=0,
                base_commit=state.combined_commit,
                goal=spec.goal or f"Surgical repair for {parent_logical}: {spec.fix}",
                target_files=list(spec.target_files),
                contract=state.contract,
                prior_context=spec.fix,
                parent_spec=state.parent_spec,
            )

    async def _on_child_completed(
        self,
        runtime: Runtime,
        parent_logical: str,
        child_logical: str,
        sent: set[str],
        vals: dict[str, Any],
    ) -> None:
        async with self._lock(parent_logical):
            state = self._bench.store.get(parent_logical)
            if state is None:
                return

            outcome = vals.get("outcome", "failed")
            commit = str(vals.get("commit") or "")
            check = str(vals.get("check") or vals.get("combinedCheck") or "none")
            summary = str(vals.get("implSummary") or vals.get("sealSummary") or "")
            error = str(vals.get("failReason") or vals.get("decomposeError") or vals.get("unavailableReason") or "")

            # Case A: surgical repair leaf completed -> fuse, unblock dependent children if any, else open next reduce round.
            if state.pending_repair_id and child_logical == state.pending_repair_id:
                merge_err: str | None = None
                if commit:
                    new_head, merge_err = await asyncio.to_thread(
                        self._bench.fuse_child_commit, parent_logical, commit, child_logical
                    )
                    state.combined_commit = new_head
                    if merge_err:
                        state.merge_errors.append(merge_err)
                state.repair_history.append(
                    {
                        "repairId": child_logical,
                        "outcome": outcome,
                        "commit": commit,
                        "check": check,
                        "summary": summary,
                        "error": merge_err or error,
                    }
                )
                state.pending_repair_id = None

                # If the repair leaf succeeded cleanly and dependent DAG children were
                # previously blocked by a failed prerequisite, unblock them and resume the DAG!
                resumed_dag = False
                if outcome == "sealed" and not merge_err:
                    blocked = [c for c in state.children if c.status == "failed" and c.error == "blocked by failed dependency"]
                    if blocked:
                        for c in state.children:
                            if c.status == "failed" and c.error != "blocked by failed dependency":
                                c.status = "sealed"
                                c.commit = commit or c.commit
                                c.check = check
                                c.summary = (c.summary + f" [repaired by {child_logical}: {summary}]").strip()
                                c.error = ""
                        for c in blocked:
                            c.status = "pending"
                            c.error = ""
                        state.status = "decomposed"
                        self._bench.store.put(state)
                        resumed_dag = True

                if not resumed_dag:
                    parent_ws = self._bench.directory.get(slice_workspace_id(parent_logical))
                    if merge_err:
                        state.combined_check = "failed"
                    elif parent_ws is not None and not parent_ws.ended:
                        repo_cfg = self._bench.info.repositories.get(state.project_id)
                        tier: Literal["root", "internal_reduce"] = "root" if state.depth == 0 else "internal_reduce"
                        touched = await asyncio.to_thread(
                            self._bench.changed_files, parent_ws, state.base_commit, state.combined_commit
                        )
                        mech_cmd = resolve_mechanical_check(repo_cfg, tier=tier, changed_files=touched)
                        state.combined_check = await self._bench._run_check(parent_ws, state.combined_commit, mech_cmd)
                        if state.combined_check == "none":
                            if commit:
                                await asyncio.to_thread(
                                    self._bench.copy_check,
                                    slice_workspace_id(child_logical),
                                    commit,
                                    parent_ws.task,
                                    state.combined_commit,
                                )
                            state.combined_check = check if check != "none" else ("passed" if outcome == "sealed" else "failed")
                    else:
                        state.combined_check = check if check != "none" else ("passed" if outcome == "sealed" else "failed")
                    state.active_round += 1
                    state.status = "reducing"
                    self._bench.store.put(state)
                    self._submit_assign(
                        runtime,
                        slice_id=reduce_slice_id(parent_logical, state.active_round),
                        task_id=state.task_id,
                        project_id=state.project_id,
                        parent_id=state.parent_id,
                        depth=state.depth,
                        round_num=state.active_round,
                        base_commit=state.base_commit,
                        goal=state.goal,
                        target_files=list(state.target_files),
                        contract=state.contract,
                        prior_context=json.dumps(state.repair_history[-1]),
                        parent_spec=state.parent_spec,
                    )
                    return

            # Case B: regular DAG child completed -> record result, fuse commit (even partial work on failed check so reducer/repair sees it), advance DAG.
            if not (state.pending_repair_id is None and any(r.get("repairId") == child_logical for r in state.repair_history)):
                target = next((c for c in state.children if c.full_slice_id == child_logical), None)
                if target is None:
                    return
                target.status = "sealed" if outcome == "sealed" else "failed"
                target.commit = commit
                target.check = check
                target.summary = summary
                target.error = error
                if commit and child_logical not in state.merged_children:
                    new_head, merge_err = await asyncio.to_thread(
                        self._bench.fuse_child_commit, parent_logical, commit, child_logical
                    )
                    state.combined_commit = new_head
                    state.merged_children.append(child_logical)
                    if merge_err:
                        state.merge_errors.append(merge_err)
                self._bench.store.put(state)

        await self._advance_tree(runtime, parent_logical)

    async def _advance_tree(self, runtime: Runtime, parent_logical: str) -> None:
        async with self._lock(parent_logical):
            state = self._bench.store.get(parent_logical)
            if state is None or state.status not in ("decomposed",):
                return

            by_local = {c.local_id: c for c in state.children}
            # Mark any pending child whose dependency failed as failed (cannot run).
            changed = True
            while changed:
                changed = False
                for c in state.children:
                    if c.status == "pending" and any(by_local[d].status == "failed" for d in c.depends_on):
                        c.status = "failed"
                        c.error = "blocked by failed dependency"
                        changed = True

            # Dispatch pending children whose dependencies are all sealed (respecting max_parallel_slices).
            active_children = sum(1 for c in state.children if c.status == "dispatched")
            cap = self.config.max_parallel_slices
            for c in state.children:
                if cap > 0 and active_children >= cap:
                    break
                if c.status == "pending" and all(by_local[d].status == "sealed" for d in c.depends_on):
                    c.status = "dispatched"
                    active_children += 1
                    self._bench.store.put(state)
                    self._submit_assign(
                        runtime,
                        slice_id=c.full_slice_id,
                        task_id=state.task_id,
                        project_id=state.project_id,
                        parent_id=parent_logical,
                        depth=state.depth + 1,
                        round_num=0,
                        base_commit=state.combined_commit,
                        goal=c.goal,
                        target_files=list(c.target_files),
                        contract=c.contract or state.contract,
                        prior_context="",
                        parent_spec=state.parent_spec,
                    )

            # Check if every child has reached a terminal state (sealed or failed).
            if all(c.status in ("sealed", "failed") for c in state.children):
                parent_ws = self._bench.directory.get(slice_workspace_id(parent_logical))
                if state.merge_errors or any(c.status == "failed" for c in state.children):
                    state.combined_check = "failed"
                    if parent_ws is not None:
                        failed_child = next((c for c in reversed(state.children) if c.status == "failed" and c.commit), None)
                        if failed_child is not None:
                            await asyncio.to_thread(
                                self._bench.copy_check,
                                slice_workspace_id(failed_child.full_slice_id),
                                failed_child.commit,
                                parent_ws.task,
                                state.combined_commit,
                            )
                elif parent_ws is not None and not parent_ws.ended:
                    repo_cfg = self._bench.info.repositories.get(state.project_id)
                    tier_adv: Literal["root", "internal_reduce"] = "root" if state.depth == 0 else "internal_reduce"
                    touched = await asyncio.to_thread(
                        self._bench.changed_files, parent_ws, state.base_commit, state.combined_commit
                    )
                    mech_cmd = resolve_mechanical_check(repo_cfg, tier=tier_adv, changed_files=touched)
                    state.combined_check = await self._bench._run_check(parent_ws, state.combined_commit, mech_cmd)
                    if state.combined_check == "none":
                        checked_child = next((c for c in reversed(state.children) if c.commit and c.check != "none"), None)
                        if checked_child is not None:
                            await asyncio.to_thread(
                                self._bench.copy_check,
                                slice_workspace_id(checked_child.full_slice_id),
                                checked_child.commit,
                                parent_ws.task,
                                state.combined_commit,
                            )
                next_round = state.active_round + 1
                state.active_round = next_round
                state.status = "reducing"
                self._bench.store.put(state)
                self._submit_assign(
                    runtime,
                    slice_id=reduce_slice_id(parent_logical, next_round),
                    task_id=state.task_id,
                    project_id=state.project_id,
                    parent_id=state.parent_id,
                    depth=state.depth,
                    round_num=next_round,
                    base_commit=state.base_commit,
                    goal=state.goal,
                    target_files=list(state.target_files),
                    contract=state.contract,
                    prior_context=json.dumps(state.repair_history[-1]) if state.repair_history else "",
                    parent_spec=state.parent_spec,
                )

    def _submit_assign(
        self,
        runtime: Runtime,
        *,
        slice_id: str,
        task_id: str,
        project_id: str,
        parent_id: str,
        depth: int,
        round_num: int,
        base_commit: str,
        goal: str,
        target_files: list[str],
        contract: str,
        prior_context: str,
        parent_spec: str = "",
    ) -> bool:
        lead = runtime.acting(self.config.lead)
        if lead.record({"sliceId": slice_id}) is not None:
            return False
        opening = lead.opening()
        if opening is None:
            return False
        [tpl] = [t for t in opening["templates"] if t["message"] == "AssignSlice"]
        tx = Engine.fill(
            tpl,
            {
                "sliceId": slice_id,
                "taskId": task_id,
                "projectId": project_id,
                "parentId": parent_id,
                "depth": depth,
                "round": round_num,
                "baseCommit": base_commit,
                "goal": goal,
                "targetFiles": target_files,
                "contract": contract,
                "priorContext": prior_context,
                "parentSpec": parent_spec,
            },
        )
        submitted = lead.submit(tx, by="slice-coordinator")
        log.info("opened slice %s (depth=%d round=%d): %s", slice_id, depth, round_num, submitted["outcome"]["outcome"])
        return submitted["outcome"]["outcome"] == "accepted"


# -- LID depth & repair capability for Slice agents -----------------------------------


def _slice_turn_values(turn: dict[str, Any]) -> dict[str, Any]:
    record = turn.get("record") or {}
    return {k: v for cell in (record.get("cells") or []) for k, v in (cell.get("values") or {}).items()}


class SliceDepthCapability(AbstractCapability[Any]):
    """Guide ``Slice/specifier``, ``Slice/worker``, and ``Slice/reducer`` on recursion depth,
    repair bounds, sandbox toolchain, and phase-matched procedural skills (``SKILL.md``)."""

    def __init__(
        self,
        info: SliceInfo,
        *,
        catalog: SkillCatalog | None = None,
        role: str = "",
        workshop: WorkshopInfo | None = None,
    ) -> None:
        self.info = info
        self.catalog = catalog
        self.role = role
        self.workshop = workshop

    def _sandbox_notice(self, turn: dict[str, Any], vals: dict[str, Any]) -> str | None:
        if self.workshop is None:
            return None
        project = str(vals.get("projectId") or "")
        if not project:
            sid = str((turn.get("keys") or {}).get("sliceId") or vals.get("sliceId") or "")
            if sid:
                ws = Directory(self.workshop.directory).get(slice_workspace_id(base_slice_id(sid)))
                if ws is not None:
                    project = ws.project
        if not project:
            project = str(vals.get("taskId") or "")
        summary = self.workshop.sandbox_summary(project)
        return f"[SANDBOX ENVIRONMENT: {summary}]" if summary else None

    async def before_model_request(
        self,
        ctx: RunContext[Any],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        if not request_context.messages:
            return request_context
        deps = getattr(ctx, "deps", None)
        turn = getattr(deps, "turn", None)
        if not isinstance(turn, dict):
            return request_context
        vals = _slice_turn_values(turn)
        depth = vals.get("depth")
        round_num = vals.get("round")
        if not isinstance(depth, int) or not isinstance(round_num, int):
            return request_context

        templates = {t.get("message") for t in (turn.get("templates") or ()) if isinstance(t, dict)}
        is_decide = request_context.model_request_parameters.output_object is not None
        has_spec = bool(str(vals.get("parentSpec") or "").strip())

        # Enforce read-only root decomposer on EVERY work request (not only request 0).
        if "Decompose" in templates and depth == 0 and self.info.force_root_decompose and not is_decide:
            tools = list(request_context.model_request_parameters.function_tools)
            if has_spec and ctx.usage.requests >= 4:
                # Post-spec decomposition is pure partitioning: close tools after 4 quick verification steps.
                request_context = replace(
                    request_context,
                    model_request_parameters=_narrow_tools(request_context.model_request_parameters, []),
                )
                messages = list(request_context.messages)
                nudge = UserPromptPart(
                    content=(
                        "[DECOMPOSER BUDGET REACHED: `parentSpec` already covers the codebase details. "
                        "End `work` now with no tool call so you can emit `Decompose`.]"
                    )
                )
                last = messages[-1]
                if isinstance(last, ModelRequest):
                    messages[-1] = replace(last, parts=[*last.parts, nudge])
                else:
                    messages.append(ModelRequest(parts=[nudge]))
                return replace(request_context, messages=messages)
            ro = [td for td in tools if not td.name.endswith(("edit_file", "write_file", "run"))]
            if ro and len(ro) < len(tools):
                request_context = replace(
                    request_context,
                    model_request_parameters=_narrow_tools(request_context.model_request_parameters, ro),
                )

        if ctx.usage.requests != 0:
            return request_context

        notices: list[str] = []
        phase: str | None = None

        if "Specified" in templates:
            phase = "specify"
            if not is_decide:
                notices.append(
                    "[SCOPE SPECIFICATION (read-only): inspect the repository to pin down exact files, "
                    "symbols, edge cases, invariants, docs, and verification commands. Do NOT decompose into "
                    "slices — focus purely on writing a concrete, concise `spec` for downstream steps.]"
                )
        elif "Decompose" in templates:
            task_id = str(vals.get("taskId") or "")
            prof = self.workshop.task_profiles.get(task_id) if (self.workshop is not None and task_id) else None
            eff_max_depth = prof.max_depth if (prof is not None and isinstance(getattr(prof, "max_depth", None), int)) else self.info.max_depth
            eff_max_children = prof.max_children if (prof is not None and isinstance(getattr(prof, "max_children", None), int)) else self.info.max_children
            allocated = self.info.count_for_task(task_id) if (self.info.count_for_task is not None and task_id) else 1
            remaining_slices = max(0, self.info.max_slices - allocated)
            fanout_cap = min(eff_max_children, remaining_slices)
            circuit_tripped = remaining_slices < 2

            if depth >= eff_max_depth or circuit_tripped:
                phase = "leaf"
                why = (
                    f"max recursion depth ({eff_max_depth}) reached"
                    if depth >= eff_max_depth
                    else f"task slice circuit-breaker reached ({allocated}/{self.info.max_slices} slices allocated)"
                )
                notices.append(
                    f"[LEAF SLICE (depth {depth} of {eff_max_depth}): {why}. "
                    "Implement and verify this slice directly and choose `Implemented` — do NOT choose `Decompose`.]"
                )
            elif depth == 0 and self.info.force_root_decompose:
                phase = "root_decompose"
                if has_spec:
                    notices.append(
                        f"[ROOT DECOMPOSER (depth 0 of {eff_max_depth}): a concrete specification is ALREADY "
                        f"in your turn record under `parentSpec` (and will be passed automatically to every child slice "
                        f"and the reducer). Do NOT re-read the codebase from scratch — do at most 1–2 quick line checks "
                        f"if needed, then emit `Decompose` with a crisp, thin DAG of 2–{fanout_cap} child slices "
                        f"referencing `parentSpec`. Do NOT choose `Implemented`.]"
                    )
                else:
                    notices.append(
                        f"[ROOT DECOMPOSER (depth 0 of {eff_max_depth}): inspect the repo read-only, pin exact "
                        f"interface contracts, and choose `Decompose` with a clean DAG of 2–{fanout_cap} child slices — do NOT choose `Implemented`.]"
                    )
            elif not is_decide:
                phase = "recursive"
                notices.append(
                    f"[RECURSIVE SLICE (depth {depth} of {eff_max_depth}): if this slice fits cleanly in <=12 steps, "
                    "implement and verify it directly (`Implemented`). If it spans multiple files or concerns, choose "
                    f"`Decompose` with a small DAG of up to {fanout_cap} child slices.]"
                )
        elif "SealSlice" in templates:
            phase = "reduce"
            combined_check = str(vals.get("combinedCheck") or "none")
            if combined_check == "failed":
                notices.append(
                    "[AUTHORITATIVE CHECK FAILED: `combinedCheck` is 'failed'. `SealSlice` is mechanically "
                    "rejected on failed checks — choose `RepairSlice` if repair rounds remain, or `FailSlice` if blocked.]"
                )
            if round_num > self.info.max_repairs:
                notices.append(
                    f"[FINAL REDUCE ROUND ({round_num} of {self.info.max_repairs} repairs): no repair rounds remain. "
                    "Choose `SealSlice` only if checks passed, otherwise `FailSlice` — `RepairSlice` will fail.]"
                )
            elif not is_decide:
                left = max(0, self.info.max_repairs - round_num + 1)
                notices.append(
                    f"[REDUCE / LOCAL REVIEW (depth {depth}, round {round_num}, {left} repair round(s) available): "
                    "review the child summaries, combined commit diff, `parentSpec`, and check result. Choose `SealSlice` "
                    "to fuse upward (only when checks pass), `RepairSlice` for a surgical fix leaf, or `FailSlice` if infeasible.]"
                )
                if left == 1:
                    if combined_check == "passed":
                        notices.append(
                            "[LAST REPAIR ROUND WARNING: only 1 repair round remains and the authoritative check "
                            "ALREADY PASSED. Choose `SealSlice` unless a concrete contract defect exists — do NOT "
                            "risk turning a green tree red by requesting extra test polish or new speculative tests.]"
                        )
                    else:
                        notices.append(
                            "[LAST REPAIR ROUND WARNING: only 1 repair round remains. Scope `RepairSlice` strictly "
                            "to fixing the exact failing checks — do NOT bundle new speculative tests or refactors "
                            "into the final repair leaf.]"
                        )

        # Deterministically push sandbox toolchain & phase-matched skills on work request 0 (push, don't pull!).
        if not is_decide:
            sandbox_line = self._sandbox_notice(turn, vals)
            if sandbox_line:
                notices.append(sandbox_line)
            if phase and self.catalog is not None and self.role:
                for skill in self.catalog.pushed_for(self.role, phases=(phase,)):
                    notices.append(f"## Active Skill: {skill.name}\n\n{skill.body}")

        if not notices:
            return request_context
        messages = list(request_context.messages)
        last = messages[-1]
        if isinstance(last, ModelRequest):
            messages[-1] = replace(last, parts=[*last.parts, *(UserPromptPart(content=n) for n in notices)])
        else:
            messages.append(ModelRequest(parts=[UserPromptPart(content=n) for n in notices]))
        return replace(request_context, messages=messages)

    async def after_output_validate(
        self,
        ctx: RunContext[Any],
        *,
        output_context: Any,
        output: Any,
    ) -> Any:
        """Validate ``Decompose`` DAG bounds and ``SealSlice`` check status inside ``decide``
        so fixable mistakes trigger ``ModelRetry`` rather than terminal ``DecomposeFailed``."""
        if not isinstance(output, dict):
            return output
        deps = getattr(ctx, "deps", None)
        turn = getattr(deps, "turn", None)
        if not isinstance(turn, dict):
            return output
        vals = _slice_turn_values(turn)
        message = output.get("message")

        if message == "Decompose":
            depth = vals.get("depth")
            if isinstance(depth, int):
                task_id = str(vals.get("taskId") or "")
                slice_id = str((turn.get("keys") or {}).get("sliceId") or vals.get("sliceId") or "")
                prof = self.workshop.task_profiles.get(task_id) if (self.workshop is not None and task_id) else None
                eff_max_depth = prof.max_depth if (prof is not None and isinstance(getattr(prof, "max_depth", None), int)) else self.info.max_depth
                eff_max_children = prof.max_children if (prof is not None and isinstance(getattr(prof, "max_children", None), int)) else self.info.max_children
                allocated = self.info.count_for_task(task_id) if (self.info.count_for_task is not None and task_id) else 1
                remaining = max(0, self.info.max_slices - allocated)
                fanout_cap = min(eff_max_children, remaining)
                dag = (output.get("out") or {}).get("dag")
                try:
                    parse_and_validate_dag(
                        dag,
                        depth=depth,
                        max_depth=eff_max_depth,
                        existing_slices=allocated,
                        max_slices=self.info.max_slices,
                        max_children=eff_max_children,
                        parent_id=slice_id,
                        task_id=task_id,
                    )
                except DagValidationError as err:
                    hint = (
                        "Emit `Implemented` instead of `Decompose`."
                        if depth >= eff_max_depth or remaining < 1
                        else f"Adjust your DAG to at most {fanout_cap} acyclic child slice(s) and try again."
                    )
                    raise ModelRetry(f"Invalid Decompose DAG: {err}. {hint}") from None
        elif message == "SealSlice":
            if str(vals.get("combinedCheck") or "none") == "failed":
                raise ModelRetry(
                    "Cannot emit `SealSlice` while `combinedCheck` is 'failed'. "
                    "Choose `RepairSlice` if repair rounds remain, otherwise `FailSlice`."
                )

        return output


# -- Offline deterministic fallback actors (for tinderbox.yml & tests) ----------------


def slice_specifier(turn: Turn) -> Any:
    """Offline fallback for ``Slice/specifier``: immediately emits ``Specified``."""
    tpl = next((t for t in turn["templates"] if t["message"] == "Specified"), None)
    if tpl is None:
        return None
    return Engine.fill(tpl, {"spec": f"Spec for {tpl['keys']['sliceId']}: {tpl['in']['goal']}"})


def slice_worker(turn: Turn) -> Any:
    """Offline fallback for ``Slice/worker``: immediately emits ``Implemented``."""
    tpl = next((t for t in turn["templates"] if t["message"] == "Implemented"), None)
    if tpl is None:
        return None
    return Engine.fill(tpl, {"implSummary": f"Implemented slice {tpl['keys']['sliceId']}: {tpl['in']['goal']}"})


def slice_reducer(turn: Turn) -> Any:
    """Offline fallback for ``Slice/reducer``: seals when check != failed, else fails."""
    by = {t["message"]: t for t in turn["templates"]}
    if "SealSlice" not in by:
        return None
    if by["SealSlice"]["in"].get("combinedCheck") == "failed" and "FailSlice" in by:
        return Engine.fill(by["FailSlice"], {"failReason": "combined check failed"})
    return Engine.fill(by["SealSlice"], {"sealSummary": f"Sealed slice {by['SealSlice']['keys']['sliceId']}"})
