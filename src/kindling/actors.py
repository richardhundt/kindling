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
from typing import Any, ClassVar, cast

from charter.model.protocol import Protocol
from firebox import Context, Plugin
from pydantic_ai import Agent, RunContext, capture_run_messages
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import Tool, ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, CombinedToolset, FilteredToolset
from pydantic_ai.usage import UsageLimits

from tinderbox.actors import AgentActor, MemoryStore, Prompts, RoleDirectory, TurnContext
from tinderbox.actors.agent import ClosedToolset
from tinderbox.actors.observing import AgUi, Observe
from tinderbox.host import Actor
from tinderbox.runtime import AgentConfig, AgentRole, Runtime, Toolsets
from tinderbox.service import KnowledgeService

from kindling.capabilities import PassBudgetCapability
from kindling.hydration import KbHydrationCapability, render_ontology_summary
from kindling.skills import SkillCatalog, SkillHydrationCapability
from kindling.slice import SliceDepthCapability, SliceInfo
from kindling.workshop import WorkshopInfo

ContinuableAgentActor = AgentActor
"""Backward-compatible alias: ``tinderbox.actors.AgentActor`` now supports ``goldfish | enactment | elephant`` natively."""
KindlingAgentConfig = AgentConfig
"""Backward-compatible alias: ``tinderbox.runtime.AgentConfig`` now carries ``role_card`` and ``memory`` natively."""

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


EXPLORE_STAGE_PROMPT = (
    "Stage 1 (Explore Solution Space — read-only): do NOT modify any files. "
    "If an `explore` skill is listed in your catalog, call `skills_read('explore')` first. "
    "Use `shell_grep_files` repo-wide to locate ALL sibling/parallel implementations of the target interface, "
    "inspect neighbouring conventions/constants/side-effects via `shell_read_file`, and call `shell_list_files` "
    "on affected test directories to inventory ALL related test files and protected existing assertions. "
    "When ready, stop calling tools and output the 4-section Solution-Space Dossier "
    "(1. All Affected Files & Sibling Implementations, 2. Neighbouring Conventions/Constants/Side-Effects, "
    "3. Full Test Inventory & Protected Existing Assertions, 4. Concrete Implementation Checklist for Stage 2)."
)

EXPLORE_SYNTHESIS_PROMPT = (
    "Your read-only exploration budget for Stage 1 is complete and tools are closed. "
    "Distill everything you discovered into the 4-section Solution-Space Dossier right now "
    "(1. All Affected Files & Sibling Implementations, 2. Neighbouring Conventions/Constants/Side-Effects, "
    "3. Full Test Inventory & Protected Existing Assertions, 4. Concrete Implementation Checklist) "
    "so Stage 2 can implement and verify cleanly in a fresh context."
)

EXPLORE_IMPLEMENT_STAGE_PROMPT = (
    "Stage 2 (Implement & Verify — fresh context): the Problem-Space Specification (`spec`) and "
    "Solution-Space Dossier above were prepared for this task. "
    "If `implement-and-verify` is in your skill catalog, you may read it via `skills_read('implement-and-verify')`. "
    "Implement the complete minimal fix across ALL affected files and sibling implementations in the dossier, "
    "NEVER modify or weaken protected existing regression tests unless the brief explicitly requests changing that behavior, "
    "run the full affected test suite via `shell_run`, inspect `shell_changes()`, and finish with a short summary (no tool call)."
)


def _is_read_only_tool(_ctx: RunContext[TurnContext], tool_def: ToolDefinition) -> bool:
    return not tool_def.name.endswith(_MUTATING_OR_EXEC_SUFFIXES)


def _with_request_limit(limits: UsageLimits, request_limit: int | None) -> UsageLimits:
    return replace(limits, request_limit=request_limit)


