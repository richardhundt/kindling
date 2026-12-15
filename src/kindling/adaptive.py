"""Live adaptive control plugin wiring ``OperatingProfile``, ex-post ``blast_radius``,
and the Bronze-only ``Reflector`` + task-throughput clock into ``Work`` and ``Slice``.

Mount in ``kindling.yml`` as::

    - id: adaptive-control
      name: kindling.adaptive:AdaptiveControl
      config:
        reflector_mode: elephant
        reflector_role: reflector
        include_deterministic: true
        advance_epochs: true
        sweep_expired: true
        blast_gate_enabled: true
        enforce_merge_gate: false

Lifecycle hooks:
1. **Pre-execution (``Dispatching`` on ``Work`` / ``Slice``):** resolves the task's
   scoped ``OperatingProfile`` (clamped by Gold ceilings) and publishes it into
   ``WorkshopInfo.task_profiles[task_id]`` so ``Workshop`` (``passes``) and
   ``SliceCoordinator`` (``max_depth``, ``max_children``) enforce calibrated parameters.
2. **Ex-post blast-radius gate (``Work/workshop`` ``Sealed`` & ``Slice/coordinator``
   root ``SliceDone``):** computes deterministic ``diff_stats_from_git`` +
   ``evaluate_blast_radius`` + ``should_escalate_merge``, persists ``blast_radius``
   and ``blast_reason`` onto ``Task`` in the KB (so ``Work/reviewer`` sees it in
   pre-hydrated context), and populates ``WorkshopInfo.merge_gates`` when
   ``enforce_merge_gate=True``.
3. **Post-enactment reflection & task-clock sweep (terminal ``Work`` / root ``Slice``):**
   builds an ``EnactmentObservation``, runs ``Reflector.observe()`` strictly under
   the Bronze-only ``reflector_role`` KB principal, advances ``Project``/``Component``
   ``task_seq`` epochs, and sweeps expired Bronze/Silver records (recording
   high/critical Silver Prevention-Paradox escalations in ``knowledge.marks``).
"""

# Omit ``from __future__ import annotations`` so FastAPI evaluates route annotations at runtime.

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import asdict
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from firebox import Context, Next, Plugin
from pydantic import BaseModel

from tinderbox.knowledge import Entity, EntityVersion, Patch, Ref
from tinderbox.rest import RestApp
from tinderbox.runtime import DispatchFinished, Dispatching, Runtime
from tinderbox.service import KnowledgeService

from kindling.blast import BlastAssessment, DiffStats, diff_stats_from_git, evaluate_blast_radius, should_escalate_merge
from kindling.delta import parse_delta_from_text, project_delta_to_kb
from kindling.profiles import (
    DEFAULT_PROFILE,
    ResolvedProfile,
    advance_task_epoch,
    resolve_operating_profile,
    sweep_expired_epochs,
)
from kindling.reflector import (
    EnactmentObservation,
    ReflectionAnalyzer,
    ReflectionOutcome,
    Reflector,
    ReflectorMode,
    classify_stop_reason,
)
from kindling.slice import base_slice_id, root_slice_id
from kindling.workshop import WorkshopInfo
from kindling.workspace import Directory, Workspace, parse_pass_id, slice_workspace_id

log = logging.getLogger(__name__)

_WORK_TERMINAL_MESSAGES = frozenset({"Merged", "MergeFailed", "Dropped", "Unavailable"})
_SLICE_TERMINAL_MESSAGES = frozenset({"SliceDone", "SliceFailed", "DecomposeFailed", "Unavailable"})


