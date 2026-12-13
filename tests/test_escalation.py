"""Tests for peer ``RoleDirectory`` cards, ``enactment`` memory continuity, and
protocol-native ``Work/worker -> Work/explorer`` (``Explore`` / ``Explored``) escalation."""

from __future__ import annotations

from pathlib import Path
import json
from typing import Any

import pytest
from charter.engine import Engine
from charter.model.protocol import Protocol
from firebox import Entry, Kernel, plugins
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai.usage import UsageLimits
from tinderbox.runtime import Runtime, load_protocol

from kindling.actors import ContinuableAgentActor
from kindling.memory import EnactmentMemoryStore, expects_reply
from kindling.roles import PeerDirectoryCapability, RoleCard, RoleDirectory
from kindling.workspace import Git

WORK_PROTO = Path(__file__).resolve().parent.parent / "protocols" / "work.protocol.json"


def _protocol() -> Protocol:
    return load_protocol(WORK_PROTO)


def _advance_to_worker(protocol: Protocol, *, pass_id: str = "T-1.p1") -> tuple[Engine, dict[str, Any]]:
    """Run ``Assign -> Ready -> Specified -> Mapped`` and return ``(engine, records_by_role)``."""
    engine = Engine(protocol)
    recs: dict[str, Any] = {
        r: engine.initial_record({})
        for r in ("lead", "workshop", "specifier", "explorer", "challenger", "readiness", "worker", "reviewer")
    }

    def send(sender: str, receiver: str, message: str, values: dict[str, Any]) -> None:
        tpl = next(t for t in engine.enabled(recs[sender], sender) if t["message"] == message)
        tx = Engine.fill(tpl, values)
        out = engine.decide(recs[sender], tx)
        assert out["outcome"] == "accepted", out
        recs[sender] = engine.apply(recs[sender], out)
        rout = engine.receive(recs[receiver], engine.sent_message(out))
        assert rout["outcome"] == "accepted", rout
        recs[receiver] = engine.apply(recs[receiver], rout)

    send(
        "lead",
        "workshop",
        "Assign",
        {
            "passId": pass_id,
            "taskId": "T-1",
            "projectId": "demo",
            "title": "Demo task",
            "brief": "Fix alpha.py and siblings",
            "assignedBy": "olga",
            "attempt": 1,
            "priorCommit": "",
            "priorFix": "",
        },
    )
    send("workshop", "specifier", "Ready", {"workspace": "kindling/T-1"})
    send("specifier", "explorer", "Specified", {"spec": "Update alpha.py"})
    send("explorer", "challenger", "Mapped", {"dossier": "Initial dossier for alpha.py"})
    send("challenger", "readiness", "Critiqued", {"critique": "No blockers"})
    send("readiness", "worker", "Approved", {"reviewNotes": "Ready to implement"})
    return engine, recs


