"""Unit tests for Ring 1 Pydantic AI capabilities (``kindling.capabilities``)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from pydantic_ai.messages import ModelRequest, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models import ModelRequestContext, ModelRequestParameters
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import RunUsage, UsageLimits

from kindling.capabilities import PassBudgetCapability, TurnBudget, turn_budget


def _ctx(requests: int, limit: int | None = 20, run_id: str = "run-1") -> Any:
    return SimpleNamespace(
        run_id=run_id,
        usage=RunUsage(requests=requests),
        usage_limits=UsageLimits(request_limit=limit) if limit is not None else UsageLimits(request_limit=None),
    )


def _req_ctx(*, structured: bool = False, tool_return: bool = False, editable: bool = True) -> ModelRequestContext:
    part = ToolReturnPart(tool_name="shell_read_file", content="ok", tool_call_id="c1") if tool_return else UserPromptPart(content="Work now")
    tools = [ToolDefinition(name="shell_read_file"), ToolDefinition(name="shell_edit_file")] if editable else [ToolDefinition(name="shell_read_file")]
    params = ModelRequestParameters(
        function_tools=tools,
        output_object=SimpleNamespace() if structured else None,
    )
    return ModelRequestContext(
        model=SimpleNamespace(),  # type: ignore[arg-type]
        messages=[ModelRequest(parts=[part])],
        model_settings=None,
        model_request_parameters=params,
    )


def _user_texts(req: ModelRequestContext) -> list[str]:
    out: list[str] = []
    for msg in req.messages:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    out.append(part.content)
    return out


@pytest.mark.asyncio
async def test_turn_budget_announces_nudges_and_skips_decide() -> None:
    cap = turn_budget()
    assert isinstance(cap, TurnBudget)
    await cap.before_run(_ctx(0, limit=20))

    # Request 1 announces the total step budget up front.
    first = await cap.before_model_request(_ctx(0, limit=20), _req_ctx())
    texts = _user_texts(first)
    assert any("20 tool-calling steps" in t for t in texts)

    # Early reading steps (e.g. step 3) get no extra nudge.
    early = await cap.before_model_request(_ctx(3, limit=20), _req_ctx(tool_return=True))
    assert _user_texts(early) == []

    # At 40% (8/20) with 0 edits, the no-edits nudge fires once.
    mid = await cap.before_model_request(_ctx(8, limit=20), _req_ctx(tool_return=True))
    assert any("8/20 steps used (12 remaining) and 0 files edited" in t for t in _user_texts(mid))
    # Does not repeat on the next step.
    mid2 = await cap.before_model_request(_ctx(9, limit=20), _req_ctx(tool_return=True))
    assert _user_texts(mid2) == []

    # At 75% (15/20), the low-budget wrap-up nudge fires once.
    low = await cap.before_model_request(_ctx(15, limit=20), _req_ctx(tool_return=True))
    assert any("Budget low: 15/20 steps used (5 remaining)" in t for t in _user_texts(low))
    low2 = await cap.before_model_request(_ctx(16, limit=20), _req_ctx(tool_return=True))
    assert _user_texts(low2) == []

    # Structured `decide` step is untouched.
    decide = await cap.before_model_request(_ctx(0, limit=20), _req_ctx(structured=True))
    assert _user_texts(decide) == ["Work now"]

    await cap.after_run(_ctx(16, limit=20), result="done")


@pytest.mark.asyncio
async def test_turn_budget_suppresses_no_edit_nudge_after_successful_edit() -> None:
    cap = TurnBudget()
    await cap.before_run(_ctx(0, limit=20, run_id="r-edit"))

    # A failed edit ("error: ...") does NOT count as an edit.
    await cap.after_tool_execute(
        _ctx(4, limit=20, run_id="r-edit"),
        call=ToolCallPart(tool_name="shell_edit_file", args={}, tool_call_id="e1"),
        tool_def=ToolDefinition(name="shell_edit_file", description="edit"),
        args={},
        result="error: target snippet not found",
    )
    assert cap._runs["r-edit"].edits == 0

    # A successful edit suppresses the 40% no-edits nudge.
    await cap.after_tool_execute(
        _ctx(5, limit=20, run_id="r-edit"),
        call=ToolCallPart(tool_name="shell_edit_file", args={}, tool_call_id="e2"),
        tool_def=ToolDefinition(name="shell_edit_file", description="edit"),
        args={},
        result="edited src/app.py (3 lines -> 4 lines)",
    )
    assert cap._runs["r-edit"].edits == 1

    mid = await cap.before_model_request(_ctx(8, limit=20, run_id="r-edit"), _req_ctx(tool_return=True))
    assert _user_texts(mid) == []


@pytest.mark.asyncio
async def test_turn_budget_adapts_to_read_only_spec_stage() -> None:
    cap = TurnBudget()
    await cap.before_run(_ctx(0, limit=14, run_id="r-spec"))

    first = await cap.before_model_request(_ctx(0, limit=14, run_id="r-spec"), _req_ctx(editable=False))
    assert any("14 read-only steps" in t for t in _user_texts(first))

    # Mid-turn never tells a read-only stage to call shell_edit_file.
    mid = await cap.before_model_request(_ctx(8, limit=14, run_id="r-spec"), _req_ctx(tool_return=True, editable=False))
    assert _user_texts(mid) == []

    # Low-budget tells it to write its Implementation Spec.
    low = await cap.before_model_request(_ctx(10, limit=14, run_id="r-spec"), _req_ctx(tool_return=True, editable=False))
    assert any("Implementation Spec" in t for t in _user_texts(low))


@pytest.mark.asyncio
async def test_turn_budget_verification_reserve_withholds_read_tools_until_run() -> None:
    cap = TurnBudget()
    await cap.before_run(_ctx(0, limit=20, run_id="r-res"))

    # Edit a file without running shell_run.
    await cap.after_tool_execute(
        _ctx(15, limit=20, run_id="r-res"),
        call=ToolCallPart(tool_name="shell_edit_file", args={}, tool_call_id="e1"),
        tool_def=ToolDefinition(name="shell_edit_file"),
        args={},
        result="edited app.py",
    )
    req_with_run = ModelRequestContext(
        model=SimpleNamespace(),  # type: ignore[arg-type]
        messages=[ModelRequest(parts=[ToolReturnPart(tool_name="shell_edit_file", content="edited app.py", tool_call_id="e1")])],
        model_settings=None,
        model_request_parameters=ModelRequestParameters(
            function_tools=[
                ToolDefinition(name="shell_read_file"),
                ToolDefinition(name="shell_grep_files"),
                ToolDefinition(name="shell_list_files"),
                ToolDefinition(name="shell_edit_file"),
                ToolDefinition(name="shell_run"),
            ]
        ),
    )
    # Inside verification reserve (remaining=4 <= 5): read/grep/list withheld, edit/run kept.
    narrowed = await cap.before_model_request(_ctx(16, limit=20, run_id="r-res"), req_with_run)
    advertised = {td.name for td in narrowed.model_request_parameters.function_tools}
    assert advertised == {"shell_edit_file", "shell_run"}
    assert any("Verification reserve" in t for t in _user_texts(narrowed))

    # Once shell_run runs, full read tools are restored for the fix loop.
    await cap.after_tool_execute(
        _ctx(17, limit=20, run_id="r-res"),
        call=ToolCallPart(tool_name="shell_run", args={"command": "pytest -q"}, tool_call_id="r1"),
        tool_def=ToolDefinition(name="shell_run"),
        args={},
        result="1 failed",
    )
    restored = await cap.before_model_request(_ctx(17, limit=20, run_id="r-res"), req_with_run)
    assert {td.name for td in restored.model_request_parameters.function_tools} == {
        "shell_read_file",
        "shell_grep_files",
        "shell_list_files",
        "shell_edit_file",
        "shell_run",
    }


@pytest.mark.asyncio
async def test_pass_budget_capability_warns_worker_on_final_pass_work_and_decide() -> None:
    cap = PassBudgetCapability(max_passes=3)

    def _turn_ctx(attempt: int, templates: list[str], requests: int = 0) -> Any:
        turn = {
            "record": {"cells": [{"values": {"attempt": attempt}}]},
            "templates": [{"message": m} for m in templates],
        }
        return SimpleNamespace(
            run_id="r-pass",
            usage=RunUsage(requests=requests),
            deps=SimpleNamespace(turn=turn),
        )

    # Non-final pass work: informs remaining passes; decide untouched.
    p1_work = await cap.before_model_request(_turn_ctx(1, ["Patch", "Checkpoint"]), _req_ctx())
    assert any("Pass 1 of 3: 2 fresh-context follow-up pass(es) remain" in t for t in _user_texts(p1_work))
    p1_decide = await cap.before_model_request(_turn_ctx(1, ["Patch", "Checkpoint"]), _req_ctx(structured=True))
    assert _user_texts(p1_decide) == ["Work now"]

    # Final pass work & decide: explicit Patch-not-Checkpoint directive.
    p3_work = await cap.before_model_request(_turn_ctx(3, ["Patch", "Checkpoint"]), _req_ctx())
    assert any("FINAL PASS (3 of 3)" in t and "do NOT send `Checkpoint`" in t for t in _user_texts(p3_work))
    p3_decide = await cap.before_model_request(_turn_ctx(3, ["Patch", "Checkpoint"]), _req_ctx(structured=True))
    assert any("FINAL PASS (3 of 3)" in t and "MUST choose `Patch`" in t for t in _user_texts(p3_decide))

    # Specifier turn (no Checkpoint template): concise pass label only.
    spec_work = await cap.before_model_request(_turn_ctx(3, ["Specified"]), _req_ctx(editable=False))
    assert any("[Pass 3 of 3.]" in t for t in _user_texts(spec_work))
    spec_decide = await cap.before_model_request(_turn_ctx(3, ["Specified"]), _req_ctx(structured=True, editable=False))
    assert _user_texts(spec_decide) == ["Work now"]
