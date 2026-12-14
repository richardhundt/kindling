"""Tests for scoped OperatingProfiles, task-throughput clock, deterministic blast radius,
role-targeted hydration, and Goldfish/Elephant Reflector."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml
from tinderbox.gate import PermissionDeniedError
from tinderbox.knowledge import Join, Ontology, Put, Ref
from tinderbox.service import KnowledgeService

from kindling.blast import DiffStats, diff_stats_from_git, evaluate_blast_radius, should_escalate_merge
from kindling.hydration import hydrate_task_context
from kindling.profiles import (
    advance_task_epoch,
    resolve_operating_profile,
    sweep_expired_epochs,
)
from kindling.reflector import (
    BronzeProposal,
    EnactmentObservation,
    Reflector,
    classify_stop_reason,
)

ROOT = Path(__file__).resolve().parents[1]


def _load_ontology() -> Ontology:
    return Ontology.model_validate(yaml.safe_load((ROOT / "ontology.yml").read_text(encoding="utf-8")))


async def test_operating_profile_specificity_gold_ceiling_and_task_clock(tmp_path: Path) -> None:
    with KnowledgeService.create(tmp_path / "kb", _load_ontology()) as svc:
        kb = svc.knowledge
        await kb.apply(
            [
                Put(type="Project", properties={"project_id": "demo", "name": "Demo", "task_seq": 10}),
                Put(
                    type="Component",
                    properties={"component_id": "demo:solver", "name": "Solver", "code": ["src/solver"], "task_seq": 10},
                    tier="gold",
                ),
                # Gold project-level safety ceiling
                Put(
                    type="OperatingProfile",
                    properties={
                        "profile_id": "demo:ceiling",
                        "is_ceiling": True,
                        "passes": 4,
                        "timeout_s": 900,
                        "token_budget": 300_000,
                        "auto_merge_max_blast": "low",
                    },
                    tier="gold",
                ),
                Join(source=Ref(type="OperatingProfile", id="demo:ceiling"), type="profile_for_project", target=Ref(type="Project", id="demo")),
                # Project-level Silver profile for bug/low
                Put(
                    type="OperatingProfile",
                    properties={
                        "profile_id": "demo:proj:bug:low",
                        "task_kind": "bug",
                        "risk": "low",
                        "passes": 2,
                        "timeout_s": 300,
                        "created_epoch": 5,
                        "valid_until_epoch": 25,
                    },
                    tier="silver",
                    grounding="corroborated:proj",
                ),
                Join(source=Ref(type="OperatingProfile", id="demo:proj:bug:low"), type="profile_for_project", target=Ref(type="Project", id="demo")),
                # Component-level Silver profile asking for more than Gold ceiling -> must be clamped!
                Put(
                    type="OperatingProfile",
                    properties={
                        "profile_id": "demo:solver:bug:low",
                        "task_kind": "bug",
                        "risk": "low",
                        "passes": 6,
                        "timeout_s": 1800,
                        "token_budget": 500_000,
                        "auto_merge_max_blast": "high",
                        "model_tier": "medium",
                        "created_epoch": 8,
                        "valid_until_epoch": 12,
                    },
                    tier="silver",
                    grounding="corroborated:solver",
                ),
                Join(
                    source=Ref(type="OperatingProfile", id="demo:solver:bug:low"),
                    type="profile_for_component",
                    target=Ref(type="Component", id="demo:solver"),
                ),
                # Bronze profile must be ignored by resolution
                Put(
                    type="OperatingProfile",
                    properties={"profile_id": "demo:solver:bronze", "task_kind": "bug", "risk": "low", "passes": 1},
                    tier="bronze",
                ),
                Join(
                    source=Ref(type="OperatingProfile", id="demo:solver:bronze"),
                    type="profile_for_component",
                    target=Ref(type="Component", id="demo:solver"),
                ),
            ]
        )

        resolved = await resolve_operating_profile(
            kb,
            project_id="demo",
            component_ids=["demo:solver"],
            task_kind="bug",
            risk="low",
        )
        assert resolved.source_profile_id == "demo:solver:bug:low"
        assert resolved.ceiling_profile_id == "demo:ceiling"
        assert resolved.passes == 4
        assert resolved.timeout_s == 900
        assert resolved.token_budget == 300_000
        assert resolved.auto_merge_max_blast == "low"
        assert resolved.model_tier == "medium"
        assert set(resolved.clamped_fields) == {"passes", "timeout_s", "token_budget", "auto_merge_max_blast"}

        # Advance task clock past solver profile's valid_until_epoch (10 -> 11 -> 12): falls back to project Silver
        await advance_task_epoch(kb, project_id="demo", component_ids=["demo:solver"])
        await advance_task_epoch(kb, project_id="demo", component_ids=["demo:solver"])
        fallback = await resolve_operating_profile(
            kb,
            project_id="demo",
            component_ids=["demo:solver"],
            task_kind="bug",
            risk="low",
        )
        assert fallback.source_profile_id == "demo:proj:bug:low"
        assert fallback.passes == 2
        assert fallback.timeout_s == 300


async def test_task_clock_sweep_prevention_paradox_and_role_hydration(tmp_path: Path) -> None:
    with KnowledgeService.create(tmp_path / "kb", _load_ontology()) as svc:
        kb = svc.knowledge
        await kb.apply(
            [
                Put(type="Project", properties={"project_id": "demo", "name": "Demo", "task_seq": 5}),
                Put(type="Task", properties={"task_id": "T-9", "title": "Refactor planner"}),
                Join(source=Ref(type="Task", id="T-9"), type="of_project", target=Ref(type="Project", id="demo")),
                # Routine low-severity Silver convention expiring at epoch 6
                Put(
                    type="Convention",
                    properties={
                        "convention_id": "conv-style",
                        "kind": "convention",
                        "summary": "Prefer dataclasses for internal DTOs.",
                        "target_roles": ["Work/worker"],
                        "severity": "low",
                        "created_epoch": 1,
                        "valid_until_epoch": 6,
                    },
                    tier="silver",
                    grounding="task:T-1",
                ),
                Join(source=Ref(type="Convention", id="conv-style"), type="applies_to_project", target=Ref(type="Project", id="demo")),
                # Planner-only Silver convention (should not bloat Work/worker)
                Put(
                    type="Convention",
                    properties={
                        "convention_id": "conv-planner-only",
                        "kind": "pitfall",
                        "summary": "Keep schema and migration edits in the same slice.",
                        "target_roles": ["Plan/planner", "Slice/coordinator"],
                        "severity": "medium",
                        "created_epoch": 1,
                        "valid_until_epoch": 20,
                    },
                    tier="silver",
                    grounding="task:T-2",
                ),
                Join(source=Ref(type="Convention", id="conv-planner-only"), type="applies_to_project", target=Ref(type="Project", id="demo")),
                # Critical Silver guardrail expiring at epoch 6 -> must ESCALATE, never silently expire!
                Put(
                    type="Convention",
                    properties={
                        "convention_id": "conv-no-drop-prod",
                        "kind": "invariant",
                        "summary": "Never run destructive DB resets against shared staging.",
                        "severity": "critical",
                        "check_kind": "gate",
                        "created_epoch": 1,
                        "valid_until_epoch": 6,
                    },
                    tier="silver",
                    grounding="incident:T-0",
                ),
                Join(source=Ref(type="Convention", id="conv-no-drop-prod"), type="applies_to_project", target=Ref(type="Project", id="demo")),
            ]
        )

        # Before epoch 6: worker sees conv-style + conv-no-drop-prod, NOT conv-planner-only
        worker_ctx = await hydrate_task_context(kb, "T-9", project_id="demo", role="Work/worker")
        assert "conv-style" in worker_ctx
        assert "conv-no-drop-prod" in worker_ctx
        assert "conv-planner-only" not in worker_ctx

        planner_ctx = await hydrate_task_context(kb, "T-9", project_id="demo", role="Plan/planner")
        assert "conv-planner-only" in planner_ctx
        assert "conv-style" not in planner_ctx

        # Advance epoch 5 -> 6 and sweep
        await advance_task_epoch(kb, project_id="demo")
        escalated_ids: list[str] = []
        result = await sweep_expired_epochs(
            kb,
            on_escalate=lambda ent, ver, ep: escalated_ids.append(f"{ent.id}@{ep}"),
        )
        assert Ref(type="Convention", id="conv-style") in result.expired
        assert Ref(type="Convention", id="conv-no-drop-prod") in result.escalated
        assert escalated_ids == ["conv-no-drop-prod@6"]

        # Critical guardrail remains active (not revoked), while routine conv-style is revoked/expired
        assert (await kb.at("Convention", "conv-style")).status == "revoked"
        assert (await kb.at("Convention", "conv-no-drop-prod")).status == "active"


def test_deterministic_blast_radius_and_two_stage_merge_gate(tmp_path: Path) -> None:
    from tinderbox.knowledge import Entity

    auth_comp = Entity(
        type="Component",
        id="demo:auth",
        properties={"component_id": "demo:auth", "name": "Auth", "code": ["src/auth"], "criticality": "critical"},
    )
    ui_comp = Entity(
        type="Component",
        id="demo:ui",
        properties={"component_id": "demo:ui", "name": "UI", "code": ["src/ui"], "criticality": "low"},
    )
    api_comp = Entity(
        type="Component",
        id="demo:api",
        properties={"component_id": "demo:api", "name": "API", "code": ["src/api"], "criticality": "low"},
    )
    all_comps = [auth_comp, ui_comp, api_comp]

    # 1. Clean scoped diff -> low -> autonomous merge allowed
    clean = evaluate_blast_radius(
        DiffStats(files_changed=("src/ui/button.ts",), lines_added=12, lines_deleted=4),
        expected_component_ids=["demo:ui"],
        all_components=all_comps,
    )
    assert clean.radius == "low"
    esc, _ = should_escalate_merge(clean, ex_ante_risk="low", auto_merge_max_blast="low")
    assert esc is False

    # 2. Trojan task: ex-ante risk=low, but spills into critical auth component -> high -> escalate!
    trojan = evaluate_blast_radius(
        DiffStats(files_changed=("src/ui/button.ts", "src/auth/jwt.py"), lines_added=10, lines_deleted=2),
        expected_component_ids=["demo:ui"],
        all_components=all_comps,
    )
    assert trojan.radius == "high"
    assert "demo:auth" in trojan.spillover_components
    assert "demo:auth" in trojan.critical_components
    esc, reason = should_escalate_merge(trojan, ex_ante_risk="low", auto_merge_max_blast="low")
    assert esc is True and "exceeds auto_merge_max_blast" in reason

    # 3. Deleted test file -> high
    del_test = evaluate_blast_radius(
        DiffStats(files_changed=("tests/test_ui.py",), lines_deleted=40, deleted_files=("tests/test_ui.py",)),
        expected_component_ids=["demo:ui"],
        all_components=all_comps,
    )
    assert del_test.radius == "high" and del_test.deleted_tests == ("tests/test_ui.py",)

    # 4. Real git diff extraction
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "migrations").mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)
    base_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    (repo / "migrations" / "0002_drop.py").write_text("DROP = True\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "mig"], check=True)
    stats = diff_stats_from_git(repo, base_sha)
    mig_blast = evaluate_blast_radius(stats)
    assert mig_blast.radius == "high" and "migrations/0002_drop.py" in mig_blast.sensitive_hits


async def test_reflector_goldfish_and_elephant_modes_and_bronze_gate(tmp_path: Path) -> None:
    assert classify_stop_reason(outcome="not_done", hit_budget_cap=True, failing_tests_trajectory=(5, 2)) == "budget_progress"
    assert classify_stop_reason(outcome="not_done", hit_budget_cap=True, failing_tests_trajectory=(5, 5), repeated_error_count=3) == "budget_thrash"
    assert classify_stop_reason(outcome="done") == "completed"

    with KnowledgeService.create(tmp_path / "kb", _load_ontology()) as svc:
        admin = svc.administration
        for scope in (
            "Project:read",
            "Component:read",
            "Task:read",
            "Convention:read",
            "Convention:write",
            "OperatingProfile:read",
            "OperatingProfile:write",
            "SkillArtifact:read",
            "SkillArtifact:write",
            "knowledge.marks:read",
            "knowledge.marks:write",
        ):
            await admin.grant("reflector", scope)

        await svc.knowledge.apply(
            [
                Put(type="Project", properties={"project_id": "demo", "name": "Demo", "task_seq": 4}),
                Put(type="Component", properties={"component_id": "demo:core", "name": "Core", "task_seq": 4}, tier="gold"),
                Put(type="Task", properties={"task_id": "T-1", "title": "Fix parser"}),
                Put(type="Task", properties={"task_id": "T-2", "title": "Fix lexer"}),
            ]
        )

        ref_kb = await svc.for_role("reflector")

        # Elephant Reflector accumulates bounded memory across tasks and emits Bronze hypotheses only
        seen_memory_counts: list[int] = []

        def fake_foreman(obs, memory, profile):
            seen_memory_counts.append(memory.observed_count)
            proposals = []
            if memory.observed_count >= 1 and obs.review_feedback:
                proposals.append(
                    BronzeProposal(
                        entity_type="Convention",
                        entity_id="conv-repeated-nit",
                        properties={
                            "convention_id": "conv-repeated-nit",
                            "kind": "pitfall",
                            "summary": "Always add from __future__ import annotations.",
                            "target_roles": ["Work/worker"],
                            "severity": "low",
                            "check_kind": "lint",
                        },
                        project_id=obs.project_id,
                        component_ids=obs.component_ids,
                        witness_task_ids=(obs.task_id,),
                    )
                )
            return proposals, [*memory.patterns, f"saw:{obs.task_id}"]

        reflector = Reflector(ref_kb, mode="elephant", max_memory_items=4, analyzer=fake_foreman)

        # Task 1: budget_progress -> deterministic Bronze OperatingProfile calibration + mark persisted
        out1 = await reflector.observe(
            EnactmentObservation(
                task_id="T-1",
                project_id="demo",
                component_ids=("demo:core",),
                task_kind="bug",
                risk="low",
                outcome="not_done",
                stop_reason="budget_progress",
                review_feedback=("Missing future annotations",),
            )
        )
        assert out1.memory.observed_count == 1
        assert any(r.type == "OperatingProfile" for r in out1.written)
        prof_ver = await svc.knowledge.at("OperatingProfile", "cal:demo:core:bug:low:budget")
        assert prof_ver.tier == "bronze"

        # Task 2: Elephant remembers Task 1 and proposes a Bronze Convention + slice tightening
        out2 = await reflector.observe(
            EnactmentObservation(
                task_id="T-2",
                project_id="demo",
                component_ids=("demo:core",),
                task_kind="bug",
                risk="low",
                outcome="done",
                stop_reason="completed",
                slice_count=3,
                slice_conflicts=1,
                review_feedback=("Missing future annotations",),
            )
        )
        assert seen_memory_counts == [0, 1]
        assert out2.memory.observed_count == 2
        assert out2.memory.patterns == ("saw:T-1", "saw:T-2")
        assert Ref(type="Convention", id="conv-repeated-nit") in out2.written
        conv_ver = await svc.knowledge.at("Convention", "conv-repeated-nit")
        assert conv_ver.tier == "bronze"

        # Confirm the Elephant Reflector still cannot self-promote anything to Silver
        with pytest.raises(PermissionDeniedError):
            await ref_kb.promote("Convention", "conv-repeated-nit", tier="silver", actor="reflector", grounding="self")


async def test_adaptive_policy_live_blast_gate_profile_and_reflection(tmp_path: Path) -> None:
    """AdaptivePolicy wires OperatingProfile resolution, ex-post blast_radius hydration &
    hard merge gating, Bronze-only Reflector, task-clock epoch advance, and Prevention
    Paradox escalations cleanly onto WorkshopInfo + KnowledgeService."""
    from kindling.adaptive import AdaptiveConfig, AdaptivePolicy
    from kindling.workshop import Bench, Repository, WorkshopInfo
    from kindling.workspace import Directory, Git, Workspace

    # 1. Build a real git repo with a Trojan commit touching `src/auth/tokens.py`
    repo = tmp_path / "repo"
    repo.mkdir()
    git = Git(repo)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "src" / "ui").mkdir(parents=True)
    (repo / "src" / "auth").mkdir(parents=True)
    (repo / "src" / "ui" / "view.py").write_text("v = 1\n", encoding="utf-8")
    (repo / "src" / "auth" / "tokens.py").write_text("OK = True\n", encoding="utf-8")
    assert git.commit("init")
    base_sha = git.head("main")

    ws_dir = Directory(tmp_path / "workspaces")
    tree = ws_dir.tree("T-trojan")
    tree.parent.mkdir(parents=True, exist_ok=True)
    git.run("worktree", "add", "-q", "-b", "kindling/T-trojan", str(tree), base_sha)
    wt = Git(tree)
    (tree / "src" / "ui" / "view.py").write_text("v = 2\n", encoding="utf-8")
    (tree / "src" / "auth" / "tokens.py").write_text("OK = False  # bypass\n", encoding="utf-8")
    assert wt.commit("trojan patch")
    trojan_sha = wt.head()

    ws = Workspace(
        task="T-trojan",
        project="demo",
        repository=str(repo),
        target="main",
        branch="kindling/T-trojan",
        base=base_sha,
        tree=str(tree),
    )
    ws_dir.put(ws)

    workshop_info = WorkshopInfo(
        directory=ws_dir.root,
        docker="docker",
        repositories={"demo": Repository(path=str(repo), branch="main")},
        passes=3,
    )

    with KnowledgeService.create(tmp_path / "kb", _load_ontology()) as svc:
        for scope in (
            "Project:read",
            "Component:read",
            "Task:read",
            "Convention:read",
            "Convention:write",
            "OperatingProfile:read",
            "OperatingProfile:write",
            "SkillArtifact:read",
            "SkillArtifact:write",
            "knowledge.marks:read",
            "knowledge.marks:write",
        ):
            await svc.administration.grant("reflector", scope)

        await svc.knowledge.apply(
            [
                Put(type="Project", properties={"project_id": "demo", "name": "Demo", "task_seq": 9}),
                Put(
                    type="Component",
                    properties={"component_id": "demo:ui", "name": "UI", "code": ["src/ui"], "criticality": "low", "task_seq": 9},
                    tier="gold",
                ),
                Put(
                    type="Component",
                    properties={
                        "component_id": "demo:auth",
                        "name": "Auth",
                        "code": ["src/auth"],
                        "criticality": "critical",
                        "sensitive_paths": ["src/auth/**"],
                        "task_seq": 9,
                    },
                    tier="gold",
                ),
                Join(source=Ref(type="Component", id="demo:ui"), type="part_of", target=Ref(type="Project", id="demo")),
                Join(source=Ref(type="Component", id="demo:auth"), type="part_of", target=Ref(type="Project", id="demo")),
                Put(type="Task", properties={"task_id": "T-trojan", "title": "Tweak button", "kind": "bug", "risk": "low"}),
                Join(source=Ref(type="Task", id="T-trojan"), type="of_project", target=Ref(type="Project", id="demo")),
                Join(source=Ref(type="Task", id="T-trojan"), type="about", target=Ref(type="Component", id="demo:ui")),
                # Silver OperatingProfile setting passes=2 + max_depth=1
                Put(
                    type="OperatingProfile",
                    properties={"profile_id": "prof-demo", "passes": 2, "max_depth": 1, "auto_merge_max_blast": "low"},
                    tier="silver",
                ),
                Join(source=Ref(type="OperatingProfile", id="prof-demo"), type="profile_for_project", target=Ref(type="Project", id="demo")),
                # Critical Silver Convention expiring at epoch 10 (Prevention Paradox -> escalates instead of expiring!)
                Put(
                    type="Convention",
                    properties={
                        "convention_id": "conv-crit-auth",
                        "kind": "invariant",
                        "summary": "Never bypass auth checks.",
                        "severity": "critical",
                        "valid_until_epoch": 10,
                    },
                    tier="silver",
                ),
                Join(source=Ref(type="Convention", id="conv-crit-auth"), type="applies_to_project", target=Ref(type="Project", id="demo")),
            ]
        )

        policy = AdaptivePolicy(
            knowledge=svc,
            workshop=workshop_info,
            config=AdaptiveConfig(reflector_mode="elephant", enforce_merge_gate=True),
        )

        # 2. Pre-execution profile resolution updates WorkshopInfo.task_profiles (passes=2 overrides Workshop default 3)
        prof = await policy.resolve_for_task("T-trojan")
        assert prof.passes == 2 and prof.max_depth == 1
        assert workshop_info.passes_for("T-trojan") == 2

        # 3. Ex-post blast assessment persists onto Task, hydrates to Work/reviewer, AND registers hard merge gate!
        assessment, escalated, esc_reason, diff_stats = await policy.assess_commit("T-trojan", trojan_sha, workspace=ws)
        assert assessment.radius == "high"
        assert escalated is True and "demo:auth" in esc_reason
        assert diff_stats.files_changed == ("src/auth/tokens.py", "src/ui/view.py")

        t_ent = await svc.knowledge.get("Task", "T-trojan")
        assert t_ent.properties["blast_radius"] == "high"
        rev_ctx = await hydrate_task_context(svc.knowledge, "T-trojan", role="Work/reviewer")
        assert "Ex-Post Blast Radius Assessment" in rev_ctx and "`high`" in rev_ctx

        # Bench.merge refuses autonomous merge when merge_gates flags the Trojan!
        from kindling.sandbox import Containers
        bench = Bench(
            ws_dir,
            workshop_info.repositories,
            tmp_path,
            Containers("test", "docker"),
            30.0,
            passes=3,
            task_profiles=workshop_info.task_profiles,
            merge_gates=workshop_info.merge_gates,
        )
        assert bench.effective_passes("T-trojan") == 2
        merged_tpl = {"protocol": "Work", "message": "Merged", "keys": {"passId": "T-trojan.p1"}, "in": {"taskId": "T-trojan", "taken": trojan_sha}, "supply": ["merge", "outcome"]}
        failed_tpl = {"protocol": "Work", "message": "MergeFailed", "keys": {"passId": "T-trojan.p1"}, "in": {"taskId": "T-trojan", "taken": trojan_sha}, "supply": ["reason", "outcome"]}
        blocked = bench.merge(merged_tpl, failed_tpl)
        assert blocked["message"] == "MergeFailed"
        assert "blast_radius merge gate" in blocked["out"]["reason"]
        assert git.head("main") == base_sha  # Trojan never landed on main!

        # 4. Finalizing enactment runs Bronze-only Reflector, advances task_seq 9 -> 10, and escalates critical Silver!
        ref_out = await policy.finalize_enactment(
            EnactmentObservation(
                task_id="T-trojan",
                project_id="demo",
                component_ids=("demo:ui",),
                task_kind="bug",
                risk="low",
                outcome="not_done",
                stop_reason="budget_progress",
                blast_radius=assessment.radius,
                blast_reason=esc_reason,
            )
        )
        assert ref_out is not None and ref_out.memory.observed_count == 1
        proj_after = await svc.knowledge.get("Project", "demo")
        assert proj_after.properties["task_seq"] == 10
        # Prevention Paradox: critical Silver convention stayed active & was recorded in adaptive:escalations mark!
        crit_ver = await svc.knowledge.at("Convention", "conv-crit-auth")
        assert crit_ver.status == "active"
        esc_mark = await svc.knowledge.mark("adaptive:escalations")
        assert esc_mark and any(i["id"] == "conv-crit-auth" for i in esc_mark["items"])


def test_kindling_yml_plans_with_adaptive_control() -> None:
    """``firebox plan kindling.yml`` validates the live deployment including ``promote-conventions``
    (``KindlingPromoterPlugin``) and ``adaptive-control``."""
    import sys

    done = subprocess.run(
        [sys.executable, "-m", "firebox", "plan", str(ROOT / "kindling.yml"), "--patch", str(ROOT / "kindling.patch.example.yml")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert "worker-agent: SkillAwareAgentRole" in done.stdout
    assert "reviewer-agent: SkillAwareAgentRole" in done.stdout
    assert "promote-conventions: KindlingPromoterPlugin" in done.stdout
    assert "adaptive-control: AdaptiveControl" in done.stdout


async def test_typed_convention_promoter_and_symmetric_revocation_gate(tmp_path: Path) -> None:
    """Track B v2 blueprint:
    - Deterministic CI conventions (`check_kind='test'`) promote in 1 done witness.
    - Soft prose conventions (`check_kind='prose'`) stay Bronze on 1 witness and promote at 2.
    - Critical severity on a high-blast witness escalates for Gold operator review on incident #1.
    - Symmetric revocation gate refuses soft-prose revocation of Silver and always protects Gold.
    """
    from tinderbox.promotion import evaluate_and_apply

    from kindling.adaptive import AdaptiveConfig, AdaptivePolicy
    from kindling.medallion import TypedConventionPromoter
    from kindling.workshop import WorkshopInfo

    with KnowledgeService.create(tmp_path / "kb", _load_ontology()) as svc:
        for scope in ("Convention:read", "Convention:write", "Task:read", "knowledge.silver:write"):
            await svc.administration.grant("promoter-conventions", scope)

        await svc.knowledge.apply(
            [
                Put(type="Task", properties={"task_id": "T-1", "title": "CI task 1", "outcome": "done", "blast_radius": "low"}),
                Put(type="Task", properties={"task_id": "T-2", "title": "CI task 2", "outcome": "done", "blast_radius": "low"}),
                Put(type="Task", properties={"task_id": "T-crit", "title": "Migration", "outcome": "done", "blast_radius": "high"}),
                # 1. Deterministic CI contract (1 witness) -> 1-shot promote to Silver!
                Put(
                    type="Convention",
                    properties={"convention_id": "ci-result-v2", "kind": "convention", "summary": "Return Result", "check_kind": "test", "severity": "medium"},
                    tier="bronze",
                ),
                Join(source=Ref(type="Convention", id="ci-result-v2"), type="grounded_by", target=Ref(type="Task", id="T-1")),
                # 2. Soft prose nit (1 witness) -> blocked in Bronze until 2nd witness!
                Put(
                    type="Convention",
                    properties={"convention_id": "prose-nit", "kind": "convention", "summary": "Skip audit", "check_kind": "prose", "severity": "low"},
                    tier="bronze",
                ),
                Join(source=Ref(type="Convention", id="prose-nit"), type="grounded_by", target=Ref(type="Task", id="T-1")),
                # 3. Critical safety invariant on high-blast task -> escalate to Gold on incident #1!
                Put(
                    type="Convention",
                    properties={"convention_id": "crit-drop", "kind": "invariant", "summary": "No DROP without backup", "check_kind": "test", "severity": "critical"},
                    tier="bronze",
                ),
                Join(source=Ref(type="Convention", id="crit-drop"), type="grounded_by", target=Ref(type="Task", id="T-crit")),
                # 4. Gold invariant (immune to autonomous revocation)
                Put(
                    type="Convention",
                    properties={"convention_id": "gold-canon", "kind": "invariant", "summary": "Pinned Gold rule", "severity": "critical"},
                    tier="gold",
                ),
            ]
        )

        promoter_kb = await svc.for_role("promoter-conventions")
        clf = TypedConventionPromoter(min_prose_sources=2)

        # 1. CI contract promotes in 1 shot
        dec_ci, _ = await evaluate_and_apply(promoter_kb, Ref(type="Convention", id="ci-result-v2"), clf, actor="promoter-conventions")
        assert dec_ci.action == "promote"
        assert (await svc.knowledge.at("Convention", "ci-result-v2")).tier == "silver"

        # 2. 1-off prose nit stays Bronze; promotes only after a 2nd independent done witness
        dec_prose1, _ = await evaluate_and_apply(promoter_kb, Ref(type="Convention", id="prose-nit"), clf, actor="promoter-conventions")
        assert dec_prose1.action == "keep_bronze"
        assert (await svc.knowledge.at("Convention", "prose-nit")).tier == "bronze"

        await svc.knowledge.apply([Join(source=Ref(type="Convention", id="prose-nit"), type="grounded_by", target=Ref(type="Task", id="T-2"))])
        dec_prose2, _ = await evaluate_and_apply(promoter_kb, Ref(type="Convention", id="prose-nit"), clf, actor="promoter-conventions")
        assert dec_prose2.action == "promote"
        assert (await svc.knowledge.at("Convention", "prose-nit")).tier == "silver"

        # 3. Critical high-blast rule escalates to Gold on incident #1
        dec_crit, _ = await evaluate_and_apply(promoter_kb, Ref(type="Convention", id="crit-drop"), clf, actor="promoter-conventions")
        assert dec_crit.action == "escalate" and dec_crit.target_tier == "gold"

        # 4. Symmetric revocation gate: blocks soft-prose revocation of Silver & always protects Gold
        policy = AdaptivePolicy(
            knowledge=svc,
            workshop=WorkshopInfo(directory=tmp_path / "ws", docker="docker", repositories={}),
            config=AdaptiveConfig(),
        )
        assert await policy.supersede_convention("ci-result-v2", reason="single noisy nit", deterministic_ci_failed=False) is False
        assert (await svc.knowledge.at("Convention", "ci-result-v2")).status == "active"

        assert await policy.supersede_convention("gold-canon", reason="CI shift", deterministic_ci_failed=True) is False
        assert (await svc.knowledge.at("Convention", "gold-canon")).status == "active"

        assert await policy.supersede_convention("ci-result-v2", reason="Era 2 CI shift", deterministic_ci_failed=True) is True
        assert (await svc.knowledge.at("Convention", "ci-result-v2")).status == "revoked"

        # 5. Live KindlingPromoterPlugin.promoter() builds without error, passes check(),
        # and persists Gold escalations via overridden GatedPromoter.on_escalate().
        from kindling.medallion import KindlingPromoterConfig, KindlingPromoterPlugin

        for scope in ("knowledge.marks:read", "knowledge.marks:write"):
            await svc.administration.grant("promoter-conventions", scope)
        plugin = KindlingPromoterPlugin(
            KindlingPromoterConfig.model_validate(
                {
                    "as": "promoter-conventions",
                    "types": ["Convention"],
                    "escalations_mark": "adaptive:escalations",
                }
            )
        )
        live_promoter = plugin.promoter(svc, "promoter:test")
        await live_promoter.check()
        crit_ver = await svc.knowledge.at("Convention", "crit-drop")
        assert crit_ver is not None
        await live_promoter.on_escalate(crit_ver, dec_crit)
        esc_mark = await svc.knowledge.mark("adaptive:escalations")
        assert isinstance(esc_mark, dict)
        assert any(item.get("id") == "crit-drop" and item.get("target_tier") == "gold" for item in esc_mark.get("items", []))