def test_role_directory_renders_only_enabled_peers_and_fingerprints() -> None:
    protocol = _protocol()
    engine, recs = _advance_to_worker(protocol)

    directory = RoleDirectory()
    directory.register(
        "Work/explorer",
        RoleCard(
            summary="Read-only codebase cartographer.",
            when_to_message="Send Explore when you hit unexpected siblings outside the dossier.",
            read_only=True,
        ),
    )
    directory.register("Work/specifier", "Problem-space requirements specifier.")

    # Turn 1 (after Mapped): worker can send Explore (to explorer) and Patch/Checkpoint (to workshop).
    turn1_templates = engine.enabled(recs["worker"], "worker")
    rendered1 = directory.render_peers(protocol, "Work/worker", turn1_templates)
    assert "## Peer Roles You Can Message" in rendered1
    assert "**`Work/explorer`** [read-only] (via `Explore`)" in rendered1
    assert "unexpected siblings" in rendered1
    # Specifier is NOT directly messageable by worker in Work -> omitted!
    assert "Work/specifier" not in rendered1

    # Advance through Explore -> Explored.
    explore_tx = Engine.fill(
        next(t for t in turn1_templates if t["message"] == "Explore"),
        {"exploreQuery": "Find sibling managers"},
    )
    out = engine.decide(recs["worker"], explore_tx)
    recs["worker"] = engine.apply(recs["worker"], out)
    recs["explorer"] = engine.apply(recs["explorer"], engine.receive(recs["explorer"], engine.sent_message(out)))
    explored_tx = Engine.fill(
        next(t for t in engine.enabled(recs["explorer"], "explorer") if t["message"] == "Explored"),
        {"exploreFindings": "Found GenericRelatedObjectManager"},
    )
    eout = engine.decide(recs["explorer"], explored_tx)
    recs["explorer"] = engine.apply(recs["explorer"], eout)
    recs["worker"] = engine.apply(recs["worker"], engine.receive(recs["worker"], engine.sent_message(eout)))

    # Turn 2 (after Explored): Explore is no longer enabled -> Work/explorer disappears!
    turn2_templates = engine.enabled(recs["worker"], "worker")
    assert sorted(t["message"] for t in turn2_templates) == ["CheckpointAfterExplore", "PatchAfterExplore"]
    rendered2 = directory.render_peers(protocol, "Work/worker", turn2_templates)
    assert rendered2 == ""

    # Fingerprint changes when a reachable peer card changes.
    fp1 = directory.fingerprint_for(protocol, "Work/worker")
    directory.register("Work/explorer", RoleCard(summary="Updated cartographer card.", read_only=True))
    fp2 = directory.fingerprint_for(protocol, "Work/worker")
    assert fp1 != fp2