class AdaptiveConfig(BaseModel):
    """Configuration for ``AdaptiveControl``."""

    reflector_mode: ReflectorMode = "elephant"
    """``'goldfish'`` (stateless) or ``'elephant'`` (compacted cross-task memory in ``knowledge.marks``)."""
    reflector_role: str = "reflector"
    """KB role principal used by ``Reflector`` (Bronze-only via Gate grants)."""
    include_deterministic: bool = True
    """Emit zero-LLM deterministic Bronze ``OperatingProfile`` proposals from telemetry."""
    advance_epochs: bool = True
    """Increment ``Project.task_seq`` and touched ``Component.task_seq`` after terminal enactments."""
    sweep_expired: bool = True
    """Sweep task-clock-expired Bronze/Silver ``Convention``, ``OperatingProfile``, and ``SkillArtifact`` records."""
    blast_gate_enabled: bool = True
    """Compute and persist ex-post ``blast_radius`` / ``blast_reason`` on sealed commits and root slices."""
    enforce_merge_gate: bool = False
    """When ``True``, block autonomous ``Work/workshop`` ``Take`` merges that exceed ``OperatingProfile.auto_merge_max_blast``."""
    project_merged_deltas: bool = True
    """When ``True``, project verified ``ADDED``/``MODIFIED``/``REMOVED`` Delta slots from ``Merged`` patches into Silver KG Conventions."""
    work_role: str = "Work/workshop"
    """Workshop service role observed for ``Work`` protocol lifecycle events."""
    slice_role: str = "Slice/coordinator"
    """Slice coordinator role observed for ``Slice`` protocol lifecycle events."""
    escalations_mark: str = "adaptive:escalations"
    """KB mark storing Prevention-Paradox high/critical Silver escalations awaiting operator review."""


def _record_values(record: Mapping[str, Any]) -> tuple[set[str], dict[str, Any]]:
    sent: set[str] = set()
    vals: dict[str, Any] = {}
    for cell in record.get("cells") or ():
        for msg in cell.get("messages") or ():
            sent.add(str(msg))
        for k, v in (cell.get("values") or {}).items():
            vals[k] = v
    return sent, vals


