"""Iteration 1's story over HTTP, against the deployment, as the page does
it: each person signs in to a session cookie, the lead plans in the
knowledge base and assigns, the worker (a function) patches, the reviewer
takes or sends back, and the operator looks on."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from conftest import Deployment, until

type Json = dict[str, Any]


class Person:
    """Somebody at the page: a client with the cookie of a session."""

    def __init__(self, client: httpx.AsyncClient, name: str, role: str) -> None:
        self.client = client
        self.name = name
        self.role = role

    async def plan(self, project: str, task: str, title: str, brief: str, after: tuple[str, ...] = ()) -> None:
        """Add a task to a project, which depends on the tasks *after*."""
        answer = await self.client.put(f"/entities/Task/{task}", json={"task_id": task, "title": title, "brief": brief})
        assert answer.status_code == 200, answer.text
        await self.link("of_project", ("Task", task), ("Project", project))
        for other in after:
            await self.link("depends_on", ("Task", task), ("Task", other))

    async def link(self, kind: str, source: tuple[str, str], target: tuple[str, str]) -> None:
        body = {"type": kind, "source": {"type": source[0], "id": source[1]}, "target": {"type": target[0], "id": target[1]}}
        answer = await self.client.put("/links", json=body)
        assert answer.status_code == 204, answer.text

    async def task(self, task: str) -> Json:
        answer = await self.client.get(f"/entities/Task/{task}")
        assert answer.status_code == 200, answer.text
        properties: Json = answer.json()["properties"]
        return properties

    async def assign(self, task: str) -> httpx.Response:
        opening = await self.client.get("/opening")
        assert opening.status_code == 200, opening.text
        [template] = opening.json()["templates"]
        properties = await self.task(task)
        return await self.send(template, {"taskId": task, "title": properties["title"], "brief": properties.get("brief", ""), "assignedBy": self.name})

    async def turn(self, task: str) -> Json | None:
        """The turn of this person's role in the work on *task*, when it
        has one."""
        answer = await self.client.get("/turns")
        assert answer.status_code == 200, answer.text
        turn: Json | None = next((turn for turn in answer.json() if turn["keys"] == {"taskId": task}), None)
        return turn

    async def send(self, template: Json, values: Json) -> httpx.Response:
        """A filled template, in the form of flint-lang's ``Engine.fill``."""
        transaction = {"protocol": template["protocol"], "message": template["message"], "keys": template["keys"], "out": values}
        return await self.client.post("/messages", json={"transaction": transaction})

    async def review(self, task: str, message: str, values: Json) -> httpx.Response:
        """Send *message* of the turn that the reviewer has for *task*, once
        the worker's patch is there."""

        async def look() -> Json | None:
            turn = await self.turn(task)
            templates = [] if turn is None else turn["templates"]
            found: Json | None = next((template for template in templates if template["message"] == message), None)
            return found

        return await self.send(await until(look, f"{message} in a turn of {self.name} for {task}"), values)


@asynccontextmanager
async def signed_in(deployment: Deployment, name: str) -> AsyncIterator[Person]:
    async with httpx.AsyncClient(base_url=deployment.url, timeout=5.0) as client:
        answer = await client.post("/session", data={"username": name, "password": deployment.key(name)})
        assert answer.status_code == 200, answer.text
        assert "access_token" not in answer.text
        yield Person(client, name, answer.json()["role"])


async def outcome(person: Person, task: str) -> str:
    """The outcome of *task*, once the bridge has written it."""

    async def look() -> str | None:
        found: str | None = (await person.task(task)).get("outcome")
        return found

    return await until(look, f"the outcome of {task}")


