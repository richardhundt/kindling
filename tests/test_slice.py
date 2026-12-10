"""Unit and real-git end-to-end tests for the recursive ``Slice`` protocol."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from charter.engine import Engine
from firebox import Entry, Kernel, plugins
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestContext, ModelRequestParameters
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import RunUsage
from tinderbox.knowledge import Ontology
from tinderbox.log import SqliteLog
from tinderbox.runtime import Runtime
from tinderbox.service import KnowledgeService

from kindling.slice import (
    DagValidationError,
    SliceDepthCapability,
    SliceInfo,
    parse_and_validate_dag,
    resolve_mechanical_check,
    root_slice_id,
    spec_slice_id,
)
from kindling.workspace import Directory, Git, slice_workspace_id

APP = Path(__file__).resolve().parent.parent


# -- Unit tests: DAG validation & depth capability -----------------------------------


def test_parse_and_validate_dag_checks_cycles_bounds_and_ids() -> None:
    good = json.dumps(
        [
            {"id": "core", "goal": "Write core", "targetFiles": ["a.py"]},
            {"id": "tests", "goal": "Write tests", "targetFiles": ["t.py"], "dependsOn": ["core"]},
        ]
    )
    specs = parse_and_validate_dag(good, depth=0, max_depth=2, existing_slices=1, max_slices=8)
    assert [s.id for s in specs] == ["core", "tests"]
    assert specs[1].depends_on == ["core"]

    # Wrapped {"slices": [...]} form also accepted.
    wrapped = json.dumps({"slices": [{"id": "only", "goal": "One step"}]})
    assert len(parse_and_validate_dag(wrapped, depth=0, max_depth=1, existing_slices=1, max_slices=4)) == 1

    # Depth exceeded.
    with pytest.raises(DagValidationError, match="max_depth"):
        parse_and_validate_dag(good, depth=2, max_depth=2, existing_slices=1, max_slices=8)

    # Per-node max_children exceeded.
    with pytest.raises(DagValidationError, match="max_children"):
        parse_and_validate_dag(good, depth=0, max_depth=2, existing_slices=1, max_slices=20, max_children=1)

    # Slice circuit-breaker exceeded.
    with pytest.raises(DagValidationError, match="max_slices"):
        parse_and_validate_dag(good, depth=0, max_depth=2, existing_slices=7, max_slices=8)

    # Cycle rejected.
    cyclic = json.dumps(
        [
            {"id": "a", "goal": "A", "dependsOn": ["b"]},
            {"id": "b", "goal": "B", "dependsOn": ["a"]},
        ]
    )
    with pytest.raises(DagValidationError, match="cycle"):
        parse_and_validate_dag(cyclic, depth=0, max_depth=2, existing_slices=1, max_slices=8)

    # Unknown dependency rejected.
    unknown_dep = json.dumps([{"id": "a", "goal": "A", "dependsOn": ["ghost"]}])
    with pytest.raises(DagValidationError, match="unknown sibling"):
        parse_and_validate_dag(unknown_dep, depth=0, max_depth=2, existing_slices=1, max_slices=8)

    # Coordinator-reserved handles ('spec', 'r1', 'fix1') and punctuation are
    # remapped cleanly rather than crashing Decompose with DagValidationError.
    reserved = [
        {"id": "spec", "goal": "Update docs/specification.md", "dependsOn": []},
        {"id": "r1", "goal": "Core logic", "dependsOn": ["spec"]},
        {"id": "docs/spec.md", "goal": "Follow-up", "dependsOn": ["r1"]},
    ]
    remapped = parse_and_validate_dag(reserved, depth=0, max_depth=2, existing_slices=1, max_slices=8)
    assert [s.id for s in remapped] == ["c-spec", "c-r1", "docs-spec-md"]
    assert remapped[1].depends_on == ["c-spec"]
    assert remapped[2].depends_on == ["c-r1"]
    assert spec_slice_id("T-1.s0") == "T-1.s0.__spec"

    # Dotted task/parent-prefixed IDs are normalized cleanly across both id and dependsOn.
    dotted = [
        {"id": "fb-apply.s1", "goal": "Core", "dependsOn": []},
        {"id": "fb-apply.s0.tests", "goal": "Tests", "dependsOn": ["fb-apply.s1"]},
        {"id": "sub.docs", "goal": "Docs", "dependsOn": ["fb-apply.s1"]},
    ]
    norm = parse_and_validate_dag(
        dotted,
        depth=0,
        max_depth=2,
        existing_slices=1,
        max_slices=8,
        parent_id="fb-apply.s0",
        task_id="fb-apply",
    )
    assert [s.id for s in norm] == ["s1", "tests", "sub-docs"]
    assert norm[1].depends_on == ["s1"]
    assert norm[2].depends_on == ["s1"]


@pytest.mark.asyncio
async def test_slice_depth_capability_guides_worker_and_reducer() -> None:
    def _req(structured: bool = False) -> ModelRequestContext:
        return ModelRequestContext(
            model=SimpleNamespace(),  # type: ignore[arg-type]
            messages=[ModelRequest(parts=[UserPromptPart(content="Work now")])],
            model_settings=None,
            model_request_parameters=ModelRequestParameters(
                function_tools=[
                    ToolDefinition(name="shell_read_file"),
                    ToolDefinition(name="shell_grep_files"),
                    ToolDefinition(name="shell_edit_file"),
                    ToolDefinition(name="shell_write_file"),
                    ToolDefinition(name="shell_run"),
                ],
                output_object=SimpleNamespace() if structured else None,
            ),
        )

    def _texts(req: ModelRequestContext) -> list[str]:
        return [
            p.content
            for m in req.messages
            if isinstance(m, ModelRequest)
            for p in m.parts
            if isinstance(p, UserPromptPart) and isinstance(p.content, str)
        ]

    def _ctx(
        depth: int,
        round_num: int,
        templates: list[str],
        task_id: str = "T-1",
        requests: int = 0,
        parent_spec: str = "",
    ) -> Any:
        turn = {
            "record": {"cells": [{"values": {"depth": depth, "round": round_num, "taskId": task_id, "parentSpec": parent_spec}}]},
            "templates": [{"message": m} for m in templates],
        }
        return SimpleNamespace(usage=RunUsage(requests=requests), deps=SimpleNamespace(turn=turn))

    # Up-front DAG mode (max_depth=1, force_root_decompose=True): read-only tools only at root on EVERY request!
    upfront = SliceDepthCapability(SliceInfo(max_depth=1, max_children=4, max_slices=20, max_repairs=2, force_root_decompose=True))
    root_work = await upfront.before_model_request(_ctx(0, 0, ["Implemented", "Decompose"]), _req())
    assert any("ROOT DECOMPOSER" in t for t in _texts(root_work))
    assert {td.name for td in root_work.model_request_parameters.function_tools} == {"shell_read_file", "shell_grep_files"}
    root_work_step5 = await upfront.before_model_request(_ctx(0, 0, ["Implemented", "Decompose"], requests=5), _req())
    assert {td.name for td in root_work_step5.model_request_parameters.function_tools} == {"shell_read_file", "shell_grep_files"}
    assert _texts(root_work_step5) == ["Work now"]
    leaf_decide = await upfront.before_model_request(_ctx(1, 0, ["Implemented", "Decompose"]), _req(structured=True))
    assert any("LEAF SLICE" in t and "do NOT choose `Decompose`" in t for t in _texts(leaf_decide))

    # Dynamic recursive mode (max_depth=2, force_root_decompose=False).
    dyn = SliceDepthCapability(
        SliceInfo(
            max_depth=2,
            max_children=5,
            max_slices=10,
            max_repairs=1,
            force_root_decompose=False,
            count_for_task=lambda tid: 9 if tid == "T-FULL" else 3,
        )
    )
    mid_work = await dyn.before_model_request(_ctx(1, 0, ["Implemented", "Decompose"], task_id="T-OK"), _req())
    assert any("RECURSIVE SLICE (depth 1 of 2)" in t for t in _texts(mid_work))
    # Circuit breaker tripped (9/10 allocated -> remaining=1 < 2): gracefully degrades to LEAF SLICE!
    cb_work = await dyn.before_model_request(_ctx(1, 0, ["Implemented", "Decompose"], task_id="T-FULL"), _req())
    assert any("LEAF SLICE" in t and "circuit-breaker reached (9/10" in t for t in _texts(cb_work))
    # Reducer past max_repairs gets final-round directive.
    red_final = await dyn.before_model_request(_ctx(0, 2, ["SealSlice", "RepairSlice", "FailSlice"]), _req(structured=True))
    assert any("FINAL REDUCE ROUND" in t for t in _texts(red_final))

    # Deterministic phase-push of skills from harness/skills!
    from kindling.skills import SkillCatalog

    catalog = SkillCatalog.load(APP / "harness" / "skills")
    worker_cap = SliceDepthCapability(
        SliceInfo(max_depth=1, max_children=4, max_slices=20, max_repairs=2, force_root_decompose=True),
        catalog=catalog,
        role="Slice/worker",
    )
    root_pushed = _texts(await worker_cap.before_model_request(_ctx(0, 0, ["Implemented", "Decompose"]), _req()))
    assert any("## Active Skill: decompose-dag" in t for t in root_pushed)
    assert not any("## Active Skill: implement-and-verify" in t for t in root_pushed)

    leaf_pushed = _texts(await worker_cap.before_model_request(_ctx(1, 0, ["Implemented", "Decompose"]), _req()))
    assert any("## Active Skill: implement-and-verify" in t for t in leaf_pushed)
    assert not any("## Active Skill: decompose-dag" in t for t in leaf_pushed)

    reducer_cap = SliceDepthCapability(
        SliceInfo(max_depth=1, max_children=4, max_slices=20, max_repairs=2, force_root_decompose=True),
        catalog=catalog,
        role="Slice/reducer",
    )
    red_pushed = _texts(await reducer_cap.before_model_request(_ctx(0, 1, ["SealSlice", "RepairSlice", "FailSlice"]), _req()))
    assert any("## Active Skill: reduce-and-review" in t for t in red_pushed)

    # Specifier phase pushes `specify-slice` skill; post-spec root decomposer closes tools at request >= 4!
    spec_cap = SliceDepthCapability(
        SliceInfo(max_depth=2, max_children=5, max_slices=20, max_repairs=2, force_root_decompose=True),
        catalog=catalog,
        role="Slice/specifier",
    )
    spec_pushed = _texts(await spec_cap.before_model_request(_ctx(0, -1, ["Specified"]), _req()))
    assert any("## Active Skill: specify-slice" in t for t in spec_pushed)
    assert any("SCOPE SPECIFICATION" in t for t in spec_pushed)

    post_spec_0 = await worker_cap.before_model_request(
        _ctx(0, 0, ["Implemented", "Decompose"], parent_spec="## Scope\nEdit foo.py"), _req()
    )
    assert any("ALREADY" in t and "parentSpec" in t for t in _texts(post_spec_0))
    post_spec_4 = await worker_cap.before_model_request(
        _ctx(0, 0, ["Implemented", "Decompose"], requests=4, parent_spec="## Scope\nEdit foo.py"), _req()
    )
    assert list(post_spec_4.model_request_parameters.function_tools) == []
    assert any("DECOMPOSER BUDGET REACHED" in t for t in _texts(post_spec_4))


# -- End-to-end real-git integration helpers -----------------------------------------


def _init_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    git = Git(path)
    git.run("init", "-b", "main")
    git.run("config", "user.email", "test@kindling.local")
    git.run("config", "user.name", "Kindling Test")
    (path / "README.md").write_text("root\n", encoding="utf-8")
    git.run("add", "README.md")
    git.run("commit", "-m", "initial")
    return git.head()


async def _setup_slice_kb(kb_dir: Path) -> None:
    ontology = Ontology.model_validate(yaml.safe_load((APP / "ontology.yml").read_text(encoding="utf-8")))
    work_proto = json.loads((APP / "protocols" / "work.protocol.json").read_text(encoding="utf-8"))
    slice_proto = json.loads((APP / "protocols" / "slice.protocol.json").read_text(encoding="utf-8"))
    with KnowledgeService.create(kb_dir, ontology) as service:
        await service.administration.load(work_proto)
        await service.administration.load(slice_proto)


async def _wait_log(log_path: Path, predicate, *, timeout: float = 15.0) -> list[dict[str, Any]]:
    async with asyncio.timeout(timeout):
        while True:
            with SqliteLog.open(log_path) as store:
                entries = [kept.value for kept in store.read(0, 10000)]
            if predicate(entries):
                return entries
            await asyncio.sleep(0.05)


def _sent_matching(rows: list[dict[str, Any]], *, slice_id: str | None = None, messages: set[str] | None = None) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for r in rows:
        if r.get("form") != "host.entry/1" or r.get("kind") != "sent":
            continue
        m = r["message"]
        if slice_id is not None and (m.get("keys") or {}).get("sliceId") != slice_id:
            continue
        if messages is not None and m.get("message") not in messages:
            continue
        found.append(m)
    return found


def _build_kernel(
    tmp_path: Path,
    repo: Path,
    *,
    max_depth: int,
    max_slices: int = 12,
    max_repairs: int = 2,
    force_root_decompose: bool = False,
) -> Kernel:
    work_proto = str((APP / "protocols" / "work.protocol.json").resolve())
    slice_proto = str((APP / "protocols" / "slice.protocol.json").resolve())
    entries = [
        Entry(id="log", name="sqlite-log", config={"file": "data/work.log"}),
        Entry(id="state", name="sqlite-state", config={"file": "data/work.state"}),
        Entry(id="knowledge", name="knowledge-server", config={"directory": "data/kb"}),
        Entry(id="runtime", name="runtime", config={"protocols": [work_proto, slice_proto]}),
        Entry(id="rest", name="rest", config={"title": "Slice Test"}),
        Entry(
            id="workshop",
            name="kindling.workshop:Workshop",
            config={
                "role": "Work/workshop",
                "directory": "data/workspaces",
                "repositories": {"demo": {"path": str(repo), "branch": "main"}},
                "passes": 1,
                "containers": 2,
            },
        ),
        Entry(
            id="slice-coordinator",
            name="kindling.slice:SliceCoordinator",
            config={
                "role": "Slice/coordinator",
                "max_depth": max_depth,
                "max_slices": max_slices,
                "max_repairs": max_repairs,
                "force_root_decompose": force_root_decompose,
                "merge_root_to_target": True,
            },
        ),
    ]
    return Kernel(plugins(entries), root=tmp_path)


def _assign_root(runtime: Runtime, task_id: str, base_commit: str, goal: str, *, specify: bool = False) -> None:
    lead = runtime.acting("Slice/lead")
    opening = lead.opening()
    assert opening is not None
    [tpl] = [t for t in opening["templates"] if t["message"] == "AssignSlice"]
    root_id = root_slice_id(task_id)
    tx = Engine.fill(
        tpl,
        {
            "sliceId": spec_slice_id(root_id) if specify else root_id,
            "taskId": task_id,
            "projectId": "demo",
            "parentId": "",
            "depth": 0,
            "round": -1 if specify else 0,
            "baseCommit": base_commit,
            "goal": goal,
            "targetFiles": [],
            "contract": "",
            "priorContext": "",
            "parentSpec": "",
        },
    )
    assert lead.submit(tx, by="tester")["outcome"]["outcome"] == "accepted"


# -- End-to-end scenarios ------------------------------------------------------------


async def test_slice_upfront_dag_parallel_siblings_and_dependent_fusion(tmp_path: Path) -> None:
    """max_depth=1 up-front DAG: root decomposes into parallel siblings [a, b]
    plus dependent [c] (dependsOn=[a, b]). Verifies c sees both a.txt and b.txt
    on disk, all three fuse cleanly, and reducer seals onto main."""
    repo = tmp_path / "repo"
    base = _init_repo(repo)
    data = tmp_path / "data"
    data.mkdir()
    await _setup_slice_kb(data / "kb")
    workspaces = data / "workspaces"
    seen_in_c: list[bool] = []

    def worker(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        sid: str = by["Implemented"]["keys"]["sliceId"]
        tree = Path(Directory(workspaces).open(slice_workspace_id(sid)).tree)
        if sid == "T-DAG.s0":
            dag = [
                {"id": "a", "goal": "Write a.txt", "targetFiles": ["a.txt"], "contract": "", "dependsOn": []},
                {"id": "b", "goal": "Write b.txt", "targetFiles": ["b.txt"], "contract": "", "dependsOn": []},
                {"id": "c", "goal": "Write c.txt using a and b", "targetFiles": ["c.txt"], "contract": "", "dependsOn": ["a", "b"]},
            ]
            return Engine.fill(by["Decompose"], {"dag": dag})
        if sid.endswith(".a"):
            (tree / "a.txt").write_text("from-a\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "wrote a.txt"})
        if sid.endswith(".b"):
            (tree / "b.txt").write_text("from-b\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "wrote b.txt"})
        if sid.endswith(".c"):
            seen_in_c.append((tree / "a.txt").exists() and (tree / "b.txt").exists())
            combined = (tree / "a.txt").read_text(encoding="utf-8").strip() + "+" + (tree / "b.txt").read_text(encoding="utf-8").strip()
            (tree / "c.txt").write_text(combined + "\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "wrote c.txt combining a and b"})
        raise AssertionError(f"unexpected slice {sid}")

    def reducer(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        return Engine.fill(by["SealSlice"], {"sealSummary": "All 3 DAG slices verified and sealed."})

    kernel = _build_kernel(tmp_path, repo, max_depth=1, force_root_decompose=True)
    await kernel.start(strict=True)
    try:
        runtime = kernel.get(Runtime)
        with runtime.assign("Slice/worker", worker), runtime.assign("Slice/reducer", reducer):
            _assign_root(runtime, "T-DAG", base, "Build a, b, then c")
            await _wait_log(
                data / "work.log",
                lambda rows: bool(_sent_matching(rows, slice_id="T-DAG.s0.r1", messages={"SliceSealed"})),
            )
    finally:
        await kernel.stop()

    assert seen_in_c == [True]
    assert (repo / "a.txt").read_text(encoding="utf-8") == "from-a\n"
    assert (repo / "b.txt").read_text(encoding="utf-8") == "from-b\n"
    assert (repo / "c.txt").read_text(encoding="utf-8") == "from-a+from-b\n"


async def test_slice_dynamic_recursive_depth_2_fanout_and_reduce(tmp_path: Path) -> None:
    """max_depth=2 dynamic recursion: root fans out [sub, doc] (doc dependsOn sub),
    and child `sub` (depth 1) recursively fans out [p1, p2] (depth 2 leaves),
    reduces locally, and returns its fused sub-tree upward before `doc` runs."""
    repo = tmp_path / "repo"
    base = _init_repo(repo)
    data = tmp_path / "data"
    data.mkdir()
    await _setup_slice_kb(data / "kb")
    workspaces = data / "workspaces"
    reduced_ids: list[str] = []

    def worker(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        sid: str = by["Implemented"]["keys"]["sliceId"]
        tree = Path(Directory(workspaces).open(slice_workspace_id(sid)).tree)
        if sid == "T-REC.s0":
            return Engine.fill(
                by["Decompose"],
                {
                    "dag": [
                        {"id": "sub", "goal": "Complex subsystem", "targetFiles": ["p1.txt", "p2.txt"], "contract": "", "dependsOn": []},
                        {"id": "doc", "goal": "Document subsystem", "targetFiles": ["doc.txt"], "contract": "", "dependsOn": ["sub"]},
                    ]
                },
            )
        if sid == "T-REC.s0.sub":
            return Engine.fill(
                by["Decompose"],
                {
                    "dag": [
                        {"id": "p1", "goal": "Write p1", "targetFiles": ["p1.txt"], "contract": "", "dependsOn": []},
                        {"id": "p2", "goal": "Write p2", "targetFiles": ["p2.txt"], "contract": "", "dependsOn": []},
                    ]
                },
            )
        if sid == "T-REC.s0.sub.p1":
            (tree / "p1.txt").write_text("part-1\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "wrote p1"})
        if sid == "T-REC.s0.sub.p2":
            (tree / "p2.txt").write_text("part-2\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "wrote p2"})
        if sid == "T-REC.s0.doc":
            assert (tree / "p1.txt").exists() and (tree / "p2.txt").exists()
            (tree / "doc.txt").write_text("docs-for-p1-and-p2\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "wrote doc"})
        raise AssertionError(f"unexpected slice {sid}")

    def reducer(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        sid = by["SealSlice"]["keys"]["sliceId"]
        reduced_ids.append(sid)
        return Engine.fill(by["SealSlice"], {"sealSummary": f"Locally reduced and sealed {sid}"})

    kernel = _build_kernel(tmp_path, repo, max_depth=2)
    await kernel.start(strict=True)
    try:
        runtime = kernel.get(Runtime)
        with runtime.assign("Slice/worker", worker), runtime.assign("Slice/reducer", reducer):
            _assign_root(runtime, "T-REC", base, "Build recursive subsystem and docs")
            await _wait_log(
                data / "work.log",
                lambda rows: bool(_sent_matching(rows, slice_id="T-REC.s0.r1", messages={"SliceSealed"})),
            )
    finally:
        await kernel.stop()

    assert reduced_ids == ["T-REC.s0.sub.r1", "T-REC.s0.r1"]
    assert (repo / "p1.txt").read_text(encoding="utf-8") == "part-1\n"
    assert (repo / "p2.txt").read_text(encoding="utf-8") == "part-2\n"
    assert (repo / "doc.txt").read_text(encoding="utf-8") == "docs-for-p1-and-p2\n"


async def test_slice_reducer_repair_loop_fixes_seam_and_seals_on_round_2(tmp_path: Path) -> None:
    """Reducer on round 1 catches a broken child artifact, issues RepairSlice,
    coordinator runs surgical leaf T-REP.s0.fix1 and opens fresh reduce round 2,
    which verifies the fix and seals onto main."""
    repo = tmp_path / "repo"
    base = _init_repo(repo)
    data = tmp_path / "data"
    data.mkdir()
    await _setup_slice_kb(data / "kb")
    workspaces = data / "workspaces"

    def worker(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        sid: str = by["Implemented"]["keys"]["sliceId"]
        tree = Path(Directory(workspaces).open(slice_workspace_id(sid)).tree)
        if sid == "T-REP.s0":
            return Engine.fill(
                by["Decompose"],
                {"dag": [{"id": "impl", "goal": "Write status.txt", "targetFiles": ["status.txt"], "contract": "", "dependsOn": []}]},
            )
        if sid == "T-REP.s0.impl":
            (tree / "status.txt").write_text("broken\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "wrote initial status.txt"})
        if sid == "T-REP.s0.fix1":
            assert (tree / "status.txt").read_text(encoding="utf-8") == "broken\n"
            (tree / "status.txt").write_text("fixed\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "repaired status.txt -> fixed"})
        raise AssertionError(f"unexpected slice {sid}")

    def reducer(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        given = by["SealSlice"]["in"]
        sid: str = by["SealSlice"]["keys"]["sliceId"]
        commit: str = given["combinedCommit"]
        content = Git(repo).out("show", f"{commit}:status.txt").strip()
        if content != "fixed":
            return Engine.fill(
                by["RepairSlice"],
                {"repair": {"goal": "Fix status.txt", "fix": "Change broken to fixed", "targetFiles": ["status.txt"]}},
            )
        return Engine.fill(by["SealSlice"], {"sealSummary": f"Verified fixed status.txt in {sid}"})

    kernel = _build_kernel(tmp_path, repo, max_depth=1, max_repairs=2)
    await kernel.start(strict=True)
    try:
        runtime = kernel.get(Runtime)
        with runtime.assign("Slice/worker", worker), runtime.assign("Slice/reducer", reducer):
            _assign_root(runtime, "T-REP", base, "Ensure status.txt says fixed")
            rows = await _wait_log(
                data / "work.log",
                lambda r: bool(_sent_matching(r, slice_id="T-REP.s0.r2", messages={"SliceSealed"})),
            )
    finally:
        await kernel.stop()

    assert bool(_sent_matching(rows, slice_id="T-REP.s0.r1", messages={"SliceRepaired"}))
    assert bool(_sent_matching(rows, slice_id="T-REP.s0.fix1", messages={"SliceDone"}))
    assert (repo / "status.txt").read_text(encoding="utf-8") == "fixed\n"


async def test_slice_repair_budget_exhaustion_ends_failed(tmp_path: Path) -> None:
    """With max_repairs=0, RepairSlice on round 1 immediately emits
    SliceRepaired(outcome='failed') and cleans up the slice worktree."""
    repo = tmp_path / "repo"
    base = _init_repo(repo)
    data = tmp_path / "data"
    data.mkdir()
    await _setup_slice_kb(data / "kb")
    workspaces = data / "workspaces"

    def worker(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        sid: str = by["Implemented"]["keys"]["sliceId"]
        tree = Path(Directory(workspaces).open(slice_workspace_id(sid)).tree)
        if sid == "T-EXH.s0":
            return Engine.fill(
                by["Decompose"],
                {"dag": [{"id": "only", "goal": "Write x.txt", "targetFiles": ["x.txt"], "contract": "", "dependsOn": []}]},
            )
        (tree / "x.txt").write_text("bad\n", encoding="utf-8")
        return Engine.fill(by["Implemented"], {"implSummary": "wrote x.txt"})

    def reducer(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        return Engine.fill(by["RepairSlice"], {"repair": {"goal": "Fix x", "fix": "still broken", "targetFiles": ["x.txt"]}})

    kernel = _build_kernel(tmp_path, repo, max_depth=1, max_repairs=0)
    await kernel.start(strict=True)
    try:
        runtime = kernel.get(Runtime)
        with runtime.assign("Slice/worker", worker), runtime.assign("Slice/reducer", reducer):
            _assign_root(runtime, "T-EXH", base, "Exhaust repair budget")
            rows = await _wait_log(
                data / "work.log",
                lambda r: any(
                    (m.get("out") or {}).get("outcome") == "failed"
                    for m in _sent_matching(r, slice_id="T-EXH.s0.r1", messages={"SliceRepaired"})
                ),
            )
    finally:
        await kernel.stop()

    assert not (workspaces / "trees" / "slice-T-EXH.s0").exists()
    assert not _sent_matching(rows, slice_id="T-EXH.s0.fix1", messages={"AssignSlice"})


async def test_slice_repair_preserves_partial_commit_and_unblocks_dependents(tmp_path: Path) -> None:
    """When child `core` writes partial work and fails, its commit is still fused
    so `fix1` patches on top of it; once `fix1` seals, dependent child `tests`
    unblocks, runs on top of the repaired code, and round 2 seals the full tree."""
    repo = tmp_path / "repo"
    base = _init_repo(repo)
    data = tmp_path / "data"
    data.mkdir()
    await _setup_slice_kb(data / "kb")
    workspaces = data / "workspaces"
    saw_partial_in_fix: list[bool] = []
    ran_tests: list[bool] = []

    def worker(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        sid: str = by["Implemented"]["keys"]["sliceId"]
        tree = Path(Directory(workspaces).open(slice_workspace_id(sid)).tree)
        if sid == "T-UNB.s0":
            return Engine.fill(
                by["Decompose"],
                {
                    "dag": [
                        {"id": "core", "goal": "Write core.py", "targetFiles": ["core.py"], "contract": "", "dependsOn": []},
                        {"id": "tests", "goal": "Write test_core.py", "targetFiles": ["test_core.py"], "contract": "", "dependsOn": ["core"]},
                    ]
                },
            )
        if sid == "T-UNB.s0.core":
            # Write partial file and simulate failing leaf by decomposing past max_depth?
            # Even cleaner: write partial file, implement cleanly, and let reducer fail/repair —
            # or simulate failed check by writing partial work in core and failing via DecomposeFailed
            # wait: use core as a depth-1 node that decomposes into bad_leaf which fails via FailSlice,
            # OR simply have core write partial work + return Implemented, then reducer sees bug on r1?
            # Wait: here we want `tests` to be blocked when `core` fails! So have `core` decompose into
            # `sub` which commits partial core.py and fails in `core.r1` -> `core` fails -> `tests` blocked!
            (tree / "core.py").write_text("VALUE = 'partial'\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "wrote partial core.py"})
        if sid == "T-UNB.s0.fix1":
            saw_partial_in_fix.append((tree / "core.py").read_text(encoding="utf-8") == "VALUE = 'partial'\n")
            (tree / "core.py").write_text("VALUE = 'fixed'\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "fixed core.py"})
        if sid == "T-UNB.s0.tests":
            assert (tree / "core.py").read_text(encoding="utf-8") == "VALUE = 'fixed'\n"
            ran_tests.append(True)
            (tree / "test_core.py").write_text("assert True\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "wrote test_core.py"})
        raise AssertionError(f"unexpected slice {sid}")

    # Force `core` to fail its leaf check via a tiny subclass of SliceBench._run_check isn't needed:
    # configure a real failing checkCmd on `core` ONLY when Docker is available, or monkeypatch _run_check!
    def reducer(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        sid: str = by["SealSlice"]["keys"]["sliceId"]
        if sid == "T-UNB.s0.r1":
            return Engine.fill(
                by["RepairSlice"],
                {"repair": {"goal": "Fix core.py", "fix": "Set VALUE='fixed'", "targetFiles": ["core.py"]}},
            )
        return Engine.fill(by["SealSlice"], {"sealSummary": "All repaired and tested"})

    kernel = _build_kernel(tmp_path, repo, max_depth=1, max_repairs=2)
    await kernel.start(strict=True)
    try:
        # Simulate `core` leaf failing its check while `fix1` and `tests` pass.
        from kindling.slice import SliceCoordinator

        coord = kernel._plugins["slice-coordinator"] if hasattr(kernel, "_plugins") else None
        # Patch bench._run_check via finding the mounted SliceCoordinator plugin.
        bench = None
        for plugin in getattr(kernel, "plugins", {}).values():
            if isinstance(plugin, SliceCoordinator):
                bench = plugin._bench
                break
        assert bench is not None

        async def _fake_check(ws, commit, cmd):
            return "failed" if ws.task.endswith("T-UNB.s0.core") else "passed"

        bench._run_check = _fake_check  # type: ignore[method-assign]

        runtime = kernel.get(Runtime)
        with runtime.assign("Slice/worker", worker), runtime.assign("Slice/reducer", reducer):
            _assign_root(runtime, "T-UNB", base, "Core then tests with mid-DAG repair")
            await _wait_log(
                data / "work.log",
                lambda r: bool(_sent_matching(r, slice_id="T-UNB.s0.r2", messages={"SliceSealed"})),
            )
    finally:
        await kernel.stop()

    assert saw_partial_in_fix == [True]
    assert ran_tests == [True]
    assert (repo / "core.py").read_text(encoding="utf-8") == "VALUE = 'fixed'\n"
    assert (repo / "test_core.py").read_text(encoding="utf-8") == "assert True\n"


@pytest.mark.asyncio
async def test_slice_persisted_check_readable_by_review_check(tmp_path: Path) -> None:
    """``SliceBench._keep_check`` and ``copy_check`` persist ``Checked`` JSON in
    the exact location ``Review.check`` reads for ``Slice/reducer``."""
    from fastmcp import Client
    from kindling.review import server as review_server
    from kindling.slice import SliceBench, SliceStore
    from kindling.workshop import Checked, Repository, WorkshopInfo

    repo = tmp_path / "repo"
    base = _init_repo(repo)
    directory = Directory(tmp_path / "workspaces")
    info = WorkshopInfo(
        directory=directory.root,
        docker="docker",
        repositories={"demo": Repository(path=str(repo), branch="main")},
        root=tmp_path,
    )
    bench = SliceBench(directory, SliceStore(directory.root), info)
    child_ws = bench.make_workspace("T-CHK.s0.core", "demo", base)
    parent_ws = bench.make_workspace("T-CHK.s0", "demo", base)
    (Path(child_ws.tree) / "a.py").write_text("x = 1\n", encoding="utf-8")
    child_sha = bench._commit_tree(child_ws, "child commit")
    bench._keep_check(
        child_ws.task,
        Checked(task=child_ws.task, commit=child_sha, check="pytest -q", result="failed", status=1, output="exit status 1\nAssertionError: boom"),
    )
    fused_sha, err = bench.fuse_child_commit("T-CHK.s0", child_sha, "T-CHK.s0.core")
    assert err is None
    bench.copy_check(child_ws.task, child_sha, parent_ws.task, fused_sha)

    meta = {"tinderbox": {"protocol": "Slice", "role": "reducer", "keys": {"sliceId": "T-CHK.s0.r1"}}}
    async with Client(review_server(directory)) as client:
        res = await client.call_tool("check", {"commit": fused_sha}, meta=meta)
    text = "".join(getattr(b, "text", "") for b in res.content)
    assert "command: pytest -q" in text
    assert "result: failed" in text
    assert "AssertionError: boom" in text


async def test_slice_specify_then_decompose_threads_parent_spec_to_children_and_reducer(tmp_path: Path) -> None:
    """Root starts in specify phase (round=-1, T-SPEC.s0.__spec), emits Specified(spec),
    coordinator automatically opens T-SPEC.s0 (round=0, parentSpec=spec) and threads
    parentSpec down to every DAG child and into Slice/reducer."""
    repo = tmp_path / "repo"
    base = _init_repo(repo)
    data = tmp_path / "data"
    data.mkdir()
    await _setup_slice_kb(data / "kb")
    workspaces = data / "workspaces"
    seen_specs: dict[str, str] = {}

    def specifier(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        sid = by["Specified"]["keys"]["sliceId"]
        assert sid == "T-SPEC.s0.__spec"
        # Specifier worktree exists and holds repo files read-only.
        tree = Path(Directory(workspaces).open(slice_workspace_id(sid)).tree)
        assert (tree / "README.md").exists()
        return Engine.fill(by["Specified"], {"spec": "PINNED SPEC: create hello.txt with 'world'"})

    def worker(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        sid: str = by["Implemented"]["keys"]["sliceId"]
        rec_vals = {k: v for cell in turn["record"]["cells"] for k, v in cell["values"].items()}
        seen_specs[sid] = rec_vals.get("parentSpec", "")
        tree = Path(Directory(workspaces).open(slice_workspace_id(sid)).tree)
        if sid == "T-SPEC.s0":
            return Engine.fill(
                by["Decompose"],
                {
                    "dag": [
                        {
                            "id": "impl",
                            "goal": "Implement hello.txt",
                            "targetFiles": ["hello.txt"],
                            "contract": "Follow parentSpec",
                            "dependsOn": [],
                        }
                    ]
                },
            )
        if sid == "T-SPEC.s0.impl":
            (tree / "hello.txt").write_text("world\n", encoding="utf-8")
            return Engine.fill(by["Implemented"], {"implSummary": "wrote hello.txt"})
        raise AssertionError(f"unexpected slice {sid}")

    def reducer(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        sid = by["SealSlice"]["keys"]["sliceId"]
        rec_vals = {k: v for cell in turn["record"]["cells"] for k, v in cell["values"].items()}
        seen_specs[sid] = rec_vals.get("parentSpec", "")
        return Engine.fill(by["SealSlice"], {"sealSummary": "Verified against parentSpec"})

    kernel = _build_kernel(tmp_path, repo, max_depth=2, force_root_decompose=True)
    await kernel.start(strict=True)
    try:
        runtime = kernel.get(Runtime)
        with (
            runtime.assign("Slice/specifier", specifier),
            runtime.assign("Slice/worker", worker),
            runtime.assign("Slice/reducer", reducer),
        ):
            _assign_root(runtime, "T-SPEC", base, "Add hello.txt", specify=True)
            rows = await _wait_log(
                data / "work.log",
                lambda r: bool(_sent_matching(r, slice_id="T-SPEC.s0.r1", messages={"SliceSealed"})),
            )
    finally:
        await kernel.stop()

    assert bool(_sent_matching(rows, slice_id="T-SPEC.s0.__spec", messages={"SliceSpecified"}))
    assert not (workspaces / "trees" / "slice-T-SPEC.s0.__spec").exists()
    assert seen_specs == {
        "T-SPEC.s0": "PINNED SPEC: create hello.txt with 'world'",
        "T-SPEC.s0.impl": "PINNED SPEC: create hello.txt with 'world'",
        "T-SPEC.s0.r1": "PINNED SPEC: create hello.txt with 'world'",
    }
    assert (repo / "hello.txt").read_text(encoding="utf-8") == "world\n"


def test_resolve_mechanical_check_and_polyglot_sandbox_summary(tmp_path: Path) -> None:
    """Operator-configured 3-tier mechanical checks (root / internal_reduce / leaf)
    and polyglot Repository container specs + sandbox summaries work cleanly."""
    from kindling.workshop import Repository, WorkshopInfo

    py_repo = Repository(
        path="py",
        image="kindling-python:3.13",
        check="python -m pytest -q",
        fast_check="python -m compileall -q src",
        scoped_check="python -m pytest -q {test_files}",
        tools=["pytest", "ruff"],
        env={"PYTHONDONTWRITEBYTECODE": "1"},
        memory="2g",
        processes=512,
        setup=["true"],
    )
    assert resolve_mechanical_check(py_repo, tier="root") == "python -m pytest -q"
    assert resolve_mechanical_check(py_repo, tier="leaf") == "python -m compileall -q src"
    assert (
        resolve_mechanical_check(py_repo, tier="internal_reduce", changed_files=["src/a.py", "tests/test_a.py"])
        == "python -m pytest -q tests/test_a.py"
    )
    # No test files touched -> falls back to fast_check instead of empty pytest invocation.
    assert (
        resolve_mechanical_check(py_repo, tier="internal_reduce", changed_files=["src/a.py", "README.md"])
        == "python -m compileall -q src"
    )
    assert resolve_mechanical_check(None, tier="root") is None

    info = WorkshopInfo(
        directory=tmp_path,
        docker="docker",
        repositories={"py": py_repo},
        default_image="kindling-python:3.13",
        image_tools={"kindling-python:3.13": ["python3", "pytest", "pyright"]},
    )
    image, rules, extra_env, setup = info.container_spec("py")
    assert image == "kindling-python:3.13"
    assert rules is not None and rules.memory == "2g" and rules.processes == 512
    assert extra_env == {"PYTHONDONTWRITEBYTECODE": "1"}
    assert setup == ("true",)
    summary = info.sandbox_summary("py")
    assert summary is not None
    assert "image=kindling-python:3.13" in summary
    assert "tools=python3, pytest, pyright, ruff" in summary
    assert "repo_check=python -m pytest -q" in summary


@pytest.mark.asyncio
async def test_seal_slice_mechanically_refused_when_combined_check_failed(tmp_path: Path) -> None:
    """``SliceBench.seal_reduced`` never seals or merges when ``combinedCheck == 'failed'``,
    and ``SliceDepthCapability`` warns ``Slice/reducer`` on both work and decide."""
    from kindling.slice import SliceBench, SliceStore
    from kindling.workshop import Repository, WorkshopInfo

    repo = tmp_path / "repo"
    base = _init_repo(repo)
    directory = Directory(tmp_path / "workspaces")
    info = WorkshopInfo(
        directory=directory.root,
        docker="docker",
        repositories={"demo": Repository(path=str(repo), branch="main")},
        root=tmp_path,
    )
    bench = SliceBench(directory, SliceStore(directory.root), info, merge_root_to_target=True)
    ws = bench.make_workspace("T-BAD.s0", "demo", base)
    (Path(ws.tree) / "broken.txt").write_text("bad\n", encoding="utf-8")
    commit = bench._commit_tree(ws, "broken commit")

    # Build a real SliceSealed template with combinedCheck='failed'
    tpl: Any = {
        "protocol": "p",
        "message": "SliceSealed",
        "keys": {"sliceId": "T-BAD.s0.r1"},
        "in": {
            "taskId": "T-BAD",
            "parentId": "",
            "depth": 0,
            "combinedCommit": commit,
            "combinedCheck": "failed",
            "sealSummary": "tried to seal anyway",
        },
        "supply": ["commit", "outcome"],
    }
    tx = bench.seal_reduced(tpl)
    assert tx["out"]["outcome"] == "failed"
    assert not (repo / "broken.txt").exists()

    # SliceDepthCapability warns on combinedCheck == 'failed'
    cap = SliceDepthCapability(SliceInfo(max_depth=2, max_children=5, max_slices=20, max_repairs=2, force_root_decompose=True))
    turn = {
        "record": {"cells": [{"values": {"depth": 0, "round": 1, "taskId": "T-BAD", "combinedCheck": "failed"}}]},
        "templates": [{"message": "SealSlice"}, {"message": "RepairSlice"}, {"message": "FailSlice"}],
    }
    ctx: Any = SimpleNamespace(usage=RunUsage(requests=0), deps=SimpleNamespace(turn=turn))
    req = ModelRequestContext(
        model=SimpleNamespace(),  # type: ignore[arg-type]
        messages=[ModelRequest(parts=[UserPromptPart(content="Decide now")])],
        model_settings=None,
        model_request_parameters=ModelRequestParameters(output_object=SimpleNamespace()),
    )
    out = await cap.before_model_request(ctx, req)
    texts = [p.content for m in out.messages if isinstance(m, ModelRequest) for p in m.parts if isinstance(p, UserPromptPart) and isinstance(p.content, str)]
    assert any("AUTHORITATIVE CHECK FAILED" in t for t in texts)


def test_scoped_check_skips_non_test_fixtures_under_tests_dir(tmp_path: Path) -> None:
    """``resolve_mechanical_check`` must never pass JSON/fixture/conftest files under ``tests/`` to pytest."""
    from kindling.sandbox import python_entry_points_setup
    from kindling.workshop import Repository

    repo = Repository(
        path=str(tmp_path),
        branch="main",
        check="python -m pytest -q",
        scoped_check="python -m pytest -q {test_files}",
        fast_check="python -m compileall -q src",
    )
    # Only JSON vectors + conftest changed -> falls back to fast_check, never runs pytest on JSON!
    assert (
        resolve_mechanical_check(
            repo,
            tier="internal_reduce",
            changed_files=["tests/wire/vectors/charter_refusals.json", "tests/conftest.py", "src/app.py"],
        )
        == "python -m compileall -q src"
    )
    # Mix of JSON vectors and real Python test -> only the real .py test file is passed.
    assert (
        resolve_mechanical_check(
            repo,
            tier="internal_reduce",
            changed_files=["tests/wire/vectors/charter_refusals.json", "tests/wire/test_decimal_digits.py"],
        )
        == "python -m pytest -q tests/wire/test_decimal_digits.py"
    )

    # python_entry_points_setup activates only when pyproject.toml declares [project.entry-points].
    (tmp_path / "src").mkdir()
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
    env0, setup0 = python_entry_points_setup(tmp_path)
    assert env0 == {} and setup0 == ()

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo-pkg"\nversion = "0.2.0"\n[project.entry-points."firebox.plugins"]\nfoo = "demo:Foo"\n',
        encoding="utf-8",
    )
    env1, setup1 = python_entry_points_setup(tmp_path)
    assert env1["PYTHONPATH"] == "src:/tmp/.kindling-pymeta"
    assert len(setup1) == 1
    assert "/tmp/.kindling-pymeta" in setup1[0]


@pytest.mark.asyncio
async def test_slice_depth_capability_retries_invalid_decompose_and_failed_seal() -> None:
    """``after_output_validate`` raises ``ModelRetry`` on over-budget ``Decompose`` DAGs
    and ``SealSlice`` attempts when ``combinedCheck == 'failed'``."""
    from pydantic_ai import ModelRetry

    cap = SliceDepthCapability(SliceInfo(max_depth=2, max_children=2, max_slices=10, max_repairs=2, force_root_decompose=False))

    # Over-budget Decompose (3 children > max_children=2) -> ModelRetry instead of terminal DecomposeFailed
    dec_turn = {
        "keys": {"sliceId": "T-1.s0.tests"},
        "record": {"cells": [{"values": {"depth": 1, "round": 0, "taskId": "T-1"}}]},
        "templates": [{"message": "Decompose"}, {"message": "Implemented"}],
    }
    dec_ctx: Any = SimpleNamespace(usage=RunUsage(requests=0), deps=SimpleNamespace(turn=dec_turn))
    bad_out = {
        "message": "Decompose",
        "out": {
            "dag": [
                {"id": "a", "goal": "A", "targetFiles": [], "contract": "", "dependsOn": []},
                {"id": "b", "goal": "B", "targetFiles": [], "contract": "", "dependsOn": []},
                {"id": "c", "goal": "C", "targetFiles": [], "contract": "", "dependsOn": []},
            ]
        },
    }
    with pytest.raises(ModelRetry, match="max_children=2"):
        await cap.after_output_validate(dec_ctx, output_context=None, output=bad_out)

    # Valid Decompose passes cleanly
    good_out = {
        "message": "Decompose",
        "out": {
            "dag": [
                {"id": "a", "goal": "A", "targetFiles": [], "contract": "", "dependsOn": []},
                {"id": "b", "goal": "B", "targetFiles": [], "contract": "", "dependsOn": ["a"]},
            ]
        },
    }
    assert await cap.after_output_validate(dec_ctx, output_context=None, output=good_out) is good_out

    # SealSlice while combinedCheck == 'failed' -> ModelRetry
    red_turn = {
        "keys": {"sliceId": "T-1.s0.r1"},
        "record": {"cells": [{"values": {"depth": 0, "round": 1, "taskId": "T-1", "combinedCheck": "failed"}}]},
        "templates": [{"message": "SealSlice"}, {"message": "RepairSlice"}, {"message": "FailSlice"}],
    }
    red_ctx: Any = SimpleNamespace(usage=RunUsage(requests=0), deps=SimpleNamespace(turn=red_turn))
    with pytest.raises(ModelRetry, match="combinedCheck"):
        await cap.after_output_validate(red_ctx, output_context=None, output={"message": "SealSlice", "out": {"sealSummary": "ok"}})

