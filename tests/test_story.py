"""The story over HTTP, against the deployment with the function at the
worker, as the page does it: the operator puts a project's makeup into the
knowledge base, the lead reads it, plans a task about a component and
assigns it to the workshop, which makes its workspace, the worker patches,
the workshop commits each patch, the reviewer takes or sends back, the
workshop merges a take, and the lead and the reviewer follow every message
of the log."""

from __future__ import annotations

import json

from conftest import HERE, Deployment, until
from people import Json, outcome, sent, signed_in

SMALL = HERE / "small" / "makeup.yaml"


async def test_the_story(deployment: Deployment) -> None:
    # 1. Oscar puts the small project's makeup into the knowledge base.
    deployment.makeup(SMALL, "small", "Small")

    async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita, signed_in(deployment, "oscar") as oscar:
        assert (olga.role, rita.role, oscar.role) == ("Work/lead", "Work/reviewer", "operator")

        # 2. Olga opens the project: its components, and what is written about each.
        parts = await olga.links(type="part_of", target_type="Project", target_id="small")
        components = await olga.entities("Component", [link["source"]["id"] for link in parts])
        assert sorted(component["properties"]["name"] for component in components) == ["The board", "The stream"]
        describes = await olga.links(type="describes", target_type="Component", target_id="small:stream")
        documents = await olga.entities("Document", [link["source"]["id"] for link in describes])
        assert sorted((document["properties"]["path"], document["properties"]["kind"]) for document in documents) == [
            ("docs/0001-no-timer.md", "decision"),
            ("docs/board.md", "document"),
            ("docs/stream.md", "document"),
        ]
        # A document's id has its path in it, and it is read by its route as any other entity.
        assert await olga.entity("Document", "small:docs/board.md") == next(document for document in documents if document["id"] == "small:docs/board.md")
        within = await olga.links(type="section_of", target_type="Document", target_id="small:docs/board.md")
        sections = sorted((await olga.entities("Section", [link["source"]["id"] for link in within])), key=lambda one: one["properties"]["position"])
        assert [section["properties"]["heading"] for section in sections] == ["The board", "States", "Readiness"]
        assert "Not a heading" in sections[1]["properties"]["text"]

        # 3. She adds a task about a component, and a second that depends on it; she assigns the first.
        await olga.plan("small", "T-1", "The board", "A board of the tasks of a project", about="small:board")
        await olga.plan("small", "T-2", "The task page", "What happened to a task", after=("T-1",), about="small:stream")
        assert [link["target"]["id"] for link in await olga.links(type="about", source_type="Task", source_id="T-1")] == ["small:board"]
        assert (await olga.assign("T-1")).status_code == 201

        # 5. Rita sends it back once, then takes the second patch.
        answer = await rita.review("T-1", "Return", {"fix": "Show the state of each task"}, attempt=1)
        assert answer.status_code == 201, answer.text
        answer = await rita.take("T-1", attempt=2)
        assert answer.status_code == 201, answer.text
        assert await rita.turn("T-1") is None
        assert await outcome(olga, "T-1") == "done"
        facts = await olga.task("T-1")
        assert facts["assigned_by"] == "olga"
        assert facts["pass_id"] == "T-1.p2"
        assert facts["attempt"] == 2
        assert facts["fix"] == "Show the state of each task"
        assert "fixed what the reviewer asked: Show the state of each task" in facts["patch"]

        # T-2 is ready now.  Three passes returned (default passes=3): it ends as not done.
        assert (await olga.assign("T-2")).status_code == 201
        assert (await rita.review("T-2", "Return", {"fix": "No"}, attempt=1)).status_code == 201
        assert (await rita.review("T-2", "Return", {"fix": "Still no"}, attempt=2)).status_code == 201
        assert (await rita.review("T-2", "Return", {"fix": "Not this way"}, attempt=3)).status_code == 201
        assert await outcome(olga, "T-2") == "not_done"

        # The lead's record for pass 3 has only what the protocol sends her; her stream has the rest.
        record = await olga.client.get("/record", params={"keys": json.dumps({"passId": "T-2.p3"})})
        assert record.status_code == 200, record.text
        assert [message for cell in record.json()["cells"] for message in cell["messages"]] == ["Assign", "Returned"]

        # The operator: nothing parked, and the bridge at the end of the log.
        parked = await oscar.client.get("/parked")
        assert parked.status_code == 200 and parked.json() == []

        async def level() -> Json | None:
            [bridge] = (await oscar.client.get("/consumers")).json()
            return bridge if bridge["offset"] == bridge["end"] else None

        bridge = await until(level, "the bridge at the end of the log")
        assert bridge["name"] == "bridge" and bridge["set_aside"] == []