async def test_the_story(deployment: Deployment) -> None:
    async with signed_in(deployment, "olga") as olga, signed_in(deployment, "rita") as rita, signed_in(deployment, "oscar") as oscar:
        assert (olga.role, rita.role, oscar.role) == ("Work/lead", "Work/reviewer", "operator")

        # Olga plans: a project, a task, and a second task that depends on it.
        answer = await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Kindling"})
        assert answer.status_code == 200, answer.text
        await olga.plan("P-1", "T-1", "The board", "A board of the tasks of a project")
        await olga.plan("P-1", "T-2", "The task page", "What happened to a task", after=("T-1",))

        # She assigns the task that is ready; the worker reports a patch at once.
        assert (await olga.assign("T-1")).status_code == 201
        # Rita sends it back once, then takes the second patch.
        answer = await rita.review("T-1", "Return1", {"fix1": "Show the state of each task"})
        assert answer.status_code == 201, answer.text
        answer = await rita.review("T-1", "Take2", {"outcome": "done"})
        assert answer.status_code == 201, answer.text
        assert await rita.turn("T-1") is None
        assert await outcome(olga, "T-1") == "done"
        facts = await olga.task("T-1")
        assert facts["assigned_by"] == "olga"
        assert facts["fix1"] == "Show the state of each task"
        assert "fixed what the reviewer asked: Show the state of each task" in facts["patch2"]

        # T-2 is ready now.  Three patches are sent back: it ends as not done.
        assert (await olga.assign("T-2")).status_code == 201
        assert (await rita.review("T-2", "Return1", {"fix1": "No"})).status_code == 201
        assert (await rita.review("T-2", "Return2", {"fix2": "Still no"})).status_code == 201
        assert (await rita.review("T-2", "Drop", {"fix3": "Not this way", "outcome": "not_done"})).status_code == 201
        assert await outcome(olga, "T-2") == "not_done"

        # The lead's record has each ending, which the protocol sends to her.
        record = await olga.client.get("/record", params={"keys": json.dumps({"taskId": "T-2"})})
        assert record.status_code == 200, record.text
        assert [message for cell in record.json()["cells"] for message in cell["messages"]] == ["Assign", "Drop"]

        # The operator: nothing parked, and the bridge at the end of the log.
        parked = await oscar.client.get("/parked")
        assert parked.status_code == 200 and parked.json() == []

        async def level() -> Json | None:
            [bridge] = (await oscar.client.get("/consumers")).json()
            return bridge if bridge["offset"] == bridge["end"] else None

        bridge = await until(level, "the bridge at the end of the log")
        assert bridge["name"] == "bridge" and bridge["set_aside"] == []


async def test_a_second_tab(deployment: Deployment) -> None:
    """Two tabs of the reviewer: the same message again is 200, the other
    choice after it is 409, and nothing more is written."""
    async with signed_in(deployment, "olga") as olga, signed_in(deployment, "rita") as rita:
        await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Kindling"})
        await olga.plan("P-1", "T-1", "One", "One thing")
        assert (await olga.assign("T-1")).status_code == 201
        turn = await until(lambda: rita.turn("T-1"), "rita's turn")
        take = next(template for template in turn["templates"] if template["message"] == "Take1")
        back = next(template for template in turn["templates"] if template["message"] == "Return1")
        assert (await rita.send(take, {"outcome": "done"})).status_code == 201
        assert (await rita.send(take, {"outcome": "done"})).status_code == 200
        assert (await rita.send(back, {"fix1": "Too late"})).status_code == 409
        assert await outcome(olga, "T-1") == "done"
        assert "fix1" not in await olga.task("T-1")


async def test_the_lead_follows_her_own_messages(deployment: Deployment) -> None:
    """The lead's stream has her Assign and the ending that is sent to
    her, and none of the passes between (friction 003)."""
    async with signed_in(deployment, "olga") as olga, signed_in(deployment, "rita") as rita:
        await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Kindling"})
        await olga.plan("P-1", "T-1", "One", "One thing")
        assert (await olga.assign("T-1")).status_code == 201
        assert (await rita.review("T-1", "Return1", {"fix1": "Again"})).status_code == 201
        assert (await rita.review("T-1", "Take2", {"outcome": "done"})).status_code == 201
        seen: list[str] = []

        async def read() -> None:
            async with olga.client.stream("GET", "/events", params={"from": "earliest"}) as stream:
                assert stream.status_code == 200
                async for line in stream.aiter_lines():
                    if line.startswith("data:"):
                        seen.append(json.loads(line.removeprefix("data:"))["entry"]["message"]["message"])
                        if len(seen) == 2:
                            return

        await asyncio.wait_for(read(), 10.0)
        assert seen == ["Assign", "Take2"]


async def test_the_engine_takes_a_blocked_task(deployment: Deployment) -> None:
    """Whether a task is ready is the page's to say: the engine takes an
    Assign of a task whose dependency is open (friction 004)."""
    async with signed_in(deployment, "olga") as olga:
        await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Kindling"})
        await olga.plan("P-1", "T-1", "One", "One thing")
        await olga.plan("P-1", "T-2", "Two", "After one", after=("T-1",))
        assert (await olga.assign("T-2")).status_code == 201


async def test_a_page_of_another_origin_may_not_write(deployment: Deployment) -> None:
    """A write by cookie from a page that the deployment does not name is
    403; from the page's own origin it goes through."""
    async with signed_in(deployment, "olga") as olga:
        body = {"project_id": "P-9", "name": "Elsewhere"}
        other = await olga.client.put("/entities/Project/P-9", json=body, headers={"Origin": "http://localhost:5999"})
        assert other.status_code == 403 and other.json()["error"] == "CrossSite"
        ours = await olga.client.put("/entities/Project/P-9", json=body, headers={"Origin": "http://localhost:5188"})
        assert ours.status_code == 200, ours.text
