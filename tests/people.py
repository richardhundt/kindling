"""The people of Kindling, as the page is to them: each signs in to a session
cookie and calls Tinderbox's HTTP surface."""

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

    async def plan(self, project: str, task: str, title: str, brief: str, after: tuple[str, ...] = (), about: str | None = None) -> None:
        """Add a task to a project, which depends on the tasks *after* and
        is about the component *about*."""
        answer = await self.client.put(f"/entities/Task/{task}", json={"task_id": task, "title": title, "brief": brief})
        assert answer.status_code == 200, answer.text
        await self.link("of_project", ("Task", task), ("Project", project))
        for other in after:
            await self.link("depends_on", ("Task", task), ("Task", other))
        if about is not None:
            await self.link("about", ("Task", task), ("Component", about))

    async def link(self, kind: str, source: tuple[str, str], target: tuple[str, str]) -> None:
        body = {"type": kind, "source": {"type": source[0], "id": source[1]}, "target": {"type": target[0], "id": target[1]}}
        answer = await self.client.put("/links", json=body)
        assert answer.status_code == 204, answer.text

    async def links(self, **given: str) -> list[Json]:
        answer = await self.client.get("/links", params=given)
        assert answer.status_code == 200, answer.text
        found: list[Json] = answer.json()
        return found

    async def entities(self, type: str, ids: list[str]) -> list[Json]:
        """Entities by their ids, in a list: one request for all of them."""
        identity = {"Component": "component_id", "Document": "document_id", "Section": "section_id"}[type]
        quoted = ",".join(json.dumps(id) for id in ids)
        answer = await self.client.get(f"/entities/{type}", params={identity: f"in.({quoted})", "limit": "100"})
        assert answer.status_code == 200, answer.text
        found: list[Json] = answer.json()
        return found

    async def entity(self, type: str, id: str) -> Json:
        """One entity by its route.  The id is the rest of the path, so one
        with a slash in it is read as any other (docs/server.md, REST-13)."""
        answer = await self.client.get(f"/entities/{type}/{id}")
        assert answer.status_code == 200, answer.text
        found: Json = answer.json()
        return found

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
        """A filled template, as ``docs/runtime.md`` gives it beside
        ``POST /messages``."""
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

    async def entries(self, until_found: int, task: str | None = None) -> list[Json]:
        """The entries of this person's stream of the log, from the
        earliest, until *until_found* of them are of *task*: each event's
        entry, of every kind."""
        seen: list[Json] = []

        async def read() -> None:
            async with self.client.stream("GET", "/events", params={"from": "earliest"}) as stream:
                assert stream.status_code == 200
                async for line in stream.aiter_lines():
                    if line.startswith("data:"):
                        entry: Json = json.loads(line.removeprefix("data:"))["entry"]
                        if task is None or of_task(entry) == task:
                            seen.append(entry)
                        if len(seen) == until_found:
                            return

        await asyncio.wait_for(read(), 10.0)
        return seen


def of_task(entry: Json) -> str | None:
    """The task of an entry of the log: of a message, or of a turn that was
    parked or released."""
    keys: Json = entry["message"]["keys"] if entry["form"] == "host.entry/1" else entry.get("keys", {})
    task: str | None = keys.get("taskId")
    return task


def sent(entries: list[Json]) -> list[str]:
    """The messages that were sent, in the order of the log."""
    return [entry["message"]["message"] for entry in entries if entry["form"] == "host.entry/1" and entry["kind"] == "sent"]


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
