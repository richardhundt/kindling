"""Ring 1 Pydantic AI capabilities for Kindling agent turns.

Capabilities wrap model requests and tool calls via Pydantic AI's
``AbstractCapability`` hook interface and are configured on ``AgentConfig``
entries via ``capabilities: [module:factory]`` (and hashed into ``harness_hash``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.tools import ToolDefinition

_EDIT_SUFFIXES = ("edit_file", "write_file")
_VERIFY_SUFFIXES = ("run",)
"""Tool-name suffixes that execute something in the workspace (``shell_run``)."""
_EXPLORATORY_SUFFIXES = ("read_file", "grep_files", "list_files")
"""Tool-name suffixes that only gather context; paused inside the verification reserve."""


@dataclass
class _RunBudgetState:
    edits: int = 0
    nudged_no_edits: bool = False
    nudged_low: bool = False
    steps: int = 0
    last_edit_step: int = 0
    last_verify_step: int = 0

    @property
    def unverified(self) -> bool:
        """Whether files were edited and nothing has been run in the workspace since."""
        return self.edits > 0 and self.last_verify_step < self.last_edit_step


def _narrow_tools(params: Any, tools: list[ToolDefinition]) -> Any:
    """Return request parameters advertising only *tools*, when the params object allows it.

    ``ModelRequestParameters`` has been a plain dataclass and a pydantic model across
    Pydantic AI releases, so try each replacement strategy and fall back to the
    untouched parameters (the caller still warns the model in the prompt).
    """
    try:
        return replace(params, function_tools=tools)
    except (TypeError, ValueError):
        pass
    copier = getattr(params, "model_copy", None)
    if callable(copier):
        try:
            return copier(update={"function_tools": tools})
        except (TypeError, ValueError):
            return params
    return params


class TurnBudget(AbstractCapability[Any]):
    """Tell the worker its step budget up front and nudge it before it runs out.

    Mirrors ``knap``'s turn-budget pattern without capping model thinking:
    - Request 1: appends the configured ``request_limit`` to the opening user turn.
    - Mid-turn (``>= no_edit_fraction`` of budget with 0 edits written): nudges
      the worker to transition from reading to editing and iterative testing.
    - Low-budget (``>= low_fraction`` of budget): nudges the worker to finish
      edits, run checks, inspect ``shell_changes``, and conclude cleanly.
    - Verification reserve (last ``_reserve(budget)`` steps): while edits are on
      disk that nothing has been run against since, the context-gathering tools
      (``*read_file``, ``*grep_files``, ``*list_files``) are withheld from the
      model and a reminder repeats on every request. Exploration cannot eat the
      steps a turn needs to run its checks, so a turn never ends on unverified
      edits with no budget left for the finish gate to bounce.

    Skips structured-output ``decide`` runs automatically. State is keyed by
    ``ctx.run_id`` so one capability instance is safe under concurrent turns.
    """

    def __init__(
        self,
        *,
        no_edit_fraction: float = 0.4,
        low_fraction: float = 0.75,
        min_no_edit_step: int = 8,
        verify_reserve_fraction: float = 0.25,
        verify_reserve_min: int = 3,
        verify_reserve_max: int = 6,
    ) -> None:
        self.no_edit_fraction = no_edit_fraction
        self.low_fraction = low_fraction
        self.min_no_edit_step = min_no_edit_step
        self.verify_reserve_fraction = verify_reserve_fraction
        self.verify_reserve_min = verify_reserve_min
        self.verify_reserve_max = verify_reserve_max
        self._runs: dict[str, _RunBudgetState] = {}

    def _reserve(self, budget: int) -> int:
        """Steps held back from exploration so the turn can always run its checks."""
        scaled = math.ceil(budget * self.verify_reserve_fraction)
        return max(self.verify_reserve_min, min(self.verify_reserve_max, scaled))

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
        state = self._state(ctx.run_id)
        state.steps += 1
        text = result if isinstance(result, str) else str(result)
        if call.tool_name.endswith(_EDIT_SUFFIXES):
            if not text.lstrip().startswith("error:"):
                state.edits += 1
                state.last_edit_step = state.steps
        elif call.tool_name.endswith(_VERIFY_SUFFIXES):
            state.last_verify_step = state.steps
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
        tools = list(request_context.model_request_parameters.function_tools)
        has_edit_tools = any(td.name.endswith(_EDIT_SUFFIXES) for td in tools)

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

        notices = [notice] if notice else []

        # Verification reserve: a turn that still has unverified edits on disk and
        # has reached its last few steps must not keep gathering context — hold the
        # exploratory tools back so the tail is spent running the checks.
        if has_edit_tools and state.unverified and remaining <= self._reserve(budget):
            kept = [td for td in tools if not td.name.endswith(_EXPLORATORY_SUFFIXES)]
            if kept and len(kept) < len(tools):
                request_context = replace(
                    request_context,
                    model_request_parameters=_narrow_tools(request_context.model_request_parameters, kept),
                )
            notices.append(
                f"[Verification reserve: {remaining} step(s) left and {state.edits} edit(s) nothing has run against yet. "
                "Context-gathering tools are paused: call `shell_run` with the targeted test command from your spec now, "
                "then fix what it reports and re-run until green.]"
            )

        if not notices or not request_context.messages:
            return request_context

        messages = list(request_context.messages)
        last = messages[-1]
        if isinstance(last, ModelRequest):
            messages[-1] = replace(last, parts=[*last.parts, *(UserPromptPart(content=one) for one in notices)])
        else:
            messages.append(ModelRequest(parts=[UserPromptPart(content=one) for one in notices]))
        return replace(request_context, messages=messages)


def turn_budget() -> TurnBudget:
    """Zero-arg factory for ``AgentConfig.capabilities`` (`kindling.capabilities:turn_budget`)."""
    return TurnBudget()


def _attempt_from_turn(turn: dict[str, Any]) -> int | None:
    record = turn.get("record") or {}
    for cell in record.get("cells") or []:
        values = cell.get("values") or {}
        attempt = values.get("attempt")
        if isinstance(attempt, int) and not isinstance(attempt, bool):
            return attempt
    return None


def _has_template(turn: dict[str, Any], message_name: str) -> bool:
    return any(isinstance(t, dict) and t.get("message") == message_name for t in (turn.get("templates") or ()))


class PassBudgetCapability(AbstractCapability[Any]):
    """Tell ``Work`` agents which pass they are on (``attempt`` of ``max_passes``).

    On the final pass (``attempt >= max_passes``) for a role that offers
    ``Checkpoint`` (``Work/worker``), injects an explicit directive during both
    ``work`` and ``decide`` so the worker submits ``Patch`` instead of ending
    the task as ``not_done`` via ``Checkpoint``.
    """

    def __init__(self, max_passes: int) -> None:
        self.max_passes = max(1, max_passes)

    async def before_model_request(
        self,
        ctx: RunContext[Any],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        if ctx.usage.requests != 0 or not request_context.messages:
            return request_context
        deps = getattr(ctx, "deps", None)
        turn = getattr(deps, "turn", None)
        if not isinstance(turn, dict):
            return request_context
        attempt = _attempt_from_turn(turn)
        if attempt is None:
            return request_context

        is_decide = request_context.model_request_parameters.output_object is not None
        has_checkpoint = _has_template(turn, "Checkpoint")
        is_final = attempt >= self.max_passes

        notice: str | None = None
        if is_decide:
            if has_checkpoint and is_final:
                notice = (
                    f"[FINAL PASS ({attempt} of {self.max_passes}): NO follow-up pass will open after this turn. "
                    "You MUST choose `Patch` so your committed changes are checked and reviewed — "
                    "choosing `Checkpoint` on the final pass ends the task as `not_done` without merging!]"
                )
        else:
            if has_checkpoint:
                if is_final:
                    notice = (
                        f"[FINAL PASS ({attempt} of {self.max_passes}): NO follow-up pass exists after this turn. "
                        "Finish and verify your edits, and submit `Patch` when deciding — do NOT send `Checkpoint`.]"
                    )
                else:
                    left = self.max_passes - attempt
                    notice = (
                        f"[Pass {attempt} of {self.max_passes}: {left} fresh-context follow-up pass(es) remain "
                        "if you need to `Checkpoint` partial progress and continue in a clean context.]"
                    )
            else:
                notice = f"[Pass {attempt} of {self.max_passes}.]"

        if not notice:
            return request_context
        messages = list(request_context.messages)
        last = messages[-1]
        if isinstance(last, ModelRequest):
            messages[-1] = replace(last, parts=[*last.parts, UserPromptPart(content=notice)])
        else:
            messages.append(ModelRequest(parts=[UserPromptPart(content=notice)]))
        return replace(request_context, messages=messages)
