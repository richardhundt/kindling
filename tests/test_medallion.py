"""Unit and in-process ASGI tests for Tinderbox 0.5.0 Medallion authority tiers
(Bronze / Silver / Gold), native entity_versions hydration, and PromoterPlugin."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import yaml
from firebox import Context, Kernel, Plugin
from tinderbox.gate import Gate, PermissionDeniedError
from tinderbox.knowledge import Grounding, Merge, Ontology, Put, Ref
from tinderbox.promotion import GatedPromoter, build_classifier
from tinderbox.rest import KnowledgeRoutes, RestApp
from tinderbox.service import KnowledgeService

from kindling.hydration import hydrate_task_context
from kindling.makeup import Reader
from kindling.medallion import (
    AuthorityError,
    iso_utc,
    promote_record,
    revoke_record,
)

ROOT = Path(__file__).resolve().parents[1]


def _load_ontology() -> Ontology:
    return Ontology.model_validate(yaml.safe_load((ROOT / "ontology.yml").read_text(encoding="utf-8")))


async def test_hydration_enforces_medallion_wall_and_valid_time_revocation(tmp_path: Path) -> None:
    """Bronze conventions never hydrate; Gold sorts before Silver; TTL expiry and
    revocation remove conventions and pass notes instantaneously via native ``entity_versions``."""
    now = datetime.now(timezone.utc)
    with KnowledgeService.create(tmp_path / "kb", _load_ontology()) as service:
        kb = service.knowledge
        await kb.put("Project", {"project_id": "demo", "name": "Demo"})
        await kb.put("Task", {"task_id": "T-1", "title": "Fix bug"})
        await kb.link(Ref(type="Task", id="T-1"), "of_project", Ref(type="Project", id="demo"))

        # Gold canon convention
        await kb.apply(
            [
                Put(
                    type="Convention",
                    properties={
                        "convention_id": "c-gold",
                        "kind": "invariant",
                        "summary": "Never write secrets into tracked YAML.",
                    },
                    tier="gold",
                    authored_by="operator",
                    grounding="docs/security.md",
                )
            ]
        )
        # Silver grounded convention (10d valid window)
        await kb.put(
            "Convention",
            {
                "convention_id": "c-silver",
                "kind": "pitfall",
                "summary": "Pass strict=True to GroupOf checks.",
            },
        )
        await kb.promote(
            "Convention",
            "c-silver",
            tier="silver",
            actor="promoter-conventions",
            grounding=Grounding(scheme="witness", summary="commit:abc1234", refs=[Ref(type="Task", id="T-1")]),
            valid_to=iso_utc(now + timedelta(days=10)),
        )
        # Bronze agent hunch — default_tier=bronze from ontology.yml; MUST NEVER hydrate!
        await kb.put(
            "Convention",
            {
                "convention_id": "c-bronze",
                "kind": "convention",
                "summary": "Heresy: build a second shadow database.",
            },
        )
        # Expired Silver convention
        await kb.put(
            "Convention",
            {
                "convention_id": "c-expired",
                "kind": "pitfall",
                "summary": "Stale workaround from last quarter.",
            },
        )
        await kb.promote(
            "Convention",
            "c-expired",
            tier="silver",
            actor="promoter-conventions",
            grounding="commit:old000",
            valid_to=iso_utc(now - timedelta(days=1)),
        )
        for cid in ("c-gold", "c-silver", "c-bronze", "c-expired"):
            await kb.link(Ref(type="Convention", id=cid), "applies_to_project", Ref(type="Project", id="demo"))

        # Active (auto 7d bronze_ttl) vs expired Bronze PassNotes
        await kb.put(
            "PassNote",
            {
                "pass_id": "T-1.p1",
                "attempt": 1,
                "dead_ends": "Do not mock sqlite cursor.",
            },
        )
        await kb.apply(
            [
                Put(
                    type="PassNote",
                    properties={
                        "pass_id": "T-1.p0",
                        "attempt": 0,
                        "dead_ends": "Old expired dead end.",
                    },
                    tier="bronze",
                    valid_to=iso_utc(now - timedelta(days=1)),
                    authored_by="Work/worker",
                )
            ]
        )
        await kb.link(Ref(type="PassNote", id="T-1.p1"), "note_of", Ref(type="Task", id="T-1"))
        await kb.link(Ref(type="PassNote", id="T-1.p0"), "note_of", Ref(type="Task", id="T-1"))

        text = await hydrate_task_context(kb, "T-1", as_of=now + timedelta(seconds=1))
        assert "[gold · canon]" in text
        assert "c-gold" in text
        assert "[silver · verified]" in text
        assert "c-silver" in text
        assert "commit:abc1234" in text
        assert text.index("c-gold") < text.index("c-silver")
        assert "c-bronze" not in text
        assert "shadow database" not in text
        assert "c-expired" not in text
        assert "[bronze · ephemeral, non-binding" in text
        assert "Do not mock sqlite cursor." in text
        assert "Old expired dead end." not in text

        # Instant revocation removes c-silver immediately
        await revoke_record(kb, "Convention", "c-silver", actor="oscar", reason="superseded by fix", now=now)
        after = await hydrate_task_context(kb, "T-1", as_of=now + timedelta(seconds=2))
        assert "c-silver" not in after
        assert "c-gold" in after


async def test_promotion_gates_require_grounding_for_silver_and_operator_for_gold(tmp_path: Path) -> None:
    """Bronze -> Silver requires empirical grounding; -> Gold requires operator authority;
    append-only ``entity_versions`` preserves every state transition without mutating domain properties."""
    now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
    with KnowledgeService.create(tmp_path / "kb", _load_ontology()) as service:
        kb = service.knowledge
        await kb.put(
            "Convention",
            {
                "convention_id": "c-cand",
                "kind": "pitfall",
                "summary": "Always normalize paths before prefix matching.",
            },
        )
        v0 = await kb.at("Convention", "c-cand")
        assert v0.tier == "bronze"
        assert v0.valid_to is not None  # auto 7d bronze_ttl from ontology.yml extensions.tinderbox

        # Ungrounded Silver promotion fails mechanically
        with pytest.raises(AuthorityError, match="empirical grounding"):
            await promote_record(kb, "Convention", "c-cand", target_tier="silver", actor="promoter", now=now)

        # Grounded Silver promotion succeeds and sets 30d TTL
        silver = await promote_record(
            kb,
            "Convention",
            "c-cand",
            target_tier="silver",
            actor="promoter",
            grounding="commit:1234567; pytest tests/test_hydration.py",
            now=now,
        )
        assert silver.tier == "silver"
        assert silver.valid_to == iso_utc(now + timedelta(days=30))
        assert "tier" not in (silver.properties or {})

        # Non-operator cannot promote to Gold
        with pytest.raises(AuthorityError, match="gold authority"):
            await promote_record(kb, "Convention", "c-cand", target_tier="gold", actor="promoter", is_operator=False, now=now)

        # Operator promotes to Gold and clears expiry
        gold = await promote_record(kb, "Convention", "c-cand", target_tier="gold", actor="oscar", is_operator=True, now=now)
        assert gold.tier == "gold"
        assert gold.valid_to is None

        # Superseding creates a supersedes edge
        await kb.apply(
            [
                Put(
                    type="Convention",
                    properties={"convention_id": "c-v2", "kind": "invariant", "summary": "Normalized paths v2."},
                    tier="gold",
                    authored_by="oscar",
                )
            ]
        )
        revoked = await revoke_record(kb, "Convention", "c-cand", actor="oscar", superseded_by="c-v2", now=now)
        assert revoked.status == "superseded"
        links = await kb.links(type="supersedes")
        assert any(lk.source.id == "c-v2" and lk.target.id == "c-cand" for lk in links)

        history = await kb.history("Convention", "c-cand")
        assert [v.op for v in history] == ["put", "promote", "promote", "revoke"]
        assert [v.tier for v in history] == ["bronze", "silver", "gold", "gold"]


async def test_convention_promoter_requires_corroboration_and_done_task_witness(tmp_path: Path) -> None:
    """Kindling's declarative ``promote-conventions`` classifier requires both >=2 distinct authors
    AND a ``grounded_by`` link to a completed (``outcome == 'done'``) Task."""
    with KnowledgeService.create(tmp_path / "kb", _load_ontology()) as svc:
        admin = svc.administration
        for scope in (
            "Convention:read",
            "Convention:write",
            "Task:read",
            "knowledge.marks:read",
            "knowledge.marks:write",
            "knowledge.silver:write",
        ):
            await admin.grant("promoter-conventions", scope)

        clf = build_classifier(
            {
                "kind": "all_of",
                "rules": [
                    {"kind": "corroboration", "min_sources": 2, "distinct_authors": True},
                    {"kind": "witness", "link_type": "grounded_by", "target_property": "outcome", "expected_value": "done"},
                ],
            }
        )
        promoter = GatedPromoter(svc, "promoter-conventions", ["Convention"], clf, name="promoter:conventions")
        await promoter.check()

        await svc.knowledge.put("Task", {"task_id": "T-10", "title": "Fix race", "outcome": "done"})
        await svc.knowledge.apply(
            [
                Put(
                    type="Convention",
                    properties={"convention_id": "conv-race", "kind": "pitfall", "summary": "Hold lock across read+apply."},
                    authored_by="Work/worker",
                )
            ]
        )
        await svc.knowledge.link(Ref(type="Convention", id="conv-race"), "grounded_by", Ref(type="Task", id="T-10"))

        # Single author -> stays Bronze!
        out1 = await promoter.step()
        assert [(r.id, d.action) for r, d in out1] == [("conv-race", "keep_bronze")]
        assert (await svc.knowledge.at("Convention", "conv-race")).tier == "bronze"

        # Independent reviewer corroborates -> auto-promoted to Silver with structured Grounding!
        await svc.knowledge.apply(
            [
                Merge(
                    type="Convention",
                    properties={"convention_id": "conv-race", "summary": "Hold lock across read+apply."},
                    authored_by="Work/reviewer",
                )
            ]
        )
        out2 = await promoter.step()
        assert [(r.id, d.action) for r, d in out2] == [("conv-race", "promote")]
        promoted = await svc.knowledge.at("Convention", "conv-race")
        assert promoted.tier == "silver"
        assert promoted.grounding_detail is not None
        assert Ref(type="Task", id="T-10") in promoted.grounding_detail.refs


def test_makeup_reader_emits_pure_domain_properties_deterministically(tmp_path: Path) -> None:
    """Git-synced primitives.yaml entities emit pure domain properties without polluting them with medallion fields."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "arch.md").write_text("# Architecture\n\nCore rules.\n", encoding="utf-8")
    manifest = tmp_path / "primitives.yaml"
    manifest.write_text(
        "primitives:\n"
        "  - id: core\n"
        "    name: Core\n"
        "    summary: Core module\n"
        "    docs: [docs/arch.md]\n",
        encoding="utf-8",
    )
    first = Reader(tmp_path).read(manifest, "demo", "Demo")
    second = Reader(tmp_path).read(manifest, "demo", "Demo")
    assert first.entities == second.entities
    comp = first.entities[("Component", "demo:core")]
    assert "tier" not in comp and "status" not in comp and "authored_by" not in comp
    doc = first.entities[("Document", "demo:docs/arch.md")]
    assert doc["path"] == "docs/arch.md" and "grounding" not in doc


