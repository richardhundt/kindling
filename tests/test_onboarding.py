"""In-process ASGI tests for dynamic project onboarding and auto-primitives sync."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import yaml
from firebox import Context, Kernel, Plugin
from tinderbox.gate import Gate
from tinderbox.identity import Identity
from tinderbox.knowledge import Ontology
from tinderbox.rest import RestApp
from tinderbox.runtime import Runtime
from tinderbox.service import KnowledgeService

from kindling.forge import ForgeConfig, ForgeProfileConfig, ForgeProjectConfig, ForgeSync
from kindling.workshop import WorkshopInfo

ONTOLOGY_PATH = Path(__file__).resolve().parent.parent / "ontology.yml"


def _stub_provider(
    *,
    service: KnowledgeService,
    rest: RestApp,
    runtime: Runtime,
    workshop_info: WorkshopInfo,
) -> Plugin:
    class _Stub(Plugin):
        provides = (KnowledgeService, Runtime, RestApp, Gate, WorkshopInfo)

        async def mount(self, ctx: Context) -> None:
            ctx.provide(KnowledgeService, service)
            ctx.provide(Runtime, runtime)
            ctx.provide(RestApp, rest)
            ctx.provide(Gate, service.gate)
            ctx.provide(WorkshopInfo, workshop_info)

    return _Stub()


async def test_dynamic_project_onboarding_profiles_and_auto_makeup(tmp_path: Path) -> None:
    ontology = Ontology.model_validate(yaml.safe_load(ONTOLOGY_PATH.read_text(encoding="utf-8")))
    # Create a real local git repo with primitives.yaml + doc
    repo = tmp_path / "sample-repo"
    (repo / "src" / "sample").mkdir(parents=True)
    (repo / "src" / "sample" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "arch.md").write_text("# Sample App\n\nOverview.\n", encoding="utf-8")
    (repo / "primitives.yaml").write_text(
        """version: 1
groups:
  - id: core
    name: Core
primitives:
  - id: app
    group: core
    name: Sample App
    summary: Main application module.
    code:
      - src/sample/
    test_cmd: pytest -q
    docs:
      - docs/arch.md
    adrs: []
""",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    token_file = tmp_path / "forge.key"
    token_file.write_text("super-secret-token-never-leaked\n", encoding="utf-8")

    with KnowledgeService.create(tmp_path / "kb", ontology) as service:
        admin = service.administration
        for scope in ("Project:read", "Project:write", "Task:read", "Task:write", "Component:read"):
            await admin.grant("forge", scope)
            await admin.grant("operator", scope)
        oscar_key = await admin.add("oscar")
        await admin.bind("oscar", "operator")

        rest = RestApp(service.identity, service.gate, title="Test")
        # Minimal Runtime subclass stub (no protocols needed for onboarding test)
        runtime_stub = Runtime.__new__(Runtime)
        runtime_stub.protocols = {}  # type: ignore[misc]
        workshop_info = WorkshopInfo(
            directory=tmp_path / "workspaces",
            docker="docker",
            repositories={},
            root=tmp_path,
            default_image="kindling-python:3.13",
            image_tools={"kindling-python:3.13": ["pytest"], "kindling-rust:1.86": ["cargo"]},
        )
        forge_cfg = ForgeConfig(
            profiles={
                "forgejo-local": ForgeProfileConfig(
                    provider="forgejo",
                    url="https://git.example.org",
                    token_file=token_file,
                ),
                "github": ForgeProfileConfig(provider="github"),
            },
            projects={
                "static-one": ForgeProjectConfig(
                    name="Static One",
                    provider="github",
                    repo="owner/static-one",
                )
            },
            projects_file=Path("projects.json"),
        )
        kernel = Kernel(
            {
                "stub": _stub_provider(service=service, rest=rest, runtime=runtime_stub, workshop_info=workshop_info),
                "forge": ForgeSync(forge_cfg),
            },
            root=tmp_path,
        )
        async with kernel:
            # Grant forge.sync scopes after ForgeSync mounts and owns the noun
            await admin.grant("operator", "forge.sync:read")
            await admin.grant("operator", "forge.sync:write")
            oscar_token = (await service.token("oscar", oscar_key, "operator")).text

            transport = httpx.ASGITransport(app=rest.serving())
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://test",
                headers={"Authorization": f"Bearer {oscar_token}"},
            ) as client:
                # 1. GET /forge/profiles exposes safe metadata only (no secrets)
                prof_resp = await client.get("/forge/profiles")
                assert prof_resp.status_code == 200
                assert "super-secret-token-never-leaked" not in prof_resp.text
                prof_data = prof_resp.json()
                by_id = {p["id"]: p for p in prof_data["profiles"]}
                assert by_id["forgejo-local"]["provider"] == "forgejo"
                assert by_id["forgejo-local"]["configured"] is True
                assert by_id["github"]["provider"] == "github"
                assert "kindling-python:3.13" in prof_data["images"]

                # 2. POST /projects/onboard registers repo + forge + KB Project + primitives.yaml
                onboard_resp = await client.post(
                    "/projects/onboard",
                    json={
                        "project_id": "sample",
                        "name": "Sample",
                        "forge_profile": "forgejo-local",
                        "repo": "owner/sample",
                        "branch": "main",
                        "grants": ["labels", "comment", "push", "pr"],
                        "checkout": str(repo),
                        "image": "kindling-python:3.13",
                        "check": "pytest -q",
                        "scoped_check": "pytest -q {test_files}",
                        "sync_makeup": True,
                    },
                )
                assert onboard_resp.status_code == 200, onboard_resp.text
                res = onboard_resp.json()
                assert res["project_id"] == "sample"
                assert res["provider"] == "forgejo"
                assert res["makeup_synced"] is True
                assert res["makeup_components"] == 1
                assert res["makeup_documents"] == 1
                assert res["makeup_sections"] == 1

                # WorkshopInfo + ForgeSync + KB + persisted projects.json all updated live!
                assert "sample" in workshop_info.repositories
                assert workshop_info.repositories["sample"].check == "pytest -q"
                fp_resp = await client.get("/forge/projects")
                assert any(p["project"] == "sample" and p["repo"] == "owner/sample" for p in fp_resp.json())
                proj_ent = await service.knowledge.get("Project", "sample")
                assert proj_ent.properties["forge_repo"] == "owner/sample"
                comp_ent = await service.knowledge.get("Component", "sample:app")
                assert comp_ent.properties["test_cmd"] == "pytest -q"
                persisted = json.loads((tmp_path / "projects.json").read_text(encoding="utf-8"))
                assert "sample" in persisted

                # 3. Static project cannot be offboarded (409); dynamic project can (204)
                assert (await client.delete("/projects/static-one/onboard")).status_code == 409
                assert (await client.delete("/projects/sample/onboard")).status_code == 204
                assert "sample" not in workshop_info.repositories
                assert "sample" not in json.loads((tmp_path / "projects.json").read_text(encoding="utf-8"))


def test_git_auth_header_uses_basic_x_access_token_for_github() -> None:
    import base64
    from kindling.forge import _git_auth_header

    gh_header, gh_secret = _git_auth_header("github", "ghp_secret123")
    expected_b64 = base64.b64encode(b"x-access-token:ghp_secret123").decode("ascii")
    assert gh_header == f"Authorization: Basic {expected_b64}"
    assert gh_secret == expected_b64

    fj_header, fj_secret = _git_auth_header("forgejo", "fj_secret456")
    assert fj_header == "Authorization: token fj_secret456"
    assert fj_secret == "fj_secret456"