async def test_the_lead_and_the_reviewer_follow_every_message(deployment: Deployment) -> None:
    """6. The stream of the lead and the stream of the reviewer each carry
    every message of a task, and each its receipt: the workshop's, the
    patches and the returns, which the protocol sends to neither of the
    two or to one of them."""
    async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
        await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Kindling"})
        await olga.plan("P-1", "T-1", "One", "One thing")
        assert (await olga.assign("T-1")).status_code == 201
        assert (await rita.review("T-1", "Return", {"fix": "Again"}, attempt=1)).status_code == 201
        assert (await rita.take("T-1", attempt=2)).status_code == 201
        every = ["Assign", "Ready", "Specified", "Mapped", "Critiqued", "Approved", "Patch", "Sealed", "Return", "Returned", "Assign", "Ready", "Specified", "Mapped", "Critiqued", "Approved", "Patch", "Sealed", "Take", "Merged"]
        for person in (olga, rita):
            entries = await person.entries(2 * len(every), task="T-1")
            assert sent(entries) == every, person.name
            assert [entry["kind"] for entry in entries] == ["sent", "received"] * len(every)


async def test_the_lead_does_not_operate(deployment: Deployment) -> None:
    """The lead sees the parked turns and the reviewer does not; neither
    releases one nor sees the consumers of the log."""
    async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
        assert (await olga.client.get("/parked")).status_code == 200
        assert (await rita.client.get("/parked")).status_code == 403
        for person in (olga, rita):
            release = await person.client.post("/parked/release", json={"role": "Work/worker", "keys": {"passId": "T-1.p1"}})
            assert release.status_code == 403 and release.json()["error"] == "PermissionDeniedError"
            assert (await person.client.get("/consumers")).status_code == 403


async def test_a_second_tab(deployment: Deployment) -> None:
    """Two tabs of the reviewer: the same message again is 200, the other
    choice after it is 409, and nothing more is written."""
    async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
        await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Kindling"})
        await olga.plan("P-1", "T-1", "One", "One thing")
        assert (await olga.assign("T-1")).status_code == 201
        turn = await until(lambda: rita.turn("T-1", attempt=1), "rita's turn")
        take = next(template for template in turn["templates"] if template["message"] == "Take")
        back = next(template for template in turn["templates"] if template["message"] == "Return")
        taken = {"taken": take["in"]["commit"]}
        assert (await rita.send(take, taken)).status_code == 201
        assert (await rita.send(take, taken)).status_code == 200
        assert (await rita.send(back, {"fix": "Too late"})).status_code == 409
        assert await outcome(olga, "T-1") == "done"
        assert "fix" not in await olga.task("T-1")


async def test_the_engine_takes_a_blocked_task(deployment: Deployment) -> None:
    """Whether a task is ready is the page's to say: the engine takes an
    Assign of a task whose dependency is open (friction 004)."""
    async with signed_in(deployment, "olga", "Work/lead") as olga:
        await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Kindling"})
        await olga.plan("P-1", "T-1", "One", "One thing")
        await olga.plan("P-1", "T-2", "Two", "After one", after=("T-1",))
        assert (await olga.assign("T-2")).status_code == 201


async def test_a_page_of_another_origin_may_not_write(deployment: Deployment) -> None:
    """A write by cookie from a page that the deployment does not name is
    403; from the page's own origin it goes through."""
    async with signed_in(deployment, "olga", "Work/lead") as olga:
        body = {"project_id": "P-9", "name": "Elsewhere"}
        other = await olga.client.put("/entities/Project/P-9", json=body, headers={"Origin": "http://localhost:5999"})
        assert other.status_code == 403 and other.json()["error"] == "CrossSiteRequestError"
        ours = await olga.client.put("/entities/Project/P-9", json=body, headers={"Origin": "http://localhost:5188"})
        assert ours.status_code == 200, ours.text
