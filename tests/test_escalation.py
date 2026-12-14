"""Unit and end-to-end tests for Fractal Pull (`Delegate` -> parallel `scout` + `builder`
children -> `ChildDone` -> resumed parent with enactment memory -> `Patch` -> `Sealed` -> `Take`
-> `Merged`), plus pass-boundary Goldfish memory reset across `Return`."""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from typing import Any

import pytest
import yaml
from charter.engine import Engine
from charter.protocol import load
from firebox import Entry, Kernel, plugins
from tinderbox.actors.memory import MemoryStore
from tinderbox.knowledge import Ontology
from tinderbox.runtime import Runtime
from tinderbox.service import KnowledgeService

from kindling.roles import RoleCard, RoleDirectory
from kindling.workspace import Git, parse_pass_id, parse_round_id, pass_id, round_pass_id

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _make_repo(path: Path) -> Git:
    path.mkdir(parents=True, exist_ok=True)
    git = Git(path)
    git.run("init", "-b", "main")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    git.commit("initial")
    return git


def test_round_pass_id_helpers() -> None:
    assert round_pass_id("T-1", 1, 0) == "T-1.p1"
    assert round_pass_id("T-1", 1, 2) == "T-1.p1.r2"
    assert parse_round_id("T-1.p1") == ("T-1", 1, 0)
    assert parse_round_id("T-1.p1.r2") == ("T-1", 1, 2)
    assert parse_round_id("T-1.r0c1.p1") == ("T-1.r0c1", 1, 0)
    assert parse_pass_id("T-1.p2.r3") == ("T-1", 2)


def test_work_protocol_has_clean_four_role_fractal_pull_shape() -> None:
    doc = json.loads((ROOT / "protocols" / "work.protocol.json").read_text(encoding="utf-8"))
    proto = load(doc)
    assert sorted(r.name for r in proto.roles) == ["lead", "reviewer", "worker", "workshop"]
    msg_names = {m.name for m in proto.messages}
    assert {"Assign", "Ready", "Delegate", "Delegated", "Patch", "Checkpoint", "Sealed", "ChildDone", "Take", "Return", "Drop", "Merged"} <= msg_names
    assert not ({"Specified", "Mapped", "Critiqued", "Approved", "NeedsRevision", "Explore"} & msg_names)


def test_role_directory_renders_peer_catalogue() -> None:
    doc = json.loads((ROOT / "protocols" / "work.protocol.json").read_text(encoding="utf-8"))
    proto = load(doc)
    directory = RoleDirectory()
    directory.register(
        "Work/worker",
        RoleCard(summary="Reality-grounded builder with optional fractal pull", when_to_message="Build or delegate", read_only=False),
    )
    directory.register(
        "Work/workshop",
        RoleCard(summary="Workspace, git, and delegation service", when_to_message="Receives Patch, Delegate, or Checkpoint", read_only=False),
    )
    templates = [{"message": "Delegate"}, {"message": "Patch"}]
    text = directory.render_peers(proto, "worker", templates)  # type: ignore[arg-type]
    assert "Work/workshop" in text
    assert "Work/worker" not in text