class AdaptivePolicy:
    """Live runtime controller provided by ``AdaptiveControl`` for profile resolution,
    ex-post blast-radius gating, and post-enactment reflection."""

    def __init__(
        self,
        *,
        knowledge: KnowledgeService,
        workshop: WorkshopInfo,
        config: AdaptiveConfig,
        analyzer: ReflectionAnalyzer | None = None,
    ) -> None:
        self.knowledge = knowledge
        self.workshop = workshop
        self.config = config
        self.directory = Directory(workshop.directory)
        self._analyzer = analyzer
        self._reflector: Reflector | None = None
        self._assessed: dict[tuple[str, str], tuple[BlastAssessment, bool, str]] = {}
        self._reflected_keys: set[str] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    async def _get_reflector(self) -> Reflector:
        if self._reflector is None:
            role_kb = await self.knowledge.for_role(self.config.reflector_role)
            self._reflector = Reflector(
                role_kb,
                mode=self.config.reflector_mode,
                actor=self.config.reflector_role,
                include_deterministic=self.config.include_deterministic,
                analyzer=self._analyzer,
            )
        return self._reflector

    async def _task_scope(self, task_id: str, *, project_id: str | None = None) -> tuple[Entity | None, str | None, tuple[str, ...]]:
        kb = self.knowledge.knowledge
        try:
            task = await kb.get("Task", task_id)
        except Exception:
            task = None
        pid = project_id
        comp_ids: list[str] = []
        task_ref = Ref(type="Task", id=task_id)
        if pid is None:
            try:
                projs = await kb.neighbours(task_ref, "of_project", incoming=False)
                if projs:
                    pid = projs[0].id
            except Exception:
                pass
        try:
            comps = await kb.neighbours(task_ref, "about", incoming=False)
            comp_ids = [c.id for c in comps]
        except Exception:
            pass
        return task, pid, tuple(comp_ids)

    async def _project_components(self, project_id: str | None) -> list[Entity]:
        if not project_id:
            return []
        try:
            return list(await self.knowledge.knowledge.neighbours(Ref(type="Project", id=project_id), "part_of", incoming=True))
        except Exception:
            return []

    async def resolve_for_task(
        self,
        task_id: str,
        *,
        project_id: str | None = None,
        component_ids: Sequence[str] = (),
    ) -> ResolvedProfile:
        """Resolve the scoped, Gold-clamped ``OperatingProfile`` for *task_id* and publish it to ``WorkshopInfo``."""
        task, kb_pid, kb_comps = await self._task_scope(task_id, project_id=project_id)
        pid = project_id or kb_pid
        cids = tuple(component_ids) or kb_comps
        task_kind = str(task.properties.get("kind")) if (task is not None and task.properties.get("kind")) else None
        risk = str(task.properties.get("risk")) if (task is not None and task.properties.get("risk")) else None
        profile = await resolve_operating_profile(
            self.knowledge.knowledge,
            project_id=pid,
            component_ids=cids,
            task_kind=task_kind,
            risk=risk,
        )
        self.workshop.task_profiles[task_id] = profile
        return profile

    async def assess_commit(
        self,
        task_id: str,
        commit: str,
        *,
        workspace: Workspace,
    ) -> tuple[BlastAssessment, bool, str, DiffStats]:
        """Compute deterministic ex-post ``blast_radius`` for *(task_id, commit)*, persist onto ``Task``,
        and register a merge gate on ``WorkshopInfo`` when ``enforce_merge_gate=True``."""
        diff_stats = await asyncio.to_thread(diff_stats_from_git, Path(workspace.repository), workspace.base, commit)
        task, kb_pid, kb_comps = await self._task_scope(task_id, project_id=workspace.project)
        pid = workspace.project or kb_pid
        all_comps = await self._project_components(pid)
        profile = self.workshop.task_profiles.get(task_id) or await self.resolve_for_task(
            task_id, project_id=pid, component_ids=kb_comps
        )
        ex_ante_risk = str(task.properties.get("risk")) if (task is not None and task.properties.get("risk")) else None
        assessment = evaluate_blast_radius(
            diff_stats,
            expected_component_ids=kb_comps,
            all_components=all_comps,
        )
        escalated, esc_reason = should_escalate_merge(
            assessment,
            ex_ante_risk=ex_ante_risk,
            auto_merge_max_blast=profile.auto_merge_max_blast,
        )
        self._assessed[(task_id, commit)] = (assessment, escalated, esc_reason)
        if self.config.enforce_merge_gate and escalated:
            self.workshop.merge_gates[f"{task_id}:{commit}"] = (True, esc_reason)
            self.workshop.merge_gates[task_id] = (True, esc_reason)
        else:
            self.workshop.merge_gates.pop(f"{task_id}:{commit}", None)
            self.workshop.merge_gates.pop(task_id, None)

        if task is not None:
            try:
                await self.knowledge.knowledge.apply(
                    [
                        Patch(
                            type="Task",
                            id=task_id,
                            properties={
                                "blast_radius": assessment.radius,
                                "blast_reason": esc_reason if escalated else assessment.reason,
                            },
                        )
                    ]
                )
            except Exception as exc:
                log.warning("failed to persist blast_radius for %s: %s", task_id, exc)
        return assessment, escalated, esc_reason, diff_stats

    async def _record_escalation(self, entity: Entity, version: EntityVersion, epoch: int) -> None:
        kb = self.knowledge.knowledge
        cur = await kb.mark(self.config.escalations_mark)
        items = list(cur.get("items", [])) if isinstance(cur, Mapping) else []
        entry = {
            "type": entity.type,
            "id": entity.id,
            "tier": version.tier,
            "severity": entity.properties.get("severity"),
            "summary": str(entity.properties.get("summary") or "")[:240],
            "epoch": epoch,
        }
        if not any(i.get("type") == entry["type"] and i.get("id") == entry["id"] for i in items if isinstance(i, dict)):
            items.append(entry)
            await kb.apply([], mark=(self.config.escalations_mark, {"items": items[-50:]}))
        log.warning(
            "Prevention Paradox escalation: %s:%s (%s, sev=%s) reached task_seq=%d — kept active for operator Gold review",
            entity.type,
            entity.id,
            version.tier,
            entity.properties.get("severity"),
            epoch,
        )

    async def supersede_convention(
        self,
        convention_id: str,
        *,
        reason: str,
        deterministic_ci_failed: bool = False,
        corroborating_witnesses: int = 0,
        actor: str = "promoter-conventions",
        min_corroboration: int = 2,
    ) -> bool:
        """Symmetric revocation gate for Silver conventions (Track B v2 blueprint).

        - **Gold immunity:** never revokes ``tier == "gold"`` autonomously.
        - **Symmetric evidence gate:** revokes active ``silver`` ONLY when backed by a
          deterministic CI failure (``deterministic_ci_failed=True``) OR corroborated
          witnesses (``>= min_corroboration``) — never on a single soft reviewer note.
        """
        kb = self.knowledge.knowledge
        try:
            ver = await kb.at("Convention", convention_id)
        except Exception:
            return False
        if ver.status != "active":
            return False
        if ver.tier == "gold":
            log.warning("refused autonomous revocation of Gold convention %s (reason=%s)", convention_id, reason)
            return False
        if ver.tier == "silver" and not (deterministic_ci_failed or corroborating_witnesses >= min_corroboration):
            log.info(
                "blocked ungrounded revocation of Silver convention %s (ci_failed=%s, witnesses=%d)",
                convention_id,
                deterministic_ci_failed,
                corroborating_witnesses,
            )
            return False
        role_kb = await self.knowledge.for_role(actor)
        await role_kb.revoke("Convention", convention_id, actor=actor, reason=reason)
        return True

    async def finalize_enactment(self, obs: EnactmentObservation) -> ReflectionOutcome | None:
        """Persist ``stop_reason``, run Bronze-only ``Reflector``, advance task epochs, and sweep expired records."""
        kb = self.knowledge.knowledge
        try:
            await kb.get("Task", obs.task_id)
            await kb.apply([Patch(type="Task", id=obs.task_id, properties={"stop_reason": obs.stop_reason})])
        except Exception:
            pass

        ref_outcome: ReflectionOutcome | None = None
        try:
            reflector = await self._get_reflector()
            ref_outcome = await reflector.observe(obs)
        except Exception as exc:
            log.warning("reflector skipped for %s (role=%s): %s", obs.task_id, self.config.reflector_role, exc)

        if self.config.advance_epochs:
            try:
                await advance_task_epoch(kb, project_id=obs.project_id, component_ids=obs.component_ids)
            except Exception as exc:
                log.warning("advance_task_epoch failed for %s: %s", obs.task_id, exc)

        if self.config.sweep_expired:
            try:
                await sweep_expired_epochs(
                    kb,
                    entity_types=("Convention", "OperatingProfile", "SkillArtifact"),
                    actor="adaptive-sweeper",
                    on_escalate=self._record_escalation,
                )
            except Exception as exc:
                log.warning("sweep_expired_epochs failed after %s: %s", obs.task_id, exc)

        return ref_outcome

    async def on_work_finished(self, runtime: Runtime, keys: Mapping[str, Any]) -> ReflectionOutcome | None:
        """Handle a completed ``Work/workshop`` dispatch (``Sealed`` blast check & terminal reflection)."""
        pass_key = keys.get("passId")
        if not isinstance(pass_key, str):
            return None
        record = runtime.acting(self.config.work_role).record(dict(keys))
        if record is None:
            return None
        sent, vals = _record_values(record)
        task_id = str(vals.get("taskId") or parse_pass_id(pass_key)[0])
        project_id = str(vals.get("projectId") or "") or None
        commit = str(vals.get("commit") or vals.get("taken") or "") or None
        outcome = str(vals.get("outcome") or "")
        attempt = int(vals.get("attempt") or parse_pass_id(pass_key)[1])

        # 1. On Sealed (before reviewer runs): compute deterministic blast radius & persist to KB!
        diff_stats: DiffStats | None = None
        assessment: BlastAssessment | None = None
        esc_reason = ""
        if self.config.blast_gate_enabled and commit and "Sealed" in sent:
            ws = self.directory.get(task_id)
            if ws is not None:
                cached = self._assessed.get((task_id, commit))
                if cached is None:
                    assessment, _, esc_reason, diff_stats = await self.assess_commit(task_id, commit, workspace=ws)
                else:
                    assessment, _, esc_reason = cached

        # 2. Only finalize & reflect once a Work enactment reaches a terminal outcome
        is_terminal = bool(sent & _WORK_TERMINAL_MESSAGES) or (
            bool(sent & {"Returned", "Checkpointed"}) and outcome == "not_done"
        )
        if not is_terminal:
            return None

        dedup_key = f"Work:{task_id}:{pass_key}"
        if dedup_key in self._reflected_keys:
            return None
        self._reflected_keys.add(dedup_key)

        task_ent, kb_pid, kb_comps = await self._task_scope(task_id, project_id=project_id)
        pid = project_id or kb_pid
        if assessment is None and self.config.blast_gate_enabled and commit:
            ws = self.directory.get(task_id)
            if ws is not None:
                assessment, _, esc_reason, diff_stats = await self.assess_commit(task_id, commit, workspace=ws)
        elif diff_stats is None and commit:
            ws = self.directory.get(task_id)
            if ws is not None:
                try:
                    diff_stats = await asyncio.to_thread(diff_stats_from_git, Path(ws.repository), ws.base, commit)
                except Exception:
                    diff_stats = None

        feedback: list[str] = []
        for field_name in ("fix", "checkpoint", "dropReason", "reason"):
            val = vals.get(field_name)
            if isinstance(val, str) and val.strip():
                feedback.append(val.strip())

        stop_reason = classify_stop_reason(
            outcome=outcome or ("done" if "Merged" in sent else "not_done"),
            hit_budget_cap=("Checkpointed" in sent and outcome == "not_done"),
            commits_made=1 if commit else 0,
            exhausted_review_passes=("Returned" in sent and outcome == "not_done"),
            dropped=("Dropped" in sent),
            errored=("MergeFailed" in sent or "Unavailable" in sent),
        )
        obs = EnactmentObservation(
            task_id=task_id,
            project_id=pid,
            component_ids=kb_comps,
            task_kind=str(task_ent.properties.get("kind")) if (task_ent and task_ent.properties.get("kind")) else None,
            risk=str(task_ent.properties.get("risk")) if (task_ent and task_ent.properties.get("risk")) else None,
            outcome=outcome or ("done" if "Merged" in sent else "not_done"),
            attempts=attempt,
            stop_reason=stop_reason,
            review_feedback=tuple(feedback),
            diff_files=len(diff_stats.files_changed) if diff_stats is not None else 0,
            diff_churn=diff_stats.churn if diff_stats is not None else 0,
            blast_radius=assessment.radius if assessment is not None else None,
            blast_reason=esc_reason or (assessment.reason if assessment is not None else ""),
            commits_made=1 if commit else 0,
        )
        if self.config.project_merged_deltas and "Merged" in sent:
            delta = parse_delta_from_text(str(vals.get("patch") or ""))
            if delta.has_semantic_delta():
                try:
                    proj_res = await project_delta_to_kb(
                        self.knowledge,
                        task_id=task_id,
                        commit=str(vals.get("merge") or commit or ""),
                        delta=delta,
                        project_id=pid,
                        component_ids=kb_comps,
                    )
                    log.info(
                        "projected post-merge delta for %s: added=%d modified=%d superseded=%d revoked=%d skipped_gold=%d",
                        task_id,
                        len(proj_res.added_ids),
                        len(proj_res.modified_ids),
                        len(proj_res.superseded_ids),
                        len(proj_res.revoked_ids),
                        len(proj_res.skipped_gold_ids),
                    )
                except Exception as exc:
                    log.warning("post-merge delta projection failed for %s: %s", task_id, exc)

        return await self.finalize_enactment(obs)

    async def on_slice_finished(self, runtime: Runtime, keys: Mapping[str, Any]) -> ReflectionOutcome | None:
        """Handle a terminal root ``Slice/coordinator`` dispatch (``SliceDone``, ``SliceFailed``, etc.)."""
        sid = keys.get("sliceId")
        if not isinstance(sid, str):
            return None
        record = runtime.acting(self.config.slice_role).record(dict(keys))
        if record is None:
            return None
        sent, vals = _record_values(record)
        if not (sent & _SLICE_TERMINAL_MESSAGES):
            return None
        task_id = str(vals.get("taskId") or "")
        if not task_id:
            return None
        # Only reflect on the root slice enactment (`<taskId>.s0` or its reduce rounds `<taskId>.s0.r*`).
        if base_slice_id(sid) != root_slice_id(task_id):
            return None

        dedup_key = f"Slice:{task_id}:{sid}"
        if dedup_key in self._reflected_keys:
            return None
        self._reflected_keys.add(dedup_key)

        project_id = str(vals.get("projectId") or "") or None
        commit = str(vals.get("commit") or vals.get("combinedCommit") or "") or None
        outcome = "done" if "SliceDone" in sent else "not_done"
        task_ent, kb_pid, kb_comps = await self._task_scope(task_id, project_id=project_id)
        pid = project_id or kb_pid

        diff_stats: DiffStats | None = None
        assessment: BlastAssessment | None = None
        esc_reason = ""
        ws = self.directory.get(slice_workspace_id(root_slice_id(task_id)))
        if ws is not None and commit and self.config.blast_gate_enabled:
            assessment, _, esc_reason, diff_stats = await self.assess_commit(task_id, commit, workspace=ws)

        feedback: list[str] = []
        for field_name in ("failReason", "decomposeError", "reason"):
            val = vals.get(field_name)
            if isinstance(val, str) and val.strip():
                feedback.append(val.strip())

        stop_reason = classify_stop_reason(
            outcome=outcome,
            commits_made=1 if commit else 0,
            errored=(outcome != "done"),
        )
        obs = EnactmentObservation(
            task_id=task_id,
            project_id=pid,
            component_ids=kb_comps,
            task_kind=str(task_ent.properties.get("kind")) if (task_ent and task_ent.properties.get("kind")) else None,
            risk=str(task_ent.properties.get("risk")) if (task_ent and task_ent.properties.get("risk")) else None,
            outcome=outcome,
            attempts=1,
            stop_reason=stop_reason,
            review_feedback=tuple(feedback),
            slice_depth=int(vals.get("depth") or 0),
            diff_files=len(diff_stats.files_changed) if diff_stats is not None else 0,
            diff_churn=diff_stats.churn if diff_stats is not None else 0,
            blast_radius=assessment.radius if assessment is not None else None,
            blast_reason=esc_reason or (assessment.reason if assessment is not None else ""),
            commits_made=1 if commit else 0,
        )
        if self.config.project_merged_deltas and "Merged" in sent:
            delta = parse_delta_from_text(str(vals.get("patch") or ""))
            if delta.has_semantic_delta():
                try:
                    proj_res = await project_delta_to_kb(
                        self.knowledge,
                        task_id=task_id,
                        commit=str(vals.get("merge") or commit or ""),
                        delta=delta,
                        project_id=pid,
                        component_ids=kb_comps,
                    )
                    log.info(
                        "projected post-merge delta for %s: added=%d modified=%d superseded=%d revoked=%d skipped_gold=%d",
                        task_id,
                        len(proj_res.added_ids),
                        len(proj_res.modified_ids),
                        len(proj_res.superseded_ids),
                        len(proj_res.revoked_ids),
                        len(proj_res.skipped_gold_ids),
                    )
                except Exception as exc:
                    log.warning("post-merge delta projection failed for %s: %s", task_id, exc)

        return await self.finalize_enactment(obs)

    def spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def drain(self) -> None:
        """Await any pending background adaptive-control tasks (useful in tests and shutdown)."""
        while self._bg_tasks:
            pending = list(self._bg_tasks)
            await asyncio.gather(*pending, return_exceptions=True)


