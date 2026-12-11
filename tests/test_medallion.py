"""Unit and in-process ASGI tests for Medallion authority tiers (Bronze / Silver / Gold)
and valid-time epistemic hydration governance."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import yaml
from firebox import Context, Kernel, Plugin
from tinderbox.gate import Gate
from tinderbox.knowledge import Ontology, Ref
from tinderbox.rest import KnowledgeRoutes, RestApp
from tinderbox.service import KnowledgeService

from kindling.hydration import hydrate_task_context
from kindling.makeup import Reader
from kindling.medallion import (
    AuthorityError,
    iso_utc,
    promote_record,
    revoke_record,
    stamp_bronze,
    stamp_gold,
)

ROOT = Path(__file__).resolve().parents[1]


def _load_ontology() -> Ontology:
    return Ontology.model_validate(yaml.safe_load((ROOT / "ontology.yml").read_text(encoding="utf-8")))


async def test_hydration_enforces_medallion_wall_and_valid_time_revocation(tmp_path: Path) -> None:
    """Bronze conventions never hydrate; Gold sorts before Silver; TTL expiry and
    revocation remove conventions and pass notes instantaneously at ``as_of``."""
    now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
    with KnowledgeService.create(tmp_path / "kb", _load_ontology()) as service:
        kb = service.knowledge
        await kb.put("Project", {"project_id": "demo", "name": "Demo"})
        await kb.put("Task", {"task_id": "T-1", "title": "Fix bug"})
        await kb.link(Ref(type="Task", id="T-1"), "of_project", Ref(type="Project", id="demo"))

        # Gold canon convention
        await kb.put(
            "Convention",
            {
                "convention_id": "c-gold",
                "kind": "invariant",
                "summary": "Never write secrets into tracked YAML.",
                **stamp_gold(authored_by="operator", grounding="docs/security.md"),
            },
        )
        # Silver grounded convention (30d TTL)
        await kb.put(
            "Convention",
            {
                "convention_id": "c-silver",
                "kind": "pitfall",
                "summary": "Pass strict=True to GroupOf checks.",
                "tier": "silver",
                "status": "active",
                "valid_from": iso_utc(now - timedelta(days=1)),
                "valid_to": iso_utc(now + timedelta(days=10)),
                "authored_by": "Work/reviewer",
                "grounding": "commit:abc1234",
            },
        )
        # Bronze agent hunch — MUST NEVER hydrate as binding convention!
        await kb.put(
            "Convention",
            {
                "convention_id": "c-bronze",
                "kind": "convention",
                "summary": "Heresy: build a second shadow database.",
                **stamp_bronze(authored_by="Work/worker", now=now),
            },
        )
        # Expired Silver convention
        await kb.put(
            "Convention",
            {
                "convention_id": "c-expired",
                "kind": "pitfall",
                "summary": "Stale workaround from last quarter.",
                "tier": "silver",
                "status": "active",
                "valid_from": iso_utc(now - timedelta(days=40)),
                "valid_to": iso_utc(now - timedelta(days=1)),
                "authored_by": "Work/reviewer",
                "grounding": "commit:old000",
            },
        )
        for cid in ("c-gold", "c-silver", "c-bronze", "c-expired"):
            await kb.link(Ref(type="Convention", id=cid), "applies_to_project", Ref(type="Project", id="demo"))

        # Active vs expired Bronze PassNotes
        await kb.put(
            "PassNote",
            {
                "pass_id": "T-1.p1",
                "attempt": 1,
                "dead_ends": "Do not mock sqlite cursor.",
                **stamp_bronze(authored_by="Work/worker", now=now, ttl=timedelta(days=7)),
            },
        )
        await kb.put(
            "PassNote",
            {
                "pass_id": "T-1.p0",
                "attempt": 0,
                "dead_ends": "Old expired dead end.",
                **stamp_bronze(authored_by="Work/worker", now=now - timedelta(days=14), ttl=timedelta(days=7)),
            },
        )
        await kb.link(Ref(type="PassNote", id="T-1.p1"), "note_of", Ref(type="Task", id="T-1"))
        await kb.link(Ref(type="PassNote", id="T-1.p0"), "note_of", Ref(type="Task", id="T-1"))

        text = await hydrate_task_context(kb, "T-1", as_of=now)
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

        # Instant revocation removes c-silver immediately at now + 1s, while time-travel as_of=now-1m still sees it!
        await revoke_record(kb, "Convention", "c-silver", actor="oscar", reason="superseded by fix", now=now)
        after = await hydrate_task_context(kb, "T-1", as_of=now + timedelta(seconds=1))
        assert "c-silver" not in after
        assert "c-gold" in after


async def test_promotion_gates_require_grounding_for_silver_and_operator_for_gold(tmp_path: Path) -> None:
    """Bronze -> Silver requires empirical grounding; -> Gold requires operator authority."""
    now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
    with KnowledgeService.create(tmp_path / "kb", _load_ontology()) as service:
        kb = service.knowledge
        await kb.put(
            "Convention",
            {
                "convention_id": "c-cand",
                "kind": "pitfall",
                "summary": "Always normalize paths before prefix matching.",
                **stamp_bronze(authored_by="Work/worker", now=now),
            },
        )

        # Ungrounded Silver promotion fails mechanically
        with pytest.raises(AuthorityError, match="empirical grounding"):
            await promote_record(kb, "Convention", "c-cand", target_tier="silver", actor="Work/reviewer", now=now)

        # Grounded Silver promotion succeeds and sets 30d TTL
        silver = await promote_record(
            kb,
            "Convention",
            "c-cand",
            target_tier="silver",
            actor="Work/reviewer",
            grounding="commit:1234567; pytest tests/test_hydration.py",
            now=now,
        )
        assert silver.properties["tier"] == "silver"
        assert silver.properties["valid_to"] == iso_utc(now + timedelta(days=30))

        # Non-operator cannot promote to Gold
        with pytest.raises(AuthorityError, match="gold authority"):
            await promote_record(kb, "Convention", "c-cand", target_tier="gold", actor="Work/reviewer", is_operator=False, now=now)

        # Operator promotes to Gold and clears expiry
        gold = await promote_record(kb, "Convention", "c-cand", target_tier="gold", actor="oscar", is_operator=True, now=now)
        assert gold.tier == "gold"
        assert gold.valid_to is None
        assert gold.properties["tier"] == "gold"
        assert gold.properties.get("valid_to") is None

        # Superseding creates a supersedes edge
        await kb.put(
            "Convention",
            {
                "convention_id": "c-v2",
                "kind": "invariant",
                "summary": "Normalized paths v2.",
                **stamp_gold(authored_by="oscar"),
            },
        )
        revoked = await revoke_record(kb, "Convention", "c-cand", actor="oscar", superseded_by="c-v2", now=now)
        assert revoked.status == "superseded"
        assert revoked.properties["status"] == "superseded"
        links = await kb.links(type="supersedes")
        assert any(lk.source.id == "c-v2" and lk.target.id == "c-cand" for lk in links)

        # Append-only bi-temporal history preserved every state transition
        history = await kb.history("Convention", "c-cand")
        assert [v.op for v in history] == ["put", "promote", "promote", "revoke"]
        assert [v.tier for v in history] == ["bronze", "silver", "gold", "gold"]


def test_makeup_reader_stamps_gold_deterministically(tmp_path: Path) -> None:
    """Git-synced primitives.yaml entities carry deterministic Gold stamps without wall-clock churn."""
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
    assert comp["tier"] == "gold"
    assert comp["status"] == "active"
    assert comp["authored_by"] == "makeup:primitives.yaml"
    doc = first.entities[("Document", "demo:docs/arch.md")]
    assert doc["tier"] == "gold"
    assert doc["grounding"] == "docs/arch.md"


async def test_medallion_http_routes_enforce_operator_gold_gate(tmp_path: Path) -> None:
    """In-process ASGI test verifying Tinderbox 0.4.0 native /medallion and /history routes."""
    kb_dir = tmp_path / "kb"
    with KnowledgeService.create(kb_dir, _load_ontology()) as service:
        admin = service.administration
        oscar_key = await admin.add("oscar")
        await admin.bind("oscar", "operator")
        worker_key = await admin.add("worker-bot")
        await admin.bind("worker-bot", "worker")
        await admin.grant("operator", "Convention:read")
        await admin.grant("operator", "Convention:write")
        await admin.grant("operator", "knowledge.gold:write")
        await admin.grant("worker", "Convention:read")
        await admin.grant("worker", "Convention:write")

        await service.knowledge.put(
            "Convention",
            {
                "convention_id": "conv-1",
                "kind": "pitfall",
                "summary": "Check empty input.",
                **stamp_bronze(authored_by="worker-bot"),
            },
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
            o_tok = (await service.token("oscar", oscar_key, "operator")).text
            w_hdr = {"Authorization": f"Bearer {w_tok}"}
            o_hdr = {"Authorization": f"Bearer {o_tok}"}

            transport = httpx.ASGITransport(app=rest.serving())
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # Worker cannot promote to silver without grounding (422)
                r1 = await client.post("/medallion/Convention/conv-1/promote", json={"target_tier": "silver"}, headers=w_hdr)
                assert r1.status_code == 422
                # Worker can promote to silver WITH grounding (200)
                r2 = await client.post(
                    "/medallion/Convention/conv-1/promote",
                    json={"target_tier": "silver", "grounding": "commit:deadbeef"},
                    headers=w_hdr,
                )
                assert r2.status_code == 200
                assert r2.json()["tier"] == "silver"
                assert r2.json()["properties"]["tier"] == "silver"
                # Worker CANNOT promote to gold (403 — missing knowledge.gold:write)
                r3 = await client.post("/medallion/Convention/conv-1/promote", json={"target_tier": "gold"}, headers=w_hdr)
                assert r3.status_code == 403

                # Operator principal WITH knowledge.gold:write CAN promote to gold (200) and revoke (200)
                r4 = await client.post("/medallion/Convention/conv-1/promote", json={"target_tier": "gold"}, headers=o_hdr)
                assert r4.status_code == 200
                assert r4.json()["tier"] == "gold"

                r5 = await client.post("/medallion/Convention/conv-1/revoke", json={"reason": "no longer applies"}, headers=o_hdr)
                assert r5.status_code == 200
                assert r5.json()["status"] == "revoked"

                # Bi-temporal append-only history endpoint returns every version in order
                r6 = await client.get("/history/Convention/conv-1", headers=o_hdr)
                assert r6.status_code == 200
                hist = r6.json()
                assert [v["op"] for v in hist] == ["put", "promote", "promote", "revoke"]
                assert [v["tier"] for v in hist] == ["bronze", "silver", "gold", "gold"]