@pytest.mark.asyncio
async def test_fractal_pull_delegate_spawns_scout_and_builder_children_and_resumes_parent(tmp_path: Path) -> None:
    """End-to-end in-band fractal pull:
    1. Root builder (`T-1.p1`) writes WIP file `parent.txt`, then emits `Delegate` requesting
       1 read-only `scout` child and 1 mutating `builder` child.
    2. Workshop commits `Delegate WIP`, spawns both children in parallel (`T-1.r0c1` & `T-1.r0c2`).
       Child `builder` branches from parent's WIP commit (so it sees `parent.txt`!), writes
       `child_slice.txt`, emits `Patch` -> Workshop emits `ChildDone` (never touching `main` or
       triggering `reviewer`!).
    3. When both children complete, Workshop opens resumed round `T-1.p1.r1` with formatted
       `Delegated Results` in `priorFix` (including child branch & commit SHA + scout findings).
    4. Root builder resumes with `parent.txt` still on disk, cherry-picks the child's commit,
       emits `Patch` -> `Sealed` -> `reviewer` `Take` -> `Merged` into `main`!
    """
    repo_dir = tmp_path / "repo"
    git = _make_repo(repo_dir)

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    kb_dir = data_dir / "kb"
    work_proto = ROOT / "protocols" / "work.protocol.json"
    work_proto_json = json.loads(work_proto.read_text(encoding="utf-8"))
    ontology = Ontology.model_validate(yaml.safe_load((ROOT / "ontology.yml").read_text(encoding="utf-8")))
    with KnowledgeService.create(kb_dir, ontology) as service:
        await service.administration.load(work_proto_json)

    port = _free_port()
    entries = [
        Entry(id="log", name="sqlite-log", config={"file": "data/work.log"}),
        Entry(id="state", name="sqlite-state", config={"file": "data/work.state"}),
        Entry(id="knowledge", name="knowledge-server", config={"directory": "data/kb"}),
        Entry(id="runtime", name="runtime", config={"protocols": [str(work_proto)], "sessions_dir": "data/sessions"}),
        Entry(id="rest", name="rest", config={"title": "Fractal Test"}),
        Entry(id="turns", name="runtime-routes"),
        Entry(id="webserver", name="webserver", config={"host": "127.0.0.1", "port": port}),
        Entry(
            id="workshop",
            name="kindling.workshop:Workshop",
            config={
                "role": "Work/workshop",
                "directory": "data/workspaces",
                "repositories": {"demo": {"path": str(repo_dir), "branch": "main"}},
                "passes": 3,
                "containers": 2,
            },
        ),
    ]

    events: list[str] = []
    reviewer_seen: list[str] = []

    def worker_fn(turn: dict[str, Any]) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        tpl = by["Patch"]
        pid = tpl["keys"]["passId"]
        task = tpl["in"]["taskId"]
        prior_fix = tpl["in"]["priorFix"]
        tree = data_dir / "workspaces" / "trees" / task

        if pid == "T-1.p1":
            events.append("parent:round0")
            (tree / "parent.txt").write_text("from parent wip\n", encoding="utf-8")
            delegations = json.dumps(
                [
                    {"mode": "scout", "title": "Locate greeting", "brief": "Check README.md"},
                    {"mode": "builder", "title": "Add helper module", "brief": "Write child_slice.txt"},
                ]
            )
            return Engine.fill(by["Delegate"], {"delegations": delegations})

        if task == "T-1.r0c1":
            events.append("child:scout")
            assert "[READ-ONLY SCOUT:" in tpl["in"]["brief"]
            assert (tree / "parent.txt").read_text(encoding="utf-8") == "from parent wip\n"
            return Engine.fill(tpl, {"patch": "README.md:1 contains 'hello'"})

        if task == "T-1.r0c2":
            events.append("child:builder")
            assert (tree / "parent.txt").read_text(encoding="utf-8") == "from parent wip\n"
            (tree / "child_slice.txt").write_text("built by child\n", encoding="utf-8")
            return Engine.fill(tpl, {"patch": "Added child_slice.txt"})

        if pid == "T-1.p1.r1":
            events.append("parent:round1")
            assert "## Delegated Results (Round 1)" in prior_fix
            assert "README.md:1 contains 'hello'" in prior_fix
            assert "Added child_slice.txt" in prior_fix
            assert (tree / "parent.txt").read_text(encoding="utf-8") == "from parent wip\n"
            # Cherry-pick child builder's branch commit into parent's worktree!
            Git(tree).run("cherry-pick", "kindling/T-1.r0c2")
            return Engine.fill(tpl, {"patch": "Integrated child_slice.txt alongside parent.txt"})

        raise AssertionError(f"Unexpected worker turn: {pid}")

    def reviewer_fn(turn: dict[str, Any]) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        take = by["Take"]
        reviewer_seen.append(take["keys"]["passId"])
        return Engine.fill(take, {"taken": take["in"]["commit"]})

    kernel = Kernel(plugins(entries), root=tmp_path)
    await kernel.start(strict=True)
    try:
        runtime = kernel.get(Runtime)
        with runtime.assign("Work/worker", worker_fn), runtime.assign("Work/reviewer", reviewer_fn):
            lead = runtime.acting("Work/lead")
            opening = lead.opening()
            assert opening is not None
            tx = Engine.fill(
                opening["templates"][0],
                {
                    "passId": pass_id("T-1", 1),
                    "taskId": "T-1",
                    "projectId": "demo",
                    "title": "Fractal demo",
                    "brief": "Build parent + child cleanly",
                    "assignedBy": "olga",
                    "attempt": 1,
                    "priorCommit": "",
                    "priorFix": "",
                },
            )
            assert lead.submit(tx, by="olga")["outcome"]["outcome"] == "accepted"

            for _ in range(100):
                rec = lead.record({"passId": "T-1.p1.r1"})
                if rec is not None and any("Merged" in c["messages"] for c in rec["cells"]):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError(f"T-1.p1.r1 did not reach Merged; events={events}")

        # Reviewer audited ONLY the root task's final sealed commit, never internal children!
        assert reviewer_seen == ["T-1.p1.r1"]
        assert set(events) == {"parent:round0", "child:scout", "child:builder", "parent:round1"}
        # Both parent WIP and cherry-picked child file landed cleanly on main!
        assert (repo_dir / "parent.txt").read_text(encoding="utf-8") == "from parent wip\n"
        assert (repo_dir / "child_slice.txt").read_text(encoding="utf-8") == "built by child\n"
    finally:
        await kernel.stop()


