"""Decomposed agent actors for Kindling (Ring 1 harness topology).

``SpecThenImplementActor`` splits a monolithic ``Work/worker`` turn across an
explicit context boundary:

1. **``spec`` (read-only):** explores the workspace with read-only tools and
   expands the task brief into a concise, line-referenced Implementation Spec.
   All raw exploration messages are then discarded.
2. **``implement`` (fresh context):** starts with a clean context containing
   only the task record and the Stage 1 Implementation Spec, with full edit and
   test tools, then hands its concise history to ``decide``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar, cast

from charter.engine.types import Transaction
from charter.model.protocol import Protocol
from firebox import Context, Plugin
from jinja2 import ChoiceLoader, FileSystemLoader
from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext, StructuredDict, capture_run_messages
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import Tool, ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, CombinedToolset, FilteredToolset
from pydantic_ai.usage import UsageLimits

from tinderbox.actors import AgentActor, Prompts, TurnContext
from tinderbox.actors.agent import ClosedToolset
from tinderbox.actors.observing import AgUi, Observe
from tinderbox.host import Actor
from tinderbox.runtime import AgentConfig, AgentRole, Runtime, Toolsets
from tinderbox.service import KnowledgeService

from kindling.capabilities import PassBudgetCapability
from kindling.hydration import KbHydrationCapability, render_ontology_summary
from kindling.skills import SkillCatalog
from kindling.slice import SliceDepthCapability, SliceInfo
from kindling.workshop import WorkshopInfo

_MUTATING_OR_EXEC_SUFFIXES = ("edit_file", "write_file", "run")

SPEC_STAGE_PROMPT = (
    "Stage 1 (Spec — read-only): do NOT modify any files. "
    "If a `specify` skill is listed in your catalog, call `skills_read('specify')` first. "
    "Locate the relevant code, specification/docs, and tests quickly with `shell_grep_files` "
    "and targeted `shell_read_file` slices (check `knowledge_neighbours` on `about` at most once). "
    "When ready, end with NO tool call and write a concise, concrete Implementation Spec covering:\n"
    "1. Target files & exact line ranges to change\n"
    "2. Exact code edits (functions, logic, edge cases)\n"
    "3. Any spec/doc rules or tests to update\n"
    "4. Exact pytest command to verify in `shell_run`"
)

SPEC_SYNTHESIS_PROMPT = (
    "Your read-only exploration budget for Stage 1 is complete and tools are closed. "
    "Distill everything you found into the concise Implementation Spec right now "
    "(1. Target files & line ranges, 2. Exact code edits, 3. Doc/rule/test updates, 4. Exact pytest command) "
    "so Stage 2 can implement it directly in a fresh context."
)

IMPLEMENT_STAGE_PROMPT = (
    "Stage 2 (Implement — fresh context): the Implementation Spec above was prepared for this task. "
    "If `implement-and-verify` is in your skill catalog, you may read it via `skills_read('implement-and-verify')`. "
    "Do NOT re-read the whole repository. Read only the exact line ranges you are about to modify, "
    "apply the edits with `shell_edit_file` (or `shell_write_file` for new files), run the targeted tests "
    "with `shell_run`, fix any failures, inspect `shell_changes`, and finish with a short summary (no tool call)."
)


def _is_read_only_tool(_ctx: RunContext[TurnContext], tool_def: ToolDefinition) -> bool:
    return not tool_def.name.endswith(_MUTATING_OR_EXEC_SUFFIXES)


def _with_request_limit(limits: UsageLimits, request_limit: int | None) -> UsageLimits:
    return replace(limits, request_limit=request_limit)


class KindlingPrompts(Prompts):
    """``Prompts`` loader that layers Kindling shared defaults between role overrides and Tinderbox defaults."""

    def __init__(
        self,
        *,
        directory: str | Path | None = None,
        defaults_dir: str | Path | None = None,
        templates: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(directory=directory, templates=templates)
        if defaults_dir is not None and Path(defaults_dir).is_dir():
            assert isinstance(self.environment.loader, ChoiceLoader)
            loaders = list(self.environment.loader.loaders)
            loaders.insert(-1, FileSystemLoader(str(defaults_dir)))
            self.environment.loader = ChoiceLoader(loaders)


class SupplyOnlyAgentActor(AgentActor):
    """``AgentActor`` that populates fixed protocol headers deterministically and uses a flat XGrammar-safe decide schema.

    Instead of passing a list of transaction schemas to ``NativeOutput`` (which
    causes Pydantic AI to wrap multi-offer unions in an undocumented
    ``{"result": {"kind": ..., "data": ...}}`` envelope) and asking the model to
    echo ``protocol`` hashes and ``keys``, this actor asks ONLY for:

        {"decision": {"message": "<offer.label>", "out": {<supply fields>}}}

    ``validate_decision`` then stamps ``offer.copy`` (``protocol``, ``message``,
    ``keys``) deterministically and validates the full ``Transaction`` through
    Charter's engine.
    """

    def build_output_spec(self, context: TurnContext) -> NativeOutput[Any]:
        """Build a single strict-compatible ``StructuredDict`` over ``offer.label`` + ``self.schemas.supply(template)``."""
        branches = [
            {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "const": offer.label},
                    "out": self.schemas.supply(template),
                },
                "required": ["message", "out"],
                "additionalProperties": False,
            }
            for offer, template in zip(context.offers, context.turn["templates"])
        ]
        decision_schema: dict[str, Any] = branches[0] if len(branches) == 1 else {"anyOf": branches}
        root_schema: dict[str, Any] = {
            "type": "object",
            "properties": {"decision": decision_schema},
            "required": ["decision"],
            "additionalProperties": False,
        }
        return NativeOutput(StructuredDict(root_schema, name="decision"), name="decision")

    def validate_decision(self, ctx: RunContext[TurnContext], payload: dict[str, Any]) -> Transaction:
        """Assemble the full Charter ``Transaction`` from ``payload['decision']`` and validate via the engine."""
        context = ctx.deps
        turn = context.turn
        inner = payload.get("decision") if isinstance(payload, dict) else None
        if not isinstance(inner, dict) or set(inner) != {"message", "out"}:
            raise ModelRetry(
                self.prompts.refused(
                    context,
                    'expected {"decision": {"message": "<offer>", "out": {...}}} with no extra fields',
                )
            )
        label = inner.get("message")
        by_label = {offer.label: offer for offer in context.offers}
        offer = by_label.get(label) if isinstance(label, str) else None
        if offer is None:
            valid = ", ".join(by_label)
            raise ModelRetry(
                self.prompts.refused(
                    context,
                    f"unknown message {label!r}; choose one of: {valid}",
                )
            )
        out_values = inner.get("out")
        if not isinstance(out_values, dict):
            raise ModelRetry(self.prompts.refused(context, '"out" must be a JSON object'))
        transaction: dict[str, Any] = {
            "protocol": offer.copy["protocol"],
            "message": offer.copy["message"],
            "keys": dict(offer.copy["keys"]),
            "out": out_values,
        }
        outcome = self.engine.decide(turn["record"], transaction)
        if outcome["outcome"] != "accepted":
            raise ModelRetry(
                self.prompts.refused(
                    context,
                    "the engine does not accept it: " + json.dumps(outcome, ensure_ascii=False, sort_keys=True),
                )
            )
        return cast(Transaction, transaction)


class SpecThenImplementActor(SupplyOnlyAgentActor):
    """Two-stage ``AgentActor`` separating read-only spec expansion from fresh-context implementation."""

    def __init__(
        self,
        protocol: Protocol,
        model: Model | str,
        *,
        spec_limit: int = 14,
        brief: str = "",
        instructions: Mapping[str, str] | None = None,
        prompts: Prompts | None = None,
        tools: Sequence[Tool[TurnContext] | Callable[..., Any]] = (),
        toolsets: Sequence[AbstractToolset[TurnContext]] | Callable[[], Sequence[AbstractToolset[TurnContext]]] = (),
        limits: UsageLimits | None = None,
        attempts: int = 3,
        settings: ModelSettings | None = None,
        observe: Observe | None = None,
        events: AgUi | None = None,
        capabilities: Sequence[AbstractCapability[TurnContext]] = (),
        harness: Mapping[str, Any] | Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        super().__init__(
            protocol,
            model,
            brief=brief,
            instructions=instructions,
            prompts=prompts,
            tools=tools,
            toolsets=toolsets,
            limits=limits,
            attempts=attempts,
            settings=settings,
            observe=observe,
            events=events,
            capabilities=capabilities,
            harness=harness,
        )
        self.spec_limit = max(2, spec_limit)

    def _stage_limits(self) -> tuple[UsageLimits, UsageLimits]:
        total = self.limits.request_limit
        if total is None:
            return _with_request_limit(self.limits, self.spec_limit), _with_request_limit(self.limits, None)
        spec_n = min(self.spec_limit, max(2, total // 2))
        impl_n = max(2, total - spec_n)
        return _with_request_limit(self.limits, spec_n), _with_request_limit(self.limits, impl_n)

    def _read_only_toolsets(self, context: TurnContext) -> list[AbstractToolset[TurnContext]] | None:
        if not context.toolsets:
            return None
        return [FilteredToolset(ts, _is_read_only_tool) for ts in context.toolsets]

    async def _synthesize_spec(self, context: TurnContext, history: Sequence[ModelMessage]) -> str:
        """Produce a concise Implementation Spec in one tool-less call when Stage 1 hits its step cap."""
        synth_agent: Agent[TurnContext, str] = Agent(
            self.model,
            output_type=str,
            deps_type=TurnContext,
            instructions=self._instructions,
            toolsets=[ClosedToolset(CombinedToolset(list(context.toolsets)), self.prompts)] if context.tools else None,
            model_settings=ModelSettings(**{**(self.settings or {}), "tool_choice": "none"}),
        )
        result = await self.run_step(
            synth_agent,
            context,
            "spec_summary",
            SPEC_SYNTHESIS_PROMPT,
            message_history=list(history),
            usage_limits=_with_request_limit(self.limits, 2),
        )
        return str(result.output).strip()

    async def work(self, context: TurnContext) -> list[ModelMessage]:
        """Run Stage 1 (read-only ``spec``), discard exploration history, then run Stage 2 (fresh-context ``implement``)."""
        if self.limits.request_limit == 0:
            return []

        spec_limits, impl_limits = self._stage_limits()
        turn_text = self.prompts.turn(context)

        # -- Stage 1: read-only research & spec expansion ------------------------------
        spec_text = ""
        with capture_run_messages() as spec_messages:
            try:
                spec_result = await self.run_step(
                    self.worker,
                    context,
                    "spec",
                    turn_text + "\n\n" + SPEC_STAGE_PROMPT,
                    usage_limits=spec_limits,
                    toolsets=self._read_only_toolsets(context),
                )
                spec_text = str(spec_result.output).strip()
            except UsageLimitExceeded:
                trimmed = self.trim_incomplete_messages(spec_messages)
                if not any(isinstance(msg, ModelResponse) for msg in trimmed):
                    raise
                spec_text = await self._synthesize_spec(context, trimmed)

        # -- Stage 2: fresh-context implementation & verification ----------------------
        impl_prompt = (
            f"{turn_text}\n\n"
            f"## Implementation Spec (from Stage 1)\n\n{spec_text}\n\n"
            f"## Implement and Verify\n\n{IMPLEMENT_STAGE_PROMPT}"
        )
        with capture_run_messages() as impl_messages:
            try:
                await self.run_step(
                    self.worker,
                    context,
                    "implement",
                    impl_prompt,
                    usage_limits=impl_limits,
                    toolsets=list(context.toolsets) or None,
                )
            except UsageLimitExceeded:
                trimmed = self.trim_incomplete_messages(impl_messages)
                if not any(isinstance(msg, ModelResponse) for msg in trimmed):
                    raise
        return self.trim_incomplete_messages(impl_messages)


def _filter_redundant_tools(
    toolsets: Sequence[AbstractToolset[TurnContext]],
    *,
    hide_names: frozenset[str],
) -> list[AbstractToolset[TurnContext]]:
    if not hide_names:
        return list(toolsets)

    def _allow(_ctx: RunContext[TurnContext], tool_def: ToolDefinition) -> bool:
        return tool_def.name not in hide_names

    return [FilteredToolset(ts, _allow) for ts in toolsets]


def _has_knowledge_toolset(toolsets: Toolsets, role: str) -> bool:
    for ts in toolsets.of(role):
        tools = getattr(ts, "tools", None)
        if isinstance(tools, Mapping) and any(str(name).startswith("knowledge_") for name in tools):
            return True
    return False


class SkillAwareAgentRole(AgentRole):
    """``AgentRole`` subclass using ``SupplyOnlyAgentActor``, ``KindlingPrompts``,
    ``SkillCatalog`` indexing, and ``KbHydrationCapability``.
    """

    needs = (Runtime, Toolsets, SkillCatalog, KnowledgeService, WorkshopInfo)
    kind: ClassVar[type[AgentActor]] = SupplyOnlyAgentActor

    def prompts(self, root: Path) -> Prompts:
        """Load role-specific prompts layered over Kindling shared supply-only defaults."""
        directory = (Path(self.config.prompts) if Path(self.config.prompts).is_absolute() else root / self.config.prompts) if self.config.prompts is not None else None
        candidates: list[Path] = []
        if directory is not None:
            candidates.append(directory.parent / "_defaults")
        candidates.append(root / "prompts" / "_defaults")
        candidates.append(Path(__file__).resolve().parents[2] / "prompts" / "_defaults")
        defaults_dir = next((c for c in candidates if c.is_dir()), None)
        return KindlingPrompts(directory=directory, defaults_dir=defaults_dir)

    def _hidden_tool_names(self, catalog: SkillCatalog, *, has_kb_tools: bool) -> frozenset[str]:
        # Tier-0 ontology schema is already injected into the brief whenever KB tools
        # are offered; hiding zero-arg `knowledge_types` prevents redundant schema probes.
        hidden: set[str] = {"knowledge_types"}
        if not catalog.for_role(self.config.role):
            hidden.update({"skills_list", "skills_read"})
        return frozenset(hidden)

    def _effective_brief(self, catalog: SkillCatalog, *, ontology: Any | None = None, has_kb_tools: bool = True) -> str:
        parts: list[str] = []
        if self.config.brief:
            parts.append(self.config.brief)
        skills = catalog.for_role(self.config.role)
        if skills:
            listing = "\n".join(f"- `{s.name}`: {s.description}" for s in skills)
            parts.append(f"Available procedural skills (call `skills_read(name)` to load full instructions):\n{listing}")
        if has_kb_tools and ontology is not None:
            kb_schema = render_ontology_summary(ontology)
            if kb_schema:
                parts.append(kb_schema)
        return "\n\n".join(parts)

    def actor(self, ctx: Context, protocol: Protocol, role: str) -> Actor:
        config = self.config
        toolsets = ctx.get(Toolsets)
        catalog = ctx.get(SkillCatalog)
        knowledge = ctx.get(KnowledgeService)
        workshop = ctx.get(WorkshopInfo)
        prompts = self.prompts(ctx.root)
        effective_settings = dict(config.settings)
        if config.limits.max_tokens is not None and "max_tokens" not in effective_settings:
            effective_settings["max_tokens"] = config.limits.max_tokens
        has_kb = _has_knowledge_toolset(toolsets, config.role)
        hide_names = self._hidden_tool_names(catalog, has_kb_tools=has_kb)
        caps = [*self.capabilities(ctx), KbHydrationCapability(knowledge), PassBudgetCapability(workshop.passes)]
        return self.kind(
            protocol,
            self.model(),
            brief=self._effective_brief(catalog, ontology=knowledge.knowledge.ontology, has_kb_tools=has_kb),
            instructions=config.instructions,
            prompts=prompts,
            toolsets=lambda: _filter_redundant_tools(toolsets.of(config.role), hide_names=hide_names),
            limits=config.limits.usage_limits(),
            attempts=config.attempts,
            settings=cast(ModelSettings, effective_settings) if effective_settings else None,
            observe=ctx.get(Runtime).emit_agent_event,
            capabilities=caps,
            harness=lambda: self.harness_metadata(toolsets, prompts),
        )


class SliceAwareAgentRole(SkillAwareAgentRole):
    """``SkillAwareAgentRole`` extended with ``SliceDepthCapability`` for ``Slice/specifier``, ``Slice/worker``, and ``Slice/reducer``."""

    needs = (Runtime, Toolsets, SkillCatalog, KnowledgeService, WorkshopInfo, SliceInfo)

    def _hidden_tool_names(self, catalog: SkillCatalog, *, has_kb_tools: bool) -> frozenset[str]:
        hidden = set(super()._hidden_tool_names(catalog, has_kb_tools=has_kb_tools))
        # Phase-matched skills (`when:` non-empty) are pushed deterministically on req 0.
        # If no pull-only skills remain for this role, hide `skills_list` / `skills_read`
        # so zero-arg catalog tools cannot trigger end-of-work reflex calls.
        pull_skills = [s for s in catalog.for_role(self.config.role) if not s.when]
        if not pull_skills:
            hidden.update({"skills_list", "skills_read"})
        else:
            hidden.add("skills_list")
        return frozenset(hidden)

    def _effective_brief(self, catalog: SkillCatalog, *, ontology: Any | None = None, has_kb_tools: bool = True) -> str:
        # Phase-matched skills (`when:` non-empty) are pushed deterministically by
        # `SliceDepthCapability` on request 0; only advertise pull-only skills here.
        parts: list[str] = []
        if self.config.brief:
            parts.append(self.config.brief)
        skills = [s for s in catalog.for_role(self.config.role) if not s.when]
        if skills:
            listing = "\n".join(f"- `{s.name}`: {s.description}" for s in skills)
            parts.append(f"Available procedural skills (call `skills_read(name)` to load full instructions):\n{listing}")
        if has_kb_tools and ontology is not None:
            kb_schema = render_ontology_summary(ontology)
            if kb_schema:
                parts.append(kb_schema)
        return "\n\n".join(parts)

    def actor(self, ctx: Context, protocol: Protocol, role: str) -> Actor:
        config = self.config
        toolsets = ctx.get(Toolsets)
        catalog = ctx.get(SkillCatalog)
        knowledge = ctx.get(KnowledgeService)
        workshop = ctx.get(WorkshopInfo)
        slice_info = ctx.get(SliceInfo)
        prompts = self.prompts(ctx.root)
        effective_settings = dict(config.settings)
        if config.limits.max_tokens is not None and "max_tokens" not in effective_settings:
            effective_settings["max_tokens"] = config.limits.max_tokens
        has_kb = _has_knowledge_toolset(toolsets, config.role)
        hide_names = self._hidden_tool_names(catalog, has_kb_tools=has_kb)
        caps = [
            *self.capabilities(ctx),
            KbHydrationCapability(knowledge),
            SliceDepthCapability(slice_info, catalog=catalog, role=config.role, workshop=workshop),
        ]
        return self.kind(
            protocol,
            self.model(),
            brief=self._effective_brief(catalog, ontology=knowledge.knowledge.ontology, has_kb_tools=has_kb),
            instructions=config.instructions,
            prompts=prompts,
            toolsets=lambda: _filter_redundant_tools(toolsets.of(config.role), hide_names=hide_names),
            limits=config.limits.usage_limits(),
            attempts=config.attempts,
            settings=cast(ModelSettings, effective_settings) if effective_settings else None,
            observe=ctx.get(Runtime).emit_agent_event,
            capabilities=caps,
            harness=lambda: self.harness_metadata(toolsets, prompts),
        )


class SpecThenImplementConfig(AgentConfig):
    """Configuration for ``SpecThenImplementRole``, adding ``spec_limit``."""

    spec_limit: int = 14
    """Maximum tool-calling steps allocated to Stage 1 (read-only spec expansion)."""


class SpecThenImplementRole(AgentRole, Plugin[SpecThenImplementConfig]):
    """Firebox plugin binding ``SpecThenImplementActor`` and injecting the skill catalog into its brief."""

    needs = (Runtime, Toolsets, SkillCatalog)
    kind: ClassVar[type[AgentActor]] = SpecThenImplementActor
    config: SpecThenImplementConfig  # type: ignore[assignment]

    def _effective_brief(self, catalog: SkillCatalog) -> str:
        skills = catalog.for_role(self.config.role)
        if not skills:
            return self.config.brief
        listing = "\n".join(f"- `{s.name}`: {s.description}" for s in skills)
        block = f"Available procedural skills (call `skills_read(name)` to load full instructions):\n{listing}"
        return f"{self.config.brief}\n\n{block}" if self.config.brief else block

    def actor(self, ctx: Context, protocol: Protocol, role: str) -> Actor:
        config = self.config
        toolsets = ctx.get(Toolsets)
        catalog = ctx.get(SkillCatalog)
        prompts = self.prompts(ctx.root)
        effective_settings = dict(config.settings)
        if config.limits.max_tokens is not None and "max_tokens" not in effective_settings:
            effective_settings["max_tokens"] = config.limits.max_tokens
        return SpecThenImplementActor(
            protocol,
            self.model(),
            spec_limit=config.spec_limit,
            brief=self._effective_brief(catalog),
            instructions=config.instructions,
            prompts=prompts,
            toolsets=lambda: toolsets.of(config.role),
            limits=config.limits.usage_limits(),
            attempts=config.attempts,
            settings=cast(ModelSettings, effective_settings) if effective_settings else None,
            observe=ctx.get(Runtime).emit_agent_event,
            capabilities=self.capabilities(ctx),
            harness=lambda: self.harness_metadata_with_spec(toolsets, prompts),
        )

    def harness_metadata_with_spec(self, toolsets: Toolsets, prompts: Prompts) -> dict[str, Any]:
        meta = self.harness_metadata(toolsets, prompts)
        # Fold `spec_limit` into the canonical hash so budget splits are tracked distinctly.
        extra = json.dumps({"base": meta["harness_hash"], "spec_limit": self.config.spec_limit}, sort_keys=True).encode("utf-8")
        meta["harness_hash"] = f"sha256:{hashlib.sha256(extra).hexdigest()}"
        meta["spec_limit"] = self.config.spec_limit
        return meta
