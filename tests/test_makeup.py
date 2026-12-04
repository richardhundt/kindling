"""The import of a project's makeup: a small project's file, twice, gives
the same knowledge base, and the second run writes nothing.  A document
that loses a heading loses that section the next time."""

from __future__ import annotations

import shutil
from pathlib import Path

from conftest import HERE, Deployment
from people import Json, Person, signed_in

SMALL = HERE / "small"


async def everything(person: Person, project: str) -> tuple[list[Json], list[Json]]:
    """Each entity of the project's makeup, and each link of it."""
    entities: list[Json] = []
    for type, identity in (("Project", "project_id"), ("Component", "component_id"), ("Document", "document_id"), ("Section", "section_id")):
        pattern = f"eq.{project}" if type == "Project" else f"like.{project}:*"
        answer = await person.client.get(f"/entities/{type}", params={identity: pattern, "order": f"{identity}.asc", "limit": "100"})
        assert answer.status_code == 200, answer.text
        entities.extend(answer.json())
    links = [link for kind in ("part_of", "describes", "section_of") for link in await person.links(type=kind)]
    return entities, sorted(links, key=str)


async def test_the_import_twice_is_the_same(deployment: Deployment, tmp_path: Path) -> None:
    first = deployment.makeup(SMALL / "makeup.yaml", "small", "Small")
    assert first.strip() == "small: 2 components, 3 documents, 5 sections; 11 put, 11 link"
    async with signed_in(deployment, "oscar") as oscar:
        made = await everything(oscar, "small")
        second = deployment.makeup(SMALL / "makeup.yaml", "small", "Small")
        assert second.strip() == "small: 2 components, 3 documents, 5 sections; nothing changed"
        assert await everything(oscar, "small") == made
        entities, links = made
        assert [entity["id"] for entity in entities if entity["type"] == "Component"] == ["small:board", "small:stream"]
        board = next(entity for entity in entities if entity["id"] == "small:board")["properties"]
        # The summary spans two lines, the first ending in a colon (friction 008).
        assert board == {
            "component_id": "small:board",
            "name": "The board",
            "summary": "The tasks of a project, and the state of each: blocked, ready, with the worker, in review, done.",
            "group": "What people see",
            "code": ["ui/src/board.ts"],
        }
        assert len([link for link in links if link["type"] == "describes"]) == 4

        # The board's document loses its last heading: the next import takes that section away.
        changed = tmp_path / "small"
        shutil.copytree(SMALL, changed)
        board_md = changed / "docs" / "board.md"
        board_md.write_text(board_md.read_text(encoding="utf-8").split("## Readiness")[0], encoding="utf-8")
        third = deployment.makeup(changed / "makeup.yaml", "small", "Small")
        assert third.strip() == "small: 2 components, 3 documents, 4 sections; 1 delete"
        entities, links = await everything(oscar, "small")
        assert "small:docs/board.md:2" not in [entity["id"] for entity in entities]
        assert all(link["source"]["id"] != "small:docs/board.md:2" for link in links)


async def test_the_lead_may_not_import(deployment: Deployment) -> None:
    """The makeup is written as a principal whose role may write it: the
    lead's may not."""
    async with signed_in(deployment, "olga") as olga:
        answer = await olga.client.post("/batch", json=[{"op": "put", "type": "Component", "properties": {"component_id": "x:y", "name": "Y"}}])
        assert answer.status_code == 403 and answer.json()["error"] == "Refused"
