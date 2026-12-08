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
    worker_rec = engine.apply(empty, engine.receive(empty, spec_sent))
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
        # Call 5 (decide): emit Patch transaction (wrapped in union if multiple templates exist).
        data = {
            "protocol": protocol.content_hash,
            "message": "Patch",
            "keys": {"passId": "T-1.p1"},
            "out": {"patch": "Updated alpha.py per Stage 1 spec."},
        }
        held = info.model_request_parameters.output_object
        several = held is not None and "result" in held.json_schema.get("properties", {})
        payload = {"result": {"kind": "Patch", "data": data}} if several else data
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
