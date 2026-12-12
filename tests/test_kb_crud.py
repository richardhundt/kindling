"""Tests for the Knowledge Base CRUD HTTP contract consumed by <kindling-knowledge>."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import httpx
import yaml

from tinderbox.knowledge import Ontology
from tinderbox.rest import create_app
from tinderbox.service import KnowledgeService

ONTOLOGY_PATH = Path(__file__).resolve().parent.parent / "ontology.yml"


def _encode_entity_path(entity_id: str) -> str:
    """Mirror ui/src/api.ts encodeEntityPath() for {id:path} routes."""
    return "/".join(quote(segment, safe="") for segment in entity_id.split("/"))


async def _setup_kb(root: Path) -> tuple[str, str]:
    ontology = Ontology.model_validate(yaml.safe_load(ONTOLOGY_PATH.read_text(encoding="utf-8")))
    with KnowledgeService.create(root / "kb", ontology) as svc:
        admin = svc.administration
        for entity_type in ("Project", "Component", "Document", "Section", "AcceptanceCriterion", "PassNote", "Convention"):
            await admin.grant("operator", f"{entity_type}:read")
            await admin.grant("operator", f"{entity_type}:write")
        await admin.grant("operator", "knowledge.silver:write")
        await admin.grant("operator", "knowledge.gold:write")
        await admin.grant("operator", "Task:read")

        for entity_type in ("Project", "Task", "AcceptanceCriterion", "Convention"):
            await admin.grant("lead", f"{entity_type}:read")
            await admin.grant("lead", f"{entity_type}:write")
        await admin.grant("lead", "PassNote:read")
        await admin.grant("lead", "Component:read")

        oscar_key = await admin.add("oscar")
        await admin.bind("oscar", "operator")
        olga_key = await admin.add("olga")
        await admin.bind("olga", "lead")

        oscar_token = (await svc.token("oscar", oscar_key, "operator")).text
        olga_token = (await svc.token("olga", olga_key, "lead")).text
        return oscar_token, olga_token


async def test_kb_crud_lifecycle_and_scope_gating(tmp_path: Path) -> None:
    oscar_token, olga_token = await _setup_kb(tmp_path)

    app = create_app(lambda: KnowledgeService.open(tmp_path / "kb"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers={"Authorization": f"Bearer {oscar_token}"},
        ) as oscar:
            # 1. Ontology & scopes introspection
            ont_resp = await oscar.get("/ontology")
            assert ont_resp.status_code == 200
            ont = ont_resp.json()
            labels = {et["label"] for et in ont["entity_types"]}
            assert {"Project", "Component", "Document", "Section", "Task", "AcceptanceCriterion", "PassNote", "Convention"} <= labels
            assert "ConventionKind" in ont["enumerations"]
            assert any(r["type"] == "applies_to_project" for r in ont["relationships"])

            scopes_resp = await oscar.get("/scopes")
            assert scopes_resp.status_code == 200
            scopes = set(scopes_resp.json())
            assert "Convention:write" in scopes
            assert "Task:read" in scopes
            assert "Task:write" not in scopes

            # 2. Seed a Project + verify paginated list (limit <= 100) + create/edit/search/link/delete a Convention
            proj_resp = await oscar.put("/entities/Project/kindling", json={"project_id": "kindling", "name": "Kindling"})
            assert proj_resp.status_code == 200
            list_resp = await oscar.get("/entities/Project", params={"limit": 100, "offset": 0})
            assert list_resp.status_code == 200
            assert len(list_resp.json()) == 1

            conv_resp = await oscar.put(
                "/entities/Convention/conv-1",
                json={
                    "convention_id": "conv-1",
                    "kind": "pitfall",
                    "summary": "Never block the event loop in async handlers",
                    "source": "PR #12",
                },
            )
            assert conv_resp.status_code == 200
            assert conv_resp.json()["properties"]["kind"] == "pitfall"

            # PATCH updates fields and removes properties set to null
            patch_resp = await oscar.patch(
                "/entities/Convention/conv-1",
                json={"kind": "invariant", "source": None},
            )
            assert patch_resp.status_code == 200
            patched = patch_resp.json()["properties"]
            assert patched["kind"] == "invariant"
            assert "source" not in patched

            # Trigram search finds the convention
            search_resp = await oscar.get("/search", params={"q": "event loop", "limit": 10, "least": 0.35})
            assert search_resp.status_code == 200
            hits = search_resp.json()
            assert any(h["entity"]["type"] == "Convention" and h["entity"]["id"] == "conv-1" for h in hits)

            # Create and inspect typed link
            link_body = {
                "type": "applies_to_project",
                "source": {"type": "Convention", "id": "conv-1"},
                "target": {"type": "Project", "id": "kindling"},
            }
            assert (await oscar.put("/links", json=link_body)).status_code == 204

            out_links = (await oscar.get("/links", params={"source_type": "Convention", "source_id": "conv-1"})).json()
            in_links = (await oscar.get("/links", params={"target_type": "Project", "target_id": "kindling"})).json()
            assert len(out_links) == 1
            assert len(in_links) == 1

            # Delete link explicitly (DELETE with JSON body)
            assert (await oscar.request("DELETE", "/links", json=link_body)).status_code == 204
            assert (await oscar.get("/links", params={"source_type": "Convention", "source_id": "conv-1"})).json() == []

            # Re-link then delete entity -> verifies cascade link deletion
            assert (await oscar.put("/links", json=link_body)).status_code == 204
            assert (await oscar.delete("/entities/Convention/conv-1")).status_code == 204
            assert (await oscar.get("/entities/Convention/conv-1")).status_code == 404
            assert (await oscar.get("/links", params={"target_type": "Project", "target_id": "kindling"})).json() == []

            # 3. Segment-encoded entity IDs containing '/' and '#' (Document/Section)
            section_id = "kindling:docs/design.md#overview"
            encoded = _encode_entity_path(section_id)
            sec_resp = await oscar.put(
                f"/entities/Section/{encoded}",
                json={"section_id": section_id, "heading": "Overview", "position": 1, "text": "Architecture overview."},
            )
            assert sec_resp.status_code == 200
            assert sec_resp.json()["id"] == section_id
            assert (await oscar.get(f"/entities/Section/{encoded}")).status_code == 200
            assert (await oscar.delete(f"/entities/Section/{encoded}")).status_code == 204

            # 4. Scope-gating: operator has Task:read only, not Task:write
            denied = await oscar.put("/entities/Task/T-denied", json={"task_id": "T-denied", "title": "Should fail"})
            assert denied.status_code == 403

        # 5. Work/lead can write Task and Convention, but cannot write Component
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers={"Authorization": f"Bearer {olga_token}"},
        ) as olga:
            assert (await olga.put("/entities/Task/T-1", json={"task_id": "T-1", "title": "Allowed"})).status_code == 200
            assert (await olga.put("/entities/Component/comp-1", json={"component_id": "comp-1", "name": "Denied"})).status_code == 403