class SpecThenImplementActor(AgentActor):
    """Two-stage ``AgentActor`` separating read-only spec expansion from fresh-context implementation."""

    def __init__(
        self,
        protocol: Protocol,
        model: Model | str,
        *,
        spec_limit: int = 14,
        stage1_name: str = "spec",
        stage1_prompt: str = SPEC_STAGE_PROMPT,
        stage1_synth_prompt: str = SPEC_SYNTHESIS_PROMPT,
        stage2_heading: str = "Implementation Spec (from Stage 1)",
        stage2_prompt: str = IMPLEMENT_STAGE_PROMPT,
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
        self.stage1_name = stage1_name
        self.stage1_prompt = stage1_prompt
        self.stage1_synth_prompt = stage1_synth_prompt
        self.stage2_heading = stage2_heading
        self.stage2_prompt = stage2_prompt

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
            f"{self.stage1_name}_summary",
            self.stage1_synth_prompt,
            message_history=list(history),
            usage_limits=_with_request_limit(self.limits, 2),
        )
        return str(result.output).strip()

    async def work(self, context: TurnContext) -> list[ModelMessage]:
        """Run Stage 1 (read-only), discard exploration history, then run Stage 2 (fresh-context ``implement``)."""
        if self.limits.request_limit == 0:
            return []

        spec_limits, impl_limits = self._stage_limits()
        turn_text = self.prompts.turn(context)

        # -- Stage 1: read-only research & cartography ---------------------------------
        spec_text = ""
        with capture_run_messages() as spec_messages:
            try:
                spec_result = await self.run_step(
                    self.worker,
                    context,
                    self.stage1_name,
                    turn_text + "\n\n" + self.stage1_prompt,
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
            f"## {self.stage2_heading}\n\n{spec_text}\n\n"
            f"## Implement and Verify\n\n{self.stage2_prompt}"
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
    """``AgentRole`` subclass adding ``SkillCatalog``, ``KbHydrationCapability``, and ``PassBudgetCapability``."""

    needs = (Runtime, Toolsets, RoleDirectory, MemoryStore, SkillCatalog, KnowledgeService, WorkshopInfo)
    kind: ClassVar[type[AgentActor]] = AgentActor

    def _hidden_tool_names(self, catalog: SkillCatalog, *, has_kb_tools: bool) -> frozenset[str]:
        # Tier-0 ontology schema is already injected into the brief whenever KB tools
        # are offered; hiding zero-arg `knowledge_types` prevents redundant schema probes.
        # Likewise hide `skills_list`/`skills_read` when every skill for this role is
        # already pre-hydrated (`when: [always]`) so the agent never wastes a turn re-reading it.
        hidden: set[str] = {"knowledge_types"}
        if not catalog.pull_for(self.config.role):
            hidden.update({"skills_list", "skills_read"})
        return frozenset(hidden)

    def _effective_brief(self, catalog: SkillCatalog, *, ontology: Any | None = None, has_kb_tools: bool = True) -> str:
        parts: list[str] = []
        if self.config.brief:
            parts.append(self.config.brief)
        skills = catalog.pull_for(self.config.role)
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
        directory = ctx.get(RoleDirectory)
        memory_store = ctx.get(MemoryStore)
        prompts = self.prompts(ctx.root)
        effective_settings = dict(config.settings)
        if config.limits.max_tokens is not None and "max_tokens" not in effective_settings:
            effective_settings["max_tokens"] = config.limits.max_tokens
        has_kb = _has_knowledge_toolset(toolsets, config.role)
        hide_names = self._hidden_tool_names(catalog, has_kb_tools=has_kb)
        caps = [
            *self.capabilities(ctx),
            SkillHydrationCapability(catalog, config.role),
            KbHydrationCapability(knowledge),
            PassBudgetCapability(workshop.passes),
        ]
        return self.kind(
            protocol,
            self.model(),
            memory=config.memory,
            memory_store=memory_store,
            session_field=config.session_field,
            max_history_messages=config.max_history_messages,
            compactor=self.compactor(),
            message_tools=config.message_tools,
            brief=self._effective_brief(catalog, ontology=knowledge.knowledge.ontology, has_kb_tools=has_kb),
            instructions=config.instructions,
            prompts=prompts,
            toolsets=lambda: _filter_redundant_tools(toolsets.of(config.role), hide_names=hide_names),
            limits=config.limits.usage_limits(),
            attempts=config.attempts,
            settings=cast(ModelSettings, effective_settings) if effective_settings else None,
            observe=ctx.get(Runtime).emit_agent_event,
            capabilities=caps,
            harness=lambda: self.harness_metadata(toolsets, prompts, protocol=protocol, directory=directory),
        )


class SliceAwareAgentRole(SkillAwareAgentRole):
    """``SkillAwareAgentRole`` extended with ``SliceDepthCapability`` for ``Slice/specifier``, ``Slice/worker``, and ``Slice/reducer``."""

    needs = (Runtime, Toolsets, RoleDirectory, MemoryStore, SkillCatalog, KnowledgeService, WorkshopInfo, SliceInfo)

    def _hidden_tool_names(self, catalog: SkillCatalog, *, has_kb_tools: bool) -> frozenset[str]:
        hidden = set(super()._hidden_tool_names(catalog, has_kb_tools=has_kb_tools))
        pull_skills = [s for s in catalog.for_role(self.config.role) if not s.when]
        if not pull_skills:
            hidden.update({"skills_list", "skills_read"})
        else:
            hidden.add("skills_list")
        return frozenset(hidden)

    def _effective_brief(self, catalog: SkillCatalog, *, ontology: Any | None = None, has_kb_tools: bool = True) -> str:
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
        directory = ctx.get(RoleDirectory)
        memory_store = ctx.get(MemoryStore)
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
            memory=config.memory,
            memory_store=memory_store,
            session_field=config.session_field,
            max_history_messages=config.max_history_messages,
            compactor=self.compactor(),
            message_tools=config.message_tools,
            brief=self._effective_brief(catalog, ontology=knowledge.knowledge.ontology, has_kb_tools=has_kb),
            instructions=config.instructions,
            prompts=prompts,
            toolsets=lambda: _filter_redundant_tools(toolsets.of(config.role), hide_names=hide_names),
            limits=config.limits.usage_limits(),
            attempts=config.attempts,
            settings=cast(ModelSettings, effective_settings) if effective_settings else None,
            observe=ctx.get(Runtime).emit_agent_event,
            capabilities=caps,
            harness=lambda: self.harness_metadata(toolsets, prompts, protocol=protocol, directory=directory),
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


class ExploreThenImplementConfig(AgentConfig):
    """Configuration for ``ExploreThenImplementRole``, adding ``explore_limit``."""

    explore_limit: int = 12
    """Maximum tool-calling steps allocated to Stage 1 (read-only solution-space cartography)."""


class ExploreThenImplementRole(SkillAwareAgentRole, Plugin[ExploreThenImplementConfig]):
    """``SkillAwareAgentRole`` splitting ``Work/worker`` into a read-only ``Explorer`` Goldfish
    (Stage 1: repo-wide sibling/convention/test cartography) followed by a fresh-context
    ``Implementer`` Goldfish (Stage 2: edit + ``shell_run`` verification)."""

    needs = (Runtime, Toolsets, RoleDirectory, MemoryStore, SkillCatalog, KnowledgeService, WorkshopInfo)
    kind: ClassVar[type[AgentActor]] = SpecThenImplementActor
    config: ExploreThenImplementConfig  # type: ignore[assignment]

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
        caps = [
            *self.capabilities(ctx),
            KbHydrationCapability(knowledge),
            PassBudgetCapability(workshop.passes),
        ]
        return SpecThenImplementActor(
            protocol,
            self.model(),
            spec_limit=config.explore_limit,
            stage1_name="explore",
            stage1_prompt=EXPLORE_STAGE_PROMPT,
            stage1_synth_prompt=EXPLORE_SYNTHESIS_PROMPT,
            stage2_heading="Solution-Space Dossier (from Stage 1 Explorer)",
            stage2_prompt=EXPLORE_IMPLEMENT_STAGE_PROMPT,
            brief=self._effective_brief(catalog, ontology=knowledge.knowledge.ontology, has_kb_tools=has_kb),
            instructions=config.instructions,
            prompts=prompts,
            toolsets=lambda: _filter_redundant_tools(toolsets.of(config.role), hide_names=hide_names),
            limits=config.limits.usage_limits(),
            attempts=config.attempts,
            settings=cast(ModelSettings, effective_settings) if effective_settings else None,
            observe=ctx.get(Runtime).emit_agent_event,
            capabilities=caps,
            harness=lambda: self.harness_metadata_with_explore(toolsets, prompts),
        )

    def harness_metadata_with_explore(self, toolsets: Toolsets, prompts: Prompts) -> dict[str, Any]:
        meta = self.harness_metadata(toolsets, prompts)
        extra = json.dumps(
            {"base": meta["harness_hash"], "topology": "explore_then_implement", "explore_limit": self.config.explore_limit},
            sort_keys=True,
        ).encode("utf-8")
        meta["harness_hash"] = f"sha256:{hashlib.sha256(extra).hexdigest()}"
        meta["explore_limit"] = self.config.explore_limit
        return meta