async def test_medallion_http_routes_enforce_silver_and_gold_gates(tmp_path: Path) -> None:
    """In-process ASGI test verifying Tinderbox 0.5.0 /medallion, /versions, and /history routes."""
    kb_dir = tmp_path / "kb"
    with KnowledgeService.create(kb_dir, _load_ontology()) as service:
        admin = service.administration
        oscar_key = await admin.add("oscar")
        await admin.bind("oscar", "operator")
        promo_key = await admin.add("promo-bot")
        await admin.bind("promo-bot", "promoter")
        worker_key = await admin.add("worker-bot")
        await admin.bind("worker-bot", "worker")

        for scope in ("Convention:read", "Convention:write", "knowledge.gold:write"):
            await admin.grant("operator", scope)
        for scope in ("Convention:read", "Convention:write", "knowledge.silver:write"):
            await admin.grant("promoter", scope)
        for scope in ("Convention:read", "Convention:write"):
            await admin.grant("worker", scope)

        await service.knowledge.put(
            "Convention",
            {"convention_id": "conv-1", "kind": "pitfall", "summary": "Check empty input."},
        )

        rest = RestApp(service.identity, service.gate, title="Medallion Test")

        class _Stub(Plugin):
            provides = (KnowledgeService, RestApp, Gate)

            async def mount(self, ctx: Context) -> None:
                ctx.provide(KnowledgeService, service)
                ctx.provide(RestApp, rest)
                ctx.provide(Gate, service.gate)

        kernel = Kernel({"stub": _Stub(), "knowledge-routes": KnowledgeRoutes()}, root=tmp_path)
        async with kernel:
            w_tok = (await service.token("worker-bot", worker_key, "worker")).text
            p_tok = (await service.token("promo-bot", promo_key, "promoter")).text
            o_tok = (await service.token("oscar", oscar_key, "operator")).text
            w_hdr = {"Authorization": f"Bearer {w_tok}"}
            p_hdr = {"Authorization": f"Bearer {p_tok}"}
            o_hdr = {"Authorization": f"Bearer {o_tok}"}

            transport = httpx.ASGITransport(app=rest.serving())
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # Worker cannot self-promote to silver (403)
                r0 = await client.post("/medallion/Convention/conv-1/promote", json={"target_tier": "silver", "grounding": "self"}, headers=w_hdr)
                assert r0.status_code == 403
                # Promoter without grounding -> 422
                r1 = await client.post("/medallion/Convention/conv-1/promote", json={"target_tier": "silver"}, headers=p_hdr)
                assert r1.status_code == 422
                # Promoter with grounding -> 200
                r2 = await client.post(
                    "/medallion/Convention/conv-1/promote",
                    json={"target_tier": "silver", "grounding": "commit:deadbeef"},
                    headers=p_hdr,
                )
                assert r2.status_code == 200 and r2.json()["tier"] == "silver"
                # Promoter cannot promote to Gold (403)
                r3 = await client.post("/medallion/Convention/conv-1/promote", json={"target_tier": "gold"}, headers=p_hdr)
                assert r3.status_code == 403
                # Operator promotes to Gold (200)
                r4 = await client.post("/medallion/Convention/conv-1/promote", json={"target_tier": "gold"}, headers=o_hdr)
                assert r4.status_code == 200 and r4.json()["tier"] == "gold"
                # Versions & history routes expose bi-temporal audit log
                hist = await client.get("/history/Convention/conv-1", headers=w_hdr)
                assert hist.status_code == 200 and len(hist.json()) == 3
                vers = await client.get("/versions/Convention?min_tier=gold", headers=w_hdr)
                assert vers.status_code == 200 and [v["id"] for v in vers.json()] == ["conv-1"]


