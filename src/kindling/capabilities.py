"""Ring 1 Pydantic AI capabilities for Kindling agent turns.

Capabilities wrap model requests and tool calls via Pydantic AI's
``AbstractCapability`` hook interface and are configured on ``AgentConfig``
entries via ``capabilities: [module:factory]`` (and hashed into ``harness_hash``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.tools import ToolDefinition

_EDIT_SUFFIXES = ("edit_file", "write_file")


@dataclass
class _RunBudgetState:
    edits: int = 0
    nudged_no_edits: bool = False
    nudged_low: bool = False


class TurnBudget(AbstractCapability[Any]):
    """Tell the worker its step budget up front and nudge it before it runs out.

    Mirrors ``knap``'s turn-budget pattern without capping model thinking:
    - Request 1: appends the configured ``request_limit`` to the opening user turn.
    - Mid-turn (``>= no_edit_fraction`` of budget with 0 edits written): nudges
      the worker to transition from reading to editing and iterative testing.
    - Low-budget (``>= low_fraction`` of budget): nudges the worker to finish
      edits, run checks, inspect ``shell_changes``, and conclude cleanly.

    Skips structured-output ``decide`` runs automatically. State is keyed by
    ``ctx.run_id`` so one capability instance is safe under concurrent turns.
    """

    def __init__(
        self,
        *,
        no_edit_fraction: float = 0.4,
        low_fraction: float = 0.75,
        min_no_edit_step: int = 8,
    ) -> None:
        self.no_edit_fraction = no_edit_fraction
        self.low_fraction = low_fraction
        self.min_no_edit_step = min_no_edit_step
        self._runs: dict[str, _RunBudgetState] = {}

    def _state(self, run_id: str | None) -> _RunBudgetState:
        key = run_id or "__default__"
        state = self._runs.get(key)
        if state is None:
            state = _RunBudgetState()
            self._runs[key] = state
        return state

    async def before_run(self, ctx: RunContext[Any]) -> None:
        key = ctx.run_id or "__default__"
        self._runs[key] = _RunBudgetState()

    async def after_run(self, ctx: RunContext[Any], *, result: Any) -> Any:
        key = ctx.run_id or "__default__"
        self._runs.pop(key, None)
        return result

    async def after_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        result: Any,
    ) -> Any:
        if call.tool_name.endswith(_EDIT_SUFFIXES):
            text = result if isinstance(result, str) else str(result)
            if not text.lstrip().startswith("error:"):
                self._state(ctx.run_id).edits += 1
        return result

    async def before_model_request(
        self,
        ctx: RunContext[Any],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        # Skip the structured-output `decide` stage; budget applies to `work`.
        if request_context.model_request_parameters.output_object is not None:
            return request_context

        limits = getattr(ctx, "usage_limits", None)
        budget = getattr(limits, "request_limit", None)
        if not isinstance(budget, int) or budget <= 1:
            return request_context

        used = ctx.usage.requests
        remaining = max(0, budget - used)
        state = self._state(ctx.run_id)
        has_edit_tools = any(
            td.name.endswith(_EDIT_SUFFIXES) for td in request_context.model_request_parameters.function_tools
        )

        notice: str | None = None
        if used == 0:
            if has_edit_tools:
                notice = (
                    f"[Turn budget: {budget} tool-calling steps for this work turn. "
                    "Read selectively, switch to shell_edit_file early, and leave steps to run tests and inspect shell_changes.]"
                )
            else:
                notice = (
                    f"[Turn budget: {budget} read-only steps for this spec stage. "
                    "Locate the exact files, line numbers, docs/rules, and test command, then write a concise Implementation Spec with no tool call.]"
                )
        else:
            low_threshold = max(budget - 6, int(budget * self.low_fraction))
            no_edit_threshold = min(low_threshold - 1, max(self.min_no_edit_step, int(budget * self.no_edit_fraction)))
            if used >= low_threshold and not state.nudged_low:
                state.nudged_low = True
                if has_edit_tools:
                    notice = (
                        f"[Budget low: {used}/{budget} steps used ({remaining} remaining). "
                        "Finish edits now, run tests via shell_run, inspect shell_changes, and wrap up with a concise summary (no tool call).]"
                    )
                else:
                    notice = (
                        f"[Budget low: {used}/{budget} steps used ({remaining} remaining). "
                        "Stop exploring and write your concise Implementation Spec now with no tool call.]"
                    )
            elif has_edit_tools and state.edits == 0 and used >= no_edit_threshold and not state.nudged_no_edits:
                state.nudged_no_edits = True
                notice = (
                    f"[Budget update: {used}/{budget} steps used ({remaining} remaining) and 0 files edited so far. "
                    "Stop broad exploration, apply your changes with shell_edit_file now, and verify iteratively via shell_run.]"
                )

        if notice is None or not request_context.messages:
            return request_context

        messages = list(request_context.messages)
        last = messages[-1]
        if isinstance(last, ModelRequest):
            messages[-1] = replace(last, parts=[*last.parts, UserPromptPart(content=notice)])
        else:
            messages.append(ModelRequest(parts=[UserPromptPart(content=notice)]))
        return replace(request_context, messages=messages)


def turn_budget() -> TurnBudget:
    """Zero-arg factory for ``AgentConfig.capabilities`` (`kindling.capabilities:turn_budget`)."""
    return TurnBudget()