def test_expects_reply_matches_protocol_semantics() -> None:
    protocol = _protocol()
    assert expects_reply(protocol, "Work/worker", "Explore") is True
    assert expects_reply(protocol, "Work/worker", "Patch") is False
    assert expects_reply(protocol, "Work/worker", "PatchAfterExplore") is False
    assert expects_reply(protocol, "Work/worker", "Checkpoint") is False
    assert expects_reply(protocol, "Work/worker", "CheckpointAfterExplore") is False
    assert expects_reply(protocol, "Work/explorer", "Mapped") is True
    assert expects_reply(protocol, "Work/explorer", "Revised") is False
    assert expects_reply(protocol, "Work/explorer", "Explored") is False
    assert expects_reply(protocol, "Work/readiness", "NeedsRevision") is True
    assert expects_reply(protocol, "Work/readiness", "Approved") is False
    assert expects_reply(protocol, "Work/readiness", "ApprovedAfterRevision") is False


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_mode", ["enactment", "goldfish"])
async def test_continuable_actor_restores_or_discards_history_on_explored_reply(
    tmp_path: Path,
    memory_mode: str,
) -> None:
    protocol = _protocol()
    engine, recs = _advance_to_worker(protocol)
    store = EnactmentMemoryStore(tmp_path / "sessions")

    directory = RoleDirectory()
    directory.register(
        "Work/explorer",
        RoleCard(summary="Read-only explorer.", when_to_message="Use Explore for sibling sweeps.", read_only=True),
    )

    def read_probe(path: str) -> str:
        return f"UNIQUE_TURN1_WORKING_NOTE_FOR_{path}"

    toolset: FunctionToolset[Any] = FunctionToolset([read_probe])
    seen_turn2_work_prompts: list[str] = []
    seen_turn1_work_prompts: list[str] = []
    call_idx = 0

    def fake_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal call_idx
        call_idx += 1
        flat = "\n".join(
            part.content
            for msg in messages
            if isinstance(msg, ModelRequest)
            for part in msg.parts
            if isinstance(part, (UserPromptPart, ToolReturnPart)) and isinstance(part.content, str)
        )
        # Turn 1 work: call read_probe, then finish work.
        if call_idx == 1:
            seen_turn1_work_prompts.append(flat)
            return ModelResponse(parts=[ToolCallPart(tool_name="read_probe", args={"path": "alpha.py"}, tool_call_id="c1")])
        if call_idx == 2:
            return ModelResponse(parts=[TextPart(content="Need sibling sweep from explorer.")])
        # Turn 1 decide: emit Explore!
        if call_idx == 3:
            payload = {"decision": {"message": "Explore", "out": {"exploreQuery": "Find sibling managers"}}}
            return ModelResponse(parts=[TextPart(content=json.dumps(payload))])
        # Turn 2 work (after Explored arrives): record full visible context and conclude.
        if call_idx == 4:
            seen_turn2_work_prompts.append(flat)
            return ModelResponse(parts=[TextPart(content="Applied sibling fix after Explored findings.")])
        # Turn 2 decide: emit PatchAfterExplore!
        payload = {"decision": {"message": "PatchAfterExplore", "out": {"patch": "Fixed alpha.py and sibling"}}}
        return ModelResponse(parts=[TextPart(content=json.dumps(payload))])

    actor = ContinuableAgentActor(
        protocol,
        FunctionModel(fake_model),
        memory=memory_mode,  # type: ignore[arg-type]
        memory_store=store,
        toolsets=[toolset],
        capabilities=[PeerDirectoryCapability(directory)],
        limits=UsageLimits(request_limit=6),
    )

    # -- Turn 1 (Mapped -> Explore) ----------------------------------------------------
    turn1: Any = {
        "protocol": protocol.content_hash,
        "role": "worker",
        "record": recs["worker"],
        "templates": engine.enabled(recs["worker"], "worker"),
    }
    tx1 = await actor(turn1)
    assert tx1["message"] == "Explore"
    assert "`Work/explorer`" in seen_turn1_work_prompts[0]

    skey = EnactmentMemoryStore.enactment_key(protocol.content_hash, "worker", {"passId": "T-1.p1"})
    if memory_mode == "enactment":
        assert len(store.load(skey)) >= 2
    else:
        assert store.load(skey) == []

    # Deliver Explore -> Explorer replies Explored -> Worker receives Explored.
    wout = engine.decide(recs["worker"], tx1)
    recs["worker"] = engine.apply(recs["worker"], wout)
    recs["explorer"] = engine.apply(recs["explorer"], engine.receive(recs["explorer"], engine.sent_message(wout)))
    explored_tx = Engine.fill(
        next(t for t in engine.enabled(recs["explorer"], "explorer") if t["message"] == "Explored"),
        {"exploreFindings": "Sibling is contrib/generic.py:42"},
    )
    eout = engine.decide(recs["explorer"], explored_tx)
    recs["explorer"] = engine.apply(recs["explorer"], eout)
    recs["worker"] = engine.apply(recs["worker"], engine.receive(recs["worker"], engine.sent_message(eout)))

    # -- Turn 2 (Explored -> PatchAfterExplore) ---------------------------------------
    turn2: Any = {
        "protocol": protocol.content_hash,
        "role": "worker",
        "record": recs["worker"],
        "templates": engine.enabled(recs["worker"], "worker"),
    }
    tx2 = await actor(turn2)
    assert tx2["message"] == "PatchAfterExplore"
    assert "contrib/generic.py:42" in seen_turn2_work_prompts[0]
    if memory_mode == "enactment":
        # Turn 1's private tool output WAS restored across the async Explore/Explored boundary!
        assert "UNIQUE_TURN1_WORKING_NOTE_FOR_alpha.py" in seen_turn2_work_prompts[0]
    else:
        # Goldfish mode starts fresh without Turn 1's raw tool transcript.
        assert "UNIQUE_TURN1_WORKING_NOTE_FOR_alpha.py" not in seen_turn2_work_prompts[0]

    # Terminal worker message clears enactment memory cleanly.
    assert store.load(skey) == []