async def test_operating_profile_skill_artifact_and_bronze_only_reflector(tmp_path: Path) -> None:
    """OperatingProfile, SkillArtifact, and task-clock extensions validate cleanly,
    and a Bronze-only reflector role can propose hypotheses + persist Elephant marks
    without ever being able to self-promote to Silver or Gold."""
    ontology = _load_ontology()
    for label, expected_bronze_tasks, expected_silver_tasks in (("Convention", 12, 15), ("OperatingProfile", 5, 20), ("SkillArtifact", 5, 20)):
        et = ontology.entity_type(label)
        k_ext = et.extensions["kindling"]
        assert k_ext["clock"] == "tasks"
        assert k_ext["bronze_ttl_tasks"] == expected_bronze_tasks
        assert k_ext["silver_ttl_tasks"] == expected_silver_tasks
        assert k_ext["hydrate_min_tier"] == "silver"

    with KnowledgeService.create(tmp_path / "kb", ontology) as service:
        admin = service.administration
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

        await service.knowledge.put("Project", {"project_id": "demo", "name": "Demo", "task_seq": 3})
        await service.knowledge.apply(
            [
                Put(
                    type="Component",
                    properties={
                        "component_id": "demo:auth",
                        "name": "Auth",
                        "criticality": "critical",
                        "sensitive_paths": ["src/auth/**"],
                        "task_seq": 2,
                    },
                    tier="gold",
                    authored_by="makeup:primitives.yaml",
                ),
            ]
        )
        await service.knowledge.put(
            "Task",
            {
                "task_id": "T-1",
                "title": "Tighten token checks",
                "kind": "bug",
                "risk": "low",
                "blast_radius": "high",
                "blast_reason": "touched src/auth/jwt.py",
                "stop_reason": "budget_progress",
                "tokens_used": 42000,
            },
        )

        reflector_kb = await service.for_role("reflector")
        # Reflector can propose Bronze OperatingProfile, SkillArtifact, and role-scoped Convention
        await reflector_kb.apply(
            [
                Put(
                    type="OperatingProfile",
                    properties={
                        "profile_id": "demo:auth:bug:low",
                        "task_kind": "bug",
                        "risk": "low",
                        "passes": 3,
                        "max_depth": 1,
                        "turn_limit": 40,
                        "timeout_s": 600,
                        "token_budget": 120000,
                        "auto_merge_max_blast": "low",
                        "created_epoch": 3,
                        "valid_until_epoch": 8,
                    },
                    authored_by="reflector",
                ),
                Put(
                    type="SkillArtifact",
                    properties={
                        "skill_id": "auth-checks-v1",
                        "artifact_kind": "skill",
                        "target_roles": ["Work/worker"],
                        "summary": "Verify JWT expiry edge cases",
                        "body": "# Auth checks\nAlways test expired and malformed tokens.",
                        "token_estimate": 45,
                        "created_epoch": 3,
                        "valid_until_epoch": 8,
                    },
                    authored_by="reflector",
                ),
                Put(
                    type="Convention",
                    properties={
                        "convention_id": "conv-lint-1",
                        "kind": "pitfall",
                        "summary": "Always include from __future__ import annotations.",
                        "target_roles": ["Work/worker"],
                        "severity": "low",
                        "check_kind": "lint",
                        "created_epoch": 3,
                        "valid_until_epoch": 8,
                    },
                    authored_by="reflector",
                ),
            ]
        )
        await reflector_kb.link(Ref(type="OperatingProfile", id="demo:auth:bug:low"), "profile_for_component", Ref(type="Component", id="demo:auth"))
        await reflector_kb.link(Ref(type="OperatingProfile", id="demo:auth:bug:low"), "profile_grounded_by", Ref(type="Task", id="T-1"))

        # Reflector persists Elephant memory/cursor in marks
        await reflector_kb.apply([], mark=("reflector:foreman", {"last_seq": 10, "summary": "Auth tasks clipped at turn 30."}))
        assert (await reflector_kb.mark("reflector:foreman"))["last_seq"] == 10

        # Reflector CANNOT self-promote any proposal to Silver or Gold
        with pytest.raises(PermissionDeniedError):
            await reflector_kb.promote(
                "OperatingProfile",
                "demo:auth:bug:low",
                tier="silver",
                actor="reflector",
                grounding="self-promotion",
            )
        with pytest.raises(PermissionDeniedError):
            await reflector_kb.apply(
                [
                    Put(
                        type="OperatingProfile",
                        properties={"profile_id": "demo:ceiling", "is_ceiling": True, "passes": 10},
                        tier="gold",
                        authored_by="reflector",
                    )
                ]
            )