class AdaptiveControl(Plugin[AdaptiveConfig]):
    """Firebox plugin wiring ``AdaptivePolicy`` into ``Work`` and ``Slice`` dispatches."""

    needs = (Runtime, KnowledgeService, WorkshopInfo)
    provides = (AdaptivePolicy,)

    async def mount(self, ctx: Context) -> None:
        runtime = ctx.get(Runtime)
        knowledge = ctx.get(KnowledgeService)
        workshop = ctx.get(WorkshopInfo)
        policy = AdaptivePolicy(knowledge=knowledge, workshop=workshop, config=self.config)
        ctx.provide(AdaptivePolicy, policy)

        work_proto_hash: str | None = None
        work_role_short: str | None = None
        try:
            wp, wr = runtime.role(self.config.work_role)
            work_proto_hash, work_role_short = wp.content_hash, wr
        except Exception:
            pass

        slice_proto_hash: str | None = None
        slice_role_short: str | None = None
        try:
            sp, sr = runtime.role(self.config.slice_role)
            slice_proto_hash, slice_role_short = sp.content_hash, sr
        except Exception:
            pass

        async def _on_dispatching(dispatching: Dispatching, next_call: Next[Dispatching]) -> Any:
            # Resolve OperatingProfile before Work or Slice turns execute so passes/max_depth/max_children take effect.
            templates = dispatching.turn.get("templates") or ()
            task_id: str | None = None
            project_id: str | None = None
            commit: str | None = None
            for tpl in templates:
                inp = tpl.get("in") or {}
                keys = tpl.get("keys") or {}
                if isinstance(inp.get("taskId"), str):
                    task_id = inp["taskId"]
                elif isinstance(keys.get("passId"), str):
                    try:
                        task_id = parse_pass_id(keys["passId"])[0]
                    except Exception:
                        pass
                if isinstance(inp.get("projectId"), str):
                    project_id = inp["projectId"]
                for cfield in ("taken", "commit"):
                    if isinstance(inp.get(cfield), str) and inp[cfield]:
                        commit = inp[cfield]
                        break
                if task_id:
                    break
            if task_id:
                try:
                    await policy.resolve_for_task(task_id, project_id=project_id)
                except Exception as exc:
                    log.debug("profile resolution skipped for %s: %s", task_id, exc)
                # Ensure deterministic ex-post blast_radius is persisted before Work/reviewer inspects
                # or Work/workshop merges (eliminates any race with DispatchFinished background task).
                if self.config.blast_gate_enabled and commit and (task_id, commit) not in policy._assessed:
                    ws = policy.directory.get(task_id)
                    if ws is not None:
                        try:
                            await policy.assess_commit(task_id, commit, workspace=ws)
                        except Exception as exc:
                            log.warning("pre-dispatch blast_radius assessment skipped for %s@%s: %s", task_id, commit[:12], exc)
            return await next_call()

        def _on_finished(finished: DispatchFinished) -> None:
            result = finished.result
            submitted = result.get("submitted")
            if submitted is None or (submitted.get("outcome") or {}).get("outcome") != "accepted":
                return
            proto = result.get("protocol")
            role = result.get("role")
            keys = result.get("keys") or {}
            if work_proto_hash is not None and proto == work_proto_hash and role == work_role_short:
                policy.spawn(policy.on_work_finished(runtime, keys))
            elif slice_proto_hash is not None and proto == slice_proto_hash and role == slice_role_short:
                policy.spawn(policy.on_slice_finished(runtime, keys))

        ctx.on(Dispatching, _on_dispatching)
        ctx.on(DispatchFinished, _on_finished)
        ctx.defer(policy.drain)

        # Mount optional read-only inspection routes when RestApp is active
        try:
            rest = ctx.get(RestApp)
        except Exception:
            rest = None
        if rest is not None:
            await ctx.enter(rest.include(self._router(policy)))

    def _router(self, policy: AdaptivePolicy) -> APIRouter:
        router = APIRouter(tags=["adaptive"])

        @router.get("/adaptive/status")
        async def adaptive_status() -> dict[str, Any]:
            kb = policy.knowledge.knowledge
            esc = await kb.mark(policy.config.escalations_mark)
            foreman = await kb.mark("reflector:foreman")
            return {
                "reflector_mode": policy.config.reflector_mode,
                "reflector_role": policy.config.reflector_role,
                "blast_gate_enabled": policy.config.blast_gate_enabled,
                "enforce_merge_gate": policy.config.enforce_merge_gate,
                "cached_profiles": sorted(policy.workshop.task_profiles.keys()),
                "escalations": esc or {"items": []},
                "foreman_memory": foreman or {},
            }

        @router.get("/adaptive/profile/{task_id}")
        async def adaptive_profile(task_id: str) -> dict[str, Any]:
            resolved = await policy.resolve_for_task(task_id)
            return asdict(resolved)

        return router


__all__ = [
    "AdaptiveConfig",
    "AdaptiveControl",
    "AdaptivePolicy",
    "DEFAULT_PROFILE",
]