@pytest.mark.asyncio
async def test_workshop_preserves_wip_edits_across_explore_roundtrip(tmp_path: Path) -> None:
    """When ``Work/worker`` writes partial edits and emits ``Explore``, ``Workshop`` commits
    an ``Explore WIP`` snapshot so edits survive the container teardown and ``Explored`` resume."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git = Git(repo)
    git.run("init", "-b", "main")
    git.run("config", "user.email", "test@example.com")
    git.run("config", "user.name", "Test")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    git.commit("initial")

    root = tmp_path / "run"
    root.mkdir()
    import yaml
    from tinderbox.knowledge import Ontology
    from tinderbox.service import KnowledgeService

    ontology_path = Path(__file__).resolve().parent.parent / "ontology.yml"
    ontology = Ontology.model_validate(yaml.safe_load(ontology_path.read_text(encoding="utf-8")))
    with KnowledgeService.create(root / "kb", ontology):
        pass
    work_tree_seen: list[bool] = []

    def worker_with_explore(turn: dict[str, Any]) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        tree = root / "workspaces" / "trees" / "T-1"
        if "Explore" in by:
            (tree / "alpha.py").write_text("alpha = 1\n", encoding="utf-8")
            return Engine.fill(by["Explore"], {"exploreQuery": "Check if beta.py is needed"})
        if "PatchAfterExplore" in by:
            # Turn 1's WIP file MUST still exist on disk after Workshop reset + Explored!
            work_tree_seen.append((tree / "alpha.py").is_file() and (tree / "alpha.py").read_text() == "alpha = 1\n")
            (tree / "beta.py").write_text("beta = 2\n", encoding="utf-8")
            return Engine.fill(by["PatchAfterExplore"], {"patch": "Added alpha.py and beta.py"})
        return None

    def reviewer_take(turn: dict[str, Any]) -> Any:
        tpl = next(t for t in turn["templates"] if t["message"] == "Take")
        return Engine.fill(tpl, {"taken": tpl["in"]["commit"]})

    # Mount a lightweight in-process kernel exercising Workshop + Specifier + Explorer + Worker + Reviewer.
    entries = [
        Entry(id="log", name="sqlite-log", config={"file": "work.log"}),
        Entry(id="state", name="sqlite-state", config={"file": "work.state"}),
        Entry(id="knowledge", name="knowledge-server", config={"directory": "kb"}),
        Entry(id="runtime", name="runtime", config={"protocols": [str(WORK_PROTO)]}),
        Entry(id="rest", name="rest", config={"title": "Test"}),
        Entry(
            id="workshop",
            name="kindling.workshop:Workshop",
            config={
                "role": "Work/workshop",
                "directory": "workspaces",
                "repositories": {"demo": {"path": str(repo), "branch": "main"}},
                "passes": 1,
            },
        ),
        Entry(id="specifier", name="function", config={"role": "Work/specifier", "function": "kindling.worker:specifier"}),
        Entry(id="explorer", name="function", config={"role": "Work/explorer", "function": "kindling.worker:explorer"}),
        Entry(id="challenger", name="function", config={"role": "Work/challenger", "function": "kindling.worker:challenger"}),
        Entry(id="readiness", name="function", config={"role": "Work/readiness", "function": "kindling.worker:readiness"}),
        Entry(id="worker", name="function", config={"role": "Work/worker", "function": f"{__name__}:_noop_worker"}),
        Entry(id="reviewer", name="function", config={"role": "Work/reviewer", "function": f"{__name__}:_noop_reviewer"}),
    ]
    # Register custom closures directly via kernel actors after overriding function targets.
    global _ACTIVE_WORKER, _ACTIVE_REVIEWER
    _ACTIVE_WORKER = worker_with_explore
    _ACTIVE_REVIEWER = reviewer_take

    async with Kernel(plugins(entries), root=root) as kernel:
        runtime = kernel.get(Runtime)
        lead = runtime.acting("Work/lead")
        opening = lead.opening()
        assert opening is not None
        assign_tpl = next(t for t in opening["templates"] if t["message"] == "Assign")
        tx = Engine.fill(
            assign_tpl,
            {
                "passId": "T-1.p1",
                "taskId": "T-1",
                "projectId": "demo",
                "title": "Two-file task",
                "brief": "Add alpha.py and beta.py",
                "assignedBy": "olga",
                "attempt": 1,
                "priorCommit": "",
                "priorFix": "",
            },
        )
        lead.submit(tx, by="test")
        # Wait for the enactment to settle to Merged.
        import asyncio

        for _ in range(100):
            rec = lead.record({"passId": "T-1.p1"})
            if rec is not None and any("Merged" in cell["messages"] for cell in rec["cells"]):
                break
            await asyncio.sleep(0.05)

        rec = lead.record({"passId": "T-1.p1"})
        assert rec is not None
        assert any("Merged" in cell["messages"] for cell in rec["cells"]), rec

    assert work_tree_seen == [True]
    # Both Turn 1's WIP file and Turn 2's file landed cleanly on main!
    assert (repo / "alpha.py").read_text(encoding="utf-8") == "alpha = 1\n"
    assert (repo / "beta.py").read_text(encoding="utf-8") == "beta = 2\n"


_ACTIVE_WORKER: Any = None
_ACTIVE_REVIEWER: Any = None


def _noop_worker(turn: dict[str, Any]) -> Any:
    assert _ACTIVE_WORKER is not None
    return _ACTIVE_WORKER(turn)


def _noop_reviewer(turn: dict[str, Any]) -> Any:
    assert _ACTIVE_REVIEWER is not None
    return _ACTIVE_REVIEWER(turn)


@pytest.mark.asyncio
async def test_egm_review_needs_revision_restores_explorer_enactment_memory(tmp_path: Path) -> None:
    """When ``Work/readiness`` emits ``NeedsRevision``, ``Work/explorer`` (``memory="enactment"``)
    wakes up with its saved ``Mapped`` history restored, emits ``Revised``, and ``Readiness``
    completes ``ApprovedAfterRevision`` handing ``revisedDossier`` + ``reviewNotes`` to ``worker``."""
    protocol = _protocol()
    engine = Engine(protocol)
    recs: dict[str, Any] = {
        r: engine.initial_record({})
        for r in ("lead", "workshop", "specifier", "explorer", "challenger", "readiness", "worker")
    }

    def deliver(sender: str, receiver: str, tx: dict[str, Any]) -> None:
        out = engine.decide(recs[sender], tx)
        assert out["outcome"] == "accepted", out
        recs[sender] = engine.apply(recs[sender], out)
        rout = engine.receive(recs[receiver], engine.sent_message(out))
        assert rout["outcome"] == "accepted", rout
        recs[receiver] = engine.apply(recs[receiver], rout)

    def send(sender: str, receiver: str, msg: str, vals: dict[str, Any]) -> None:
        tpl = next(t for t in engine.enabled(recs[sender], sender) if t["message"] == msg)
        deliver(sender, receiver, Engine.fill(tpl, vals))

    send(
        "lead",
        "workshop",
        "Assign",
        {
            "passId": "T-2.p1",
            "taskId": "T-2",
            "projectId": "demo",
            "title": "Async managers",
            "brief": "Add acreate to related managers",
            "assignedBy": "olga",
            "attempt": 1,
            "priorCommit": "",
            "priorFix": "",
        },
    )
    send("workshop", "specifier", "Ready", {"workspace": "kindling/T-2"})
    send("specifier", "explorer", "Specified", {"spec": "Implement acreate on related managers"})

    store = EnactmentMemoryStore(tmp_path / "sessions")

    def grep_probe(pattern: str) -> str:
        return f"UNIQUE_MAPPED_GREP_FOR_{pattern}"

    toolset: FunctionToolset[Any] = FunctionToolset([grep_probe])
    seen_revise_prompt: list[str] = []
    call_idx = 0

    def fake_explorer_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal call_idx
        call_idx += 1
        flat = "\n".join(
            part.content
            for msg in messages
            if isinstance(msg, ModelRequest)
            for part in msg.parts
            if isinstance(part, (UserPromptPart, ToolReturnPart)) and isinstance(part.content, str)
        )
        if call_idx == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name="grep_probe", args={"pattern": "RelatedManager"}, tool_call_id="g1")])
        if call_idx == 2:
            return ModelResponse(parts=[TextPart(content="Mapped related_descriptors.py.")])
        if call_idx == 3:
            return ModelResponse(parts=[TextPart(content=json.dumps({"decision": {"message": "Mapped", "out": {"dossier": "Dossier covering RelatedManager"}}}))])
        if call_idx == 4:
            seen_revise_prompt.append(flat)
            return ModelResponse(parts=[TextPart(content="Verified contrib/contenttypes/fields.py too.")])
        return ModelResponse(
            parts=[
                TextPart(
                    content=json.dumps(
                        {
                            "decision": {
                                "message": "Revised",
                                "out": {"revisedDossier": "Addendum: also update GenericRelatedObjectManager"},
                            }
                        }
                    )
                )
            ]
        )

    explorer_actor = ContinuableAgentActor(
        protocol,
        FunctionModel(fake_explorer_model),
        memory="enactment",
        memory_store=store,
        toolsets=[toolset],
        limits=UsageLimits(request_limit=6),
    )

    # Explorer Turn 1: Specified -> Mapped (saves history!)
    tx_mapped = await explorer_actor(
        {
            "protocol": protocol.content_hash,
            "role": "explorer",
            "record": recs["explorer"],
            "templates": engine.enabled(recs["explorer"], "explorer"),
        }
    )
    assert tx_mapped["message"] == "Mapped"
    deliver("explorer", "challenger", tx_mapped)
    skey = EnactmentMemoryStore.enactment_key(protocol.content_hash, "explorer", {"passId": "T-2.p1"})
    assert len(store.load(skey)) >= 2

    # Challenger flags missed sibling -> Readiness sends NeedsRevision back to Explorer!
    send("challenger", "readiness", "Critiqued", {"critique": "Blocker 1: missed GenericRelatedObjectManager in contrib/contenttypes/fields.py"})
    send("readiness", "explorer", "NeedsRevision", {"revisionGaps": "1. Inspect GenericRelatedObjectManager in contrib/contenttypes/fields.py"})

    # Explorer Turn 2: NeedsRevision -> Revised (restores Mapped history!)
    tx_revised = await explorer_actor(
        {
            "protocol": protocol.content_hash,
            "role": "explorer",
            "record": recs["explorer"],
            "templates": engine.enabled(recs["explorer"], "explorer"),
        }
    )
    assert tx_revised["message"] == "Revised"
    assert "UNIQUE_MAPPED_GREP_FOR_RelatedManager" in seen_revise_prompt[0]
    assert "GenericRelatedObjectManager" in seen_revise_prompt[0]
    deliver("explorer", "readiness", tx_revised)

    # Readiness verifies revision and hands off ApprovedAfterRevision to Worker!
    send("readiness", "worker", "ApprovedAfterRevision", {"reviewNotes": "Update both RelatedManager and GenericRelatedObjectManager"})
    worker_vals = {k: v for cell in recs["worker"]["cells"] for k, v in cell["values"].items()}
    assert worker_vals["revisedDossier"] == "Addendum: also update GenericRelatedObjectManager"
    assert "GenericRelatedObjectManager" in worker_vals["reviewNotes"]
    assert sorted(t["message"] for t in engine.enabled(recs["worker"], "worker")) == ["Checkpoint", "Explore", "Patch"]