@pytest.mark.asyncio
async def test_return_flushes_worker_enactment_memory_for_fresh_goldfish_pass2(tmp_path: Path) -> None:
    """Verify Workshop flushes MemoryStore for `Work/worker` across `Return -> Pass 2`
    so Pass 2 starts as a fresh Goldfish while intra-pass `Delegate` rounds keep history."""
    repo_dir = tmp_path / "repo"
    _make_repo(repo_dir)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    kb_dir = data_dir / "kb"
    work_proto = ROOT / "protocols" / "work.protocol.json"
    work_proto_json = json.loads(work_proto.read_text(encoding="utf-8"))
    ontology = Ontology.model_validate(yaml.safe_load((ROOT / "ontology.yml").read_text(encoding="utf-8")))
    with KnowledgeService.create(kb_dir, ontology) as service:
        await service.administration.load(work_proto_json)

    port = _free_port()
    entries = [
        Entry(id="log", name="sqlite-log", config={"file": "data/work.log"}),
        Entry(id="state", name="sqlite-state", config={"file": "data/work.state"}),
        Entry(id="knowledge", name="knowledge-server", config={"directory": "data/kb"}),
        Entry(id="runtime", name="runtime", config={"protocols": [str(work_proto)], "sessions_dir": "data/sessions"}),
        Entry(id="rest", name="rest", config={"title": "Goldfish Reset Test"}),
        Entry(id="turns", name="runtime-routes"),
        Entry(id="webserver", name="webserver", config={"host": "127.0.0.1", "port": port}),
        Entry(
            id="workshop",
            name="kindling.workshop:Workshop",
            config={
                "role": "Work/workshop",
                "directory": "data/workspaces",
                "repositories": {"demo": {"path": str(repo_dir), "branch": "main"}},
                "passes": 2,
                "containers": 1,
            },
        ),
    ]

    kernel = Kernel(plugins(entries), root=tmp_path)
    await kernel.start(strict=True)
    try:
        runtime = kernel.get(Runtime)
        mem = kernel.get(MemoryStore)
        proto_hash = load(work_proto_json).content_hash
        session_key = MemoryStore.session_key(proto_hash, "worker", "T-2")
        # Simulate saved Pass 1 conversation history in MemoryStore.
        mem.save(session_key, [{"kind": "request", "parts": []}])
        assert mem.load(session_key) != []

        p2_mem_at_start: list[int] = []

        def worker_fn(turn: dict[str, Any]) -> Any:
            by = {t["message"]: t for t in turn["templates"]}
            tpl = by["Patch"]
            if tpl["keys"]["passId"] == "T-2.p2":
                p2_mem_at_start.append(len(mem.load(session_key)))
            return Engine.fill(tpl, {"patch": f"patch {tpl['keys']['passId']}"})

        def reviewer_fn(turn: dict[str, Any]) -> Any:
            by = {t["message"]: t for t in turn["templates"]}
            if by["Take"]["keys"]["passId"] == "T-2.p1":
                return Engine.fill(by["Return"], {"fix": "Fix edge case"})
            return Engine.fill(by["Take"], {"taken": by["Take"]["in"]["commit"]})

        with runtime.assign("Work/worker", worker_fn), runtime.assign("Work/reviewer", reviewer_fn):
            lead = runtime.acting("Work/lead")
            opening = lead.opening()
            assert opening is not None
            tx = Engine.fill(
                opening["templates"][0],
                {
                    "passId": pass_id("T-2", 1),
                    "taskId": "T-2",
                    "projectId": "demo",
                    "title": "Reset test",
                    "brief": "Test flush",
                    "assignedBy": "olga",
                    "attempt": 1,
                    "priorCommit": "",
                    "priorFix": "",
                },
            )
            assert lead.submit(tx, by="olga")["outcome"]["outcome"] == "accepted"
            for _ in range(100):
                rec = lead.record({"passId": "T-2.p2"})
                if rec is not None and any("Merged" in c["messages"] for c in rec["cells"]):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("T-2.p2 did not reach Merged")

        assert p2_mem_at_start == [0], f"Expected Pass 2 MemoryStore to be flushed to [], got {p2_mem_at_start}"
    finally:
        await kernel.stop()


