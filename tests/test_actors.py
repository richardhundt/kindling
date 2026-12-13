"""Unit tests for ``kindling.actors`` (2-stage ``SpecThenImplementActor`` & role plugin)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from charter.engine import Engine
from charter.model.protocol import Protocol
from firebox import Entry, plugins
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai.usage import UsageLimits
from tinderbox.runtime import load_protocol

from kindling.actors import SpecThenImplementActor, SpecThenImplementRole
from kindling.skills import SkillCatalog

WORK_PROTO = Path(__file__).resolve().parent.parent / "protocols" / "work.protocol.json"


def _protocol() -> Protocol:
    return load_protocol(WORK_PROTO)


def _sample_turn(protocol: Protocol) -> dict[str, Any]:
    engine = Engine(protocol)
    empty = engine.initial_record({})
    assign_tpl = engine.enabled(empty, "lead")[0]
    assign = Engine.fill(
        assign_tpl,
        {
            "passId": "T-1.p1",
            "taskId": "T-1",
            "projectId": "demo",
            "title": "Demo task",
            "brief": "Update alpha.py",
            "assignedBy": "olga",
            "attempt": 1,
            "priorCommit": "",
            "priorFix": "",
        },
    )
    assign_sent = engine.sent_message(engine.decide(empty, assign))
    ws_rec = engine.apply(empty, engine.receive(empty, assign_sent))
    ready_tpl = next(t for t in engine.enabled(ws_rec, "workshop") if t["message"] == "Ready")
    ready = Engine.fill(ready_tpl, {"workspace": "/tmp/ws"})
    ready_sent = engine.sent_message(engine.decide(ws_rec, ready))
    spec_rec = engine.apply(empty, engine.receive(empty, ready_sent))
    spec_tpl = next(t for t in engine.enabled(spec_rec, "specifier") if t["message"] == "Specified")
    specified = Engine.fill(spec_tpl, {"spec": "Update alpha.py line 10"})
    spec_sent = engine.sent_message(engine.decide(spec_rec, specified))
    exp_rec = engine.apply(empty, engine.receive(empty, spec_sent))
    exp_tpl = next(t for t in engine.enabled(exp_rec, "explorer") if t["message"] == "Mapped")
    mapped = Engine.fill(exp_tpl, {"dossier": "Dossier for alpha.py"})
    exp_sent = engine.sent_message(engine.decide(exp_rec, mapped))
    ch_rec = engine.apply(empty, engine.receive(empty, exp_sent))
    ch_tpl = next(t for t in engine.enabled(ch_rec, "challenger") if t["message"] == "Critiqued")
    critiqued = Engine.fill(ch_tpl, {"critique": "No blockers"})
    ch_sent = engine.sent_message(engine.decide(ch_rec, critiqued))
    rd_rec = engine.apply(empty, engine.receive(empty, ch_sent))
    rd_tpl = next(t for t in engine.enabled(rd_rec, "readiness") if t["message"] == "Approved")
    approved = Engine.fill(rd_tpl, {"reviewNotes": "Ready to implement"})
    rd_sent = engine.sent_message(engine.decide(rd_rec, approved))
    worker_rec = engine.apply(empty, engine.receive(empty, rd_sent))
    return {
        "protocol": protocol.content_hash,
        "role": "worker",
        "record": worker_rec,
        "templates": engine.enabled(worker_rec, "worker"),
    }


@pytest.mark.asyncio
async def test_spec_then_implement_isolates_context_and_filters_tools() -> None:
    protocol = _protocol()
    turn = _sample_turn(protocol)
    observed: list[dict[str, Any]] = []
    seen_tools_by_call: list[set[str]] = []
    seen_prompts_by_call: list[str] = []

    def shell_read_file(path: str) -> str:
        return f"UNIQUE_STAGE1_READ_BLOB_FOR_{path}"

    def shell_edit_file(path: str, target: str, replacement: str) -> str:
        return f"edited {path}"

    def shell_run(command: str) -> str:
        return "1 passed"

    toolset: FunctionToolset[Any] = FunctionToolset([shell_read_file, shell_edit_file, shell_run])

    call_idx = 0

    def fake_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal call_idx
        call_idx += 1
        tool_names = {t.name for t in info.function_tools}
        seen_tools_by_call.append(tool_names)
        flat = "\n".join(
            part.content
            for msg in messages
            if isinstance(msg, ModelRequest)
            for part in msg.parts
            if isinstance(part, (UserPromptPart, ToolReturnPart)) and isinstance(part.content, str)
        )
        seen_prompts_by_call.append(flat)

        # Call 1 (Stage 1 spec): read a file.
        if call_idx == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name="shell_read_file", args={"path": "alpha.py"}, tool_call_id="c1")])
        # Call 2 (Stage 1 spec): finish with crisp Implementation Spec.
        if call_idx == 2:
            return ModelResponse(parts=[TextPart(content="SPEC: edit alpha.py line 10 and run pytest")])
        # Call 3 (Stage 2 implement — fresh context!): edit the file.
        if call_idx == 3:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="shell_edit_file",
                        args={"path": "alpha.py", "target": "a", "replacement": "b"},
                        tool_call_id="c2",
                    )
                ]
            )
        # Call 4 (Stage 2 implement): finish with summary.
        if call_idx == 4:
            return ModelResponse(parts=[TextPart(content="Edited alpha.py and verified tests.")])
        # Call 5 (decide): emit supply-only decision — harness stamps protocol and keys.
        held = info.model_request_parameters.output_object
        assert held is not None
        assert "decision" in held.json_schema.get("properties", {})
        assert "result" not in held.json_schema.get("properties", {})
        payload = {
            "decision": {
                "message": "Patch",
                "out": {"patch": "Updated alpha.py per Stage 1 spec."},
            }
        }
        return ModelResponse(parts=[TextPart(content=json.dumps(payload))])

    actor = SpecThenImplementActor(
        protocol,
        FunctionModel(fake_model),
        spec_limit=4,
        toolsets=[toolset],
        limits=UsageLimits(request_limit=10),
        observe=lambda _t, ev: observed.append(ev),
    )

    tx = await actor(turn)  # type: ignore[arg-type]
    assert tx["message"] == "Patch"
    assert tx["protocol"] == protocol.content_hash
    assert tx["keys"] == {"passId": "T-1.p1"}
    assert tx["out"] == {"patch": "Updated alpha.py per Stage 1 spec."}
    assert call_idx == 5

    # Stage 1 saw ONLY read-only tools (no edit_file or run).
    assert seen_tools_by_call[0] == {"shell_read_file"}
    assert seen_tools_by_call[1] == {"shell_read_file"}

    # Stage 2 saw ALL tools, received the Stage 1 spec, and did NOT carry Stage 1's raw read blob.
    assert seen_tools_by_call[2] == {"shell_read_file", "shell_edit_file", "shell_run"}
    assert "SPEC: edit alpha.py line 10 and run pytest" in seen_prompts_by_call[2]
    assert "UNIQUE_STAGE1_READ_BLOB_FOR_alpha.py" not in seen_prompts_by_call[2]

    # AG-UI step events recorded all three stages cleanly.
    step_names = [ev["stepName"] for ev in observed if ev.get("type") == "STEP_STARTED"]
    assert step_names == ["spec", "implement", "decide"]


def test_spec_then_implement_role_loads_config_and_injects_skill_catalog(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    (skills_dir / "specify").mkdir(parents=True)
    (skills_dir / "specify" / "SKILL.md").write_text(
        "---\nname: specify\ndescription: Produce a concise spec.\nroles: [Work/worker]\n---\n# Specify\n",
        encoding="utf-8",
    )
    catalog = SkillCatalog.load(skills_dir)

    loaded = plugins(
        [
            Entry(
                id="worker-agent",
                name="kindling.actors:SpecThenImplementRole",
                config={
                    "role": "Work/worker",
                    "model": {"name": "demo"},
                    "brief": "Base brief.",
                    "spec_limit": 12,
                    "limits": {"request_limit": 40, "context_window": 200000},
                },
            )
        ]
    )
    role = loaded["worker-agent"]
    assert isinstance(role, SpecThenImplementRole)
    assert role.config.spec_limit == 12
    effective = role._effective_brief(catalog)
    assert "Base brief." in effective
    assert "`specify`: Produce a concise spec." in effective
    assert "skills_read(name)" in effective


@pytest.mark.asyncio
async def test_supply_only_actor_prompts_and_strict_schema() -> None:
    from pydantic_ai import Agent
    from pydantic_ai.profiles.openai import OpenAIJsonSchemaTransformer
    from tinderbox.actors import AgentActor, Prompts

    repo_root = Path(__file__).resolve().parent.parent
    protocol = _protocol()
    turn = _sample_turn(protocol)
    prompts = Prompts(directory=repo_root / "prompts" / "worker")
    actor = AgentActor(protocol, "test", prompts=prompts)
    ctx = actor.context(turn)  # type: ignore[arg-type]

    # 1. Tinderbox 0.4.0 turn.jinja renders record once without repeating `It reads:` JSON or `Copy:`.
    rendered_turn = prompts.turn(ctx)
    assert "It reads:" not in rendered_turn
    assert "Copy:" not in rendered_turn
    assert "Reads from record:" in rendered_turn
    assert rendered_turn.count("Update alpha.py line 10") == 1

    # 2. Tinderbox 0.4.0 decide.jinja states the exact flat JSON shape matching the XGrammar schema.
    rendered_decide = prompts.decide(ctx)
    assert '{"decision": {"message":' in rendered_decide
    assert 'Do NOT include "protocol", "keys"' in rendered_decide

    # 3. Output schema is OpenAI strict-compatible with no synthetic `result`/`kind`/`data` wrapper.
    spec = actor.build_output_spec(ctx)
    raw_schema = Agent("test", output_type=spec)._output_schema.object_def.json_schema
    assert "decision" in raw_schema["properties"]
    assert "result" not in raw_schema["properties"]
    transformer = OpenAIJsonSchemaTransformer(raw_schema, strict=True)
    transformer.walk()
    assert transformer.is_strict_compatible is True


@pytest.mark.asyncio
async def test_kindling_knowledge_tools_ergonomics_and_role_filtering(tmp_path: Path) -> None:
    import yaml
    from types import SimpleNamespace
    from tinderbox.knowledge import Ontology
    from tinderbox.service import KnowledgeService
    from tinderbox.tools.knowledge import KnowledgeTools

    from kindling.actors import SliceAwareAgentRole, _filter_redundant_tools

    repo_root = Path(__file__).resolve().parent.parent
    ontology = Ontology.model_validate(yaml.safe_load((repo_root / "ontology.yml").read_text(encoding="utf-8")))
    work_proto_json = json.loads(WORK_PROTO.read_text(encoding="utf-8"))
    protocol = _protocol()

    with KnowledgeService.create(tmp_path / "kb", ontology) as service:
        await service.administration.load(work_proto_json)
        await service.administration.grant("Work/worker", "Task:read")
        await service.knowledge.put("Task", {"task_id": "t-1", "title": "One", "brief": "Fix bug"})
        await service.knowledge.put("Task", {"task_id": "t-2", "title": "Two", "brief": "Add test"})

        from pydantic_ai import RunContext
        from pydantic_ai.models.test import TestModel
        from pydantic_ai.usage import RunUsage

        kb_tools = KnowledgeTools(service)
        fake_ctx: Any = RunContext(
            deps=SimpleNamespace(protocol=protocol, turn={"role": "worker"}),
            model=TestModel(),
            usage=RunUsage(),
        )

        # Top-level limit works without extra_forbidden.
        limited = await kb_tools.find(fake_ctx, "Task", limit=1)  # type: ignore[arg-type]
        assert len(limited) == 1

        # Filtering by id via PostgREST `eq.` or bare id routes cleanly to get().
        by_eq = await kb_tools.find(fake_ctx, "Task", query={"id": "eq.t-1"})  # type: ignore[arg-type]
        assert len(by_eq) == 1 and by_eq[0]["id"] == "t-1"
        by_bare = await kb_tools.find(fake_ctx, "Task", query={"id": "t-2"})  # type: ignore[arg-type]
        assert len(by_bare) == 1 and by_bare[0]["id"] == "t-2"
        missing = await kb_tools.find(fake_ctx, "Task", query={"id": "eq.does-not-exist"})  # type: ignore[arg-type]
        assert missing == []

        # SliceAwareAgentRole hides knowledge_types + skills_list/skills_read when all skills are pushed.
        skills_dir = tmp_path / "skills"
        (skills_dir / "reduce-and-review").mkdir(parents=True)
        (skills_dir / "reduce-and-review" / "SKILL.md").write_text(
            "---\nname: reduce-and-review\ndescription: Review.\nroles: [Slice/reducer]\nwhen: [reduce]\n---\n# Review\n",
            encoding="utf-8",
        )
        catalog = SkillCatalog.load(skills_dir)
        loaded = plugins(
            [
                Entry(
                    id="reducer",
                    name="kindling.actors:SliceAwareAgentRole",
                    config={"role": "Slice/reducer", "model": {"name": "demo"}, "brief": "Reducer brief."},
                )
            ]
        )
        role = loaded["reducer"]
        assert isinstance(role, SliceAwareAgentRole)
        hidden = role._hidden_tool_names(catalog, has_kb_tools=False)
        assert {"knowledge_types", "skills_list", "skills_read"} <= hidden
        # Without KB tools, ontology schema table is omitted from reducer brief.
        brief_no_kb = role._effective_brief(catalog, ontology=ontology, has_kb_tools=False)
        assert "Knowledge Base Schema" not in brief_no_kb
        brief_with_kb = role._effective_brief(catalog, ontology=ontology, has_kb_tools=True)
        assert "Knowledge Base Schema" in brief_with_kb
        assert "Repository code and docs live in Git" in brief_with_kb

        filtered = _filter_redundant_tools([kb_tools], hide_names=frozenset({"knowledge_types"}))
        offered = await filtered[0].get_tools(fake_ctx)  # type: ignore[arg-type]
        assert "knowledge_types" not in offered
        assert "knowledge_get" in offered and "knowledge_find" in offered


@pytest.mark.asyncio
async def test_eval_kb_seeding_uses_fallback_makeups(tmp_path: Path) -> None:
    import yaml
    from tinderbox.knowledge import Ontology
    from tinderbox.service import KnowledgeService

    from kindling.eval.runner import _seed_eval_kb

    repo_root = Path(__file__).resolve().parent.parent
    ontology = Ontology.model_validate(yaml.safe_load((repo_root / "ontology.yml").read_text(encoding="utf-8")))

    # Create a minimal fake firebox checkout containing docs/kernel.md and src/firebox/kernel.py
    clone_dir = tmp_path / "firebox-clone"
    (clone_dir / "docs").mkdir(parents=True)
    (clone_dir / "src" / "firebox").mkdir(parents=True)
    (clone_dir / "docs" / "kernel.md").write_text("# Kernel\n\n## Lifecycle\nMounts plugins.\n", encoding="utf-8")
    (clone_dir / "src" / "firebox" / "kernel.py").write_text("# kernel\n", encoding="utf-8")

    with KnowledgeService.create(tmp_path / "kb", ontology) as service:
        await service.knowledge.put("Project", {"project_id": "fb-demo", "name": "fb-demo", "branch": "eval"})
        counts = await _seed_eval_kb(
            service.knowledge,
            project_id="fb-demo",
            clone_dir=clone_dir,
            source_repo=tmp_path / "firebox",
            root=repo_root,
        )
        assert counts is not None
        assert counts["components"] >= 5
        assert counts["documents"] >= 1
        assert counts["sections"] >= 2
