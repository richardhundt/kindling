"""The plan over HTTP, against the deployment with a function at the
planner, as the page does it: the lead asks for a plan of a goal, the
planner proposes a task for each component that the goal names and
finishes, the lead accepts one and declines the other, the bridge makes the
accepted task with its two links, and the lead assigns it through ``Work``.
And what an operator sees when a proposal about a component that the
project does not have is accepted."""

from __future__ import annotations

import json

from conftest import HERE, Deployment, until
from people import Json, Person, outcome, sent, signed_in

SMALL = HERE / "small" / "makeup.yaml"


async def finished(lead: Person, plan: str) -> str:
    """The planner's summary, once the lead's record of the plan has its
    ``Finish``."""

    async def look() -> str | None:
        answer = await lead.client.get("/record", params={"keys": json.dumps({"planId": plan})})
        assert answer.status_code == 200, answer.text
        cells: list[Json] = answer.json()["cells"]
        summary: str | None = next((cell["values"]["summary"] for cell in cells if "Finish" in cell["messages"]), None)
        return summary

    return await until(look, f"the finish of {plan}")


async def test_a_plan_is_proposed_answered_and_its_task_assigned(deployment: Deployment) -> None:
    deployment.makeup(SMALL, "small", "Small")
    async with signed_in(deployment, "olga", "Plan/lead") as planning, signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
        assert planning.role == "Plan/lead"

        # 1. Olga asks for a plan of a goal of the project.
        goal = "Show the board (small:board) and follow the stream (small:stream)"
        assert (await planning.ask("PL-1", "small", goal)).status_code == 201

        # 2, 3. The planner proposes a task for each of the two components, each with a key of its own, and finishes.
        proposals = await planning.proposals("PL-1", 2)
        assert sorted((one["keys"]["taskId"], one["in"]["componentId"], one["in"]["title"]) for one in proposals) == [
            ("PL-1.1", "small:board", "Work on board"),
            ("PL-1.2", "small:stream", "Work on stream"),
        ]
        assert await finished(planning, "PL-1") == "Proposed 2 tasks, one for each component that the goal names."

        # She accepts the first and declines the second.
        assert (await planning.answer("PL-1", "PL-1.1", "Accept", {"acceptedBy": "olga"})).status_code == 201
        assert (await planning.answer("PL-1", "PL-1.2", "Decline", {"why": "Not now"})).status_code == 201
        assert await planning.proposals("PL-1", 0) == []

        # 4. The accepted task is in the knowledge base, of its project and about its component; the declined one is not.
        async def made() -> Json | None:
            answer = await olga.client.get("/entities/Task/PL-1.1")
            found: Json | None = answer.json() if answer.status_code == 200 else None
            return found

        task = await until(made, "the accepted task")
        assert task["properties"] == {"task_id": "PL-1.1", "title": "Work on board", "brief": f"For the goal: {goal}"}
        assert [link["target"]["id"] for link in await olga.links(type="of_project", source_type="Task", source_id="PL-1.1")] == ["small"]
        assert [link["target"]["id"] for link in await olga.links(type="about", source_type="Task", source_id="PL-1.1")] == ["small:board"]
        assert (await olga.client.get("/entities/Task/PL-1.2")).status_code == 404

        # 5. She assigns it, the worker patches, and the reviewer takes it; the workshop merges it.
        assert (await olga.assign("PL-1.1")).status_code == 201
        assert (await rita.take("PL-1.1", attempt=1)).status_code == 201
        assert await outcome(olga, "PL-1.1") == "done"

        # Her stream as the lead of Work has every entry, of both protocols (including one host.protocol/1 entry per protocol).
        every = ["Ask", "Propose", "Propose", "Finish", "Accept", "Decline", "Assign", "Ready", "Specified", "Mapped", "Critiqued", "Approved", "Patch", "Sealed", "Take", "Merged"]
        assert sent(await olga.entries(2 * len(every) + 2)) == every


async def test_an_accepted_task_about_a_component_that_is_not_there(deployment: Deployment) -> None:
    """The planner proposes a task about a component that the project does
    not have.  The engine takes the lead's Accept, which is the protocol's
    to say; the bridge cannot link the task to the component, sets the
    entry aside whole, and makes no task.  The operator sees it among what
    the bridge set aside, with why."""
    deployment.makeup(SMALL, "small", "Small")
    async with signed_in(deployment, "olga", "Plan/lead") as planning, signed_in(deployment, "oscar") as oscar:
        assert (await planning.ask("PL-2", "small", "Mend small:nowhere")).status_code == 201
        [proposal] = await planning.proposals("PL-2", 1)
        assert proposal["in"]["componentId"] == "small:nowhere"
        assert (await planning.answer("PL-2", "PL-2.1", "Accept", {"acceptedBy": "olga"})).status_code == 201

        async def level() -> Json | None:
            answer = await oscar.client.get("/consumers")
            assert answer.status_code == 200, answer.text
            [bridge] = answer.json()
            return bridge if bridge["offset"] == bridge["end"] else None

        bridge = await until(level, "the bridge at the end of the log")
        [aside] = bridge["set_aside"]
        assert aside["error"] == "NotFoundError" and "small:nowhere" in aside["why"], aside
        assert (await planning.client.get("/entities/Task/PL-2.1")).status_code == 404