@pytest.mark.asyncio
async def test_worker_agent_invokes_send_delegate_mid_work_and_resumes_history(tmp_path: Path) -> None:
    """Verify `AgentActor(..., message_tools=['Delegate'], memory='elephant', session_field='taskId')`
    exposes `send_Delegate` mid-work, skips Phase 2 `decide` on yield, runs a child scout via
    Workshop, and restores the parent builder's conversation history on resumed round `p1.r1`."""
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, UserPromptPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel
    from pydantic_ai.usage import UsageLimits
    from tinderbox.actors import AgentActor, Prompts

    repo_dir = tmp_path / "repo"
    _make_repo(repo_dir)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    kb_dir = data_dir / "kb"
    work_proto = ROOT / "protocols" / "work.protocol.json"
    work_proto_json = json.loads(work_proto.read_text(encoding="utf-8"))
    proto = load(work_proto_json)
    ontology = Ontology.model_validate(yaml.safe_load((ROOT / "ontology.yml").read_text(encoding="utf-8")))
    with KnowledgeService.create(kb_dir, ontology) as service:
        await service.administration.load(work_proto_json)

    port = _free_port()
    entries = [
        Entry(id="log", name="sqlite-log", config={"file": "data/work.log"}),
        Entry(id="state", name="sqlite-state", config={"file": "data/work.state"}),
        Entry(id="knowledge", name="knowledge-server", config={"directory": "data/kb"}),
        Entry(id="runtime", name="runtime", config={"protocols": [str(work_proto)], "sessions_dir": "data/sessions"}),
        Entry(id="rest", name="rest", config={"title": "MessageTools Test"}),
        Entry(id="turns", name="runtime-routes"),
        Entry(id="webserver", name="webserver", config={"host": "127.0.0.1", "port": port}),
        Entry(
            id="workshop",
            name="kindling.workshop:Workshop",
            config={
                "role": "Work/workshop",
                "directory": "data/workspaces",
                "repositories": {"demo": {"path": str(repo_dir), "branch": "main"}},
                "passes": 2,
                "containers": 1,
            },
        ),
    ]

    resumed_saw_prior_call: list[bool] = []
    seen_output_tools: list[list[str]] = []

    def fake_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen_output_tools.append([t.name for t in info.output_tools])
        flat = "\n".join(
            p.content
            for m in messages
            for p in m.parts
            if isinstance(p, (UserPromptPart, TextPart)) and isinstance(p.content, str)
        )
        # Child scout turn: finish with plain text -> decide Patch
        if "[READ-ONLY SCOUT:" in flat:
            if not info.output_tools:
                return ModelResponse(parts=[TextPart(content=json.dumps({"decision": {"message": "Patch", "out": {"patch": "SCOUT_FACT_42"}}}))])
            return ModelResponse(parts=[TextPart(content="Scout complete.")])
        # Parent Round 1 (resumed after Delegated Results!)
        if "## Delegated Results (Round 1)" in flat:
            has_prior_delegate_call = any(
                isinstance(p, ToolCallPart) and p.tool_name == "send_Delegate"
                for m in messages
                if isinstance(m, ModelResponse)
                for p in m.parts
            )
            resumed_saw_prior_call.append(has_prior_delegate_call)
            if not info.output_tools:
                return ModelResponse(parts=[TextPart(content=json.dumps({"decision": {"message": "Patch", "out": {"patch": "Used SCOUT_FACT_42"}}}))])
            return ModelResponse(parts=[TextPart(content="Ready to patch using SCOUT_FACT_42.")])
        # Parent Round 0: invoke `send_Delegate` directly mid-work!
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="send_Delegate",
                    args={"delegations": json.dumps([{"mode": "scout", "title": "Find fact", "brief": "Check repo"}])},
                    tool_call_id="del1",
                )
            ]
        )

    kernel = Kernel(plugins(entries), root=tmp_path)
    await kernel.start(strict=True)
    try:
        runtime = kernel.get(Runtime)
        mem = kernel.get(MemoryStore)
        actor = AgentActor(
            proto,
            FunctionModel(fake_model),
            prompts=Prompts(directory=ROOT / "prompts" / "worker"),
            memory="elephant",
            memory_store=mem,
            session_field="taskId",
            message_tools=["Delegate"],
            limits=UsageLimits(request_limit=4),
        )

        def reviewer_fn(turn: dict[str, Any]) -> Any:
            take = next(t for t in turn["templates"] if t["message"] == "Take")
            return Engine.fill(take, {"taken": take["in"]["commit"]})

        with runtime.assign("Work/worker", actor), runtime.assign("Work/reviewer", reviewer_fn):
            lead = runtime.acting("Work/lead")
            opening = lead.opening()
            assert opening is not None
            tx = Engine.fill(
                opening["templates"][0],
                {
                    "passId": pass_id("T-3", 1),
                    "taskId": "T-3",
                    "projectId": "demo",
                    "title": "Mid-work delegate",
                    "brief": "Ask a scout mid-work",
                    "assignedBy": "olga",
                    "attempt": 1,
                    "priorCommit": "",
                    "priorFix": "",
                },
            )
            assert lead.submit(tx, by="olga")["outcome"]["outcome"] == "accepted"
            for _ in range(100):
                rec = lead.record({"passId": "T-3.p1.r1"})
                if rec is not None and any("Merged" in c["messages"] for c in rec["cells"]):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("T-3.p1.r1 did not reach Merged")

        assert ["send_Delegate"] in seen_output_tools
        assert resumed_saw_prior_call == [True, True]  # both work & decide on r1 saw prior send_Delegate call!
        # Memory cleared on terminal Merged!
        assert mem.load(MemoryStore.session_key(proto.content_hash, "worker", "T-3")) == []
    finally:
        await kernel.stop()
