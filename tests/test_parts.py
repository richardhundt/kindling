"""The operator's parts, over HTTP: Kindling's own plugin, ``kindling.parts:Parts``.

The second test is iteration 4's story: a broken worker fails its own part,
``worker``, and no other; the supervisor restarts it three times and gives
it up, the lead still reads the board and follows the log, and her task
waits; the operator corrects the deployment file and sends ``SIGHUP``, the
worker is active again, and the task reaches its outcome, in one process
from start to end.  Before Tinderbox took an actor at any time, the part
that failed was ``runtime`` (friction 019 and 020)."""

from __future__ import annotations

import asyncio
import json
import signal
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

from conftest import Deployment, NotCameAbout, deployed
from people import Json, Person, outcome, signed_in

BROKEN = """\
- {id: worker, config: {function: "kindling.worker:broken"}}
- {id: supervisor, config: {delay: 0.2}}
"""
"""The test's copy of what the operator changes: the broken worker at
``Work/worker``, and a short first wait of the supervisor."""

CORRECTED = """\
- {id: worker, config: {function: "kindling.worker:worker"}}
- {id: supervisor, config: {delay: 0.2}}
"""
"""The copy corrected: the worker's entry, and nothing else."""

LONG = 30.0
"""Seconds that the restarts and the change have, at most."""


async def parts(person: Person) -> Json:
    answer = await person.client.get("/parts")
    assert answer.status_code == 200, answer.text
    found: Json = answer.json()
    return found


def by_id(listed: Json) -> dict[str, Json]:
    return {part["id"]: part for part in listed["parts"]}


async def follow(client: httpx.AsyncClient, path: str, start: str, into: list[Json]) -> None:
    """Each event's data of a stream, into *into*, until the stream ends."""
    async with client.stream("GET", path, params={"from": start}, timeout=httpx.Timeout(5.0, read=None)) as stream:
        assert stream.status_code == 200, await stream.aread()
        async for line in stream.aiter_lines():
            if line.startswith("data:"):
                into.append(json.loads(line.removeprefix("data:")))


async def until_true(look: Callable[[], Awaitable[bool]], what: str) -> None:
    """Wait until *look* answers ``True``, within ``LONG`` seconds."""
    try:
        async with asyncio.timeout(LONG):
            while not await look():
                await asyncio.sleep(0.1)
    except TimeoutError:
        raise NotCameAbout(f"{what} did not come about within {LONG} seconds") from None


async def test_the_parts_are_the_operators(deployment: Deployment) -> None:
    async with signed_in(deployment, "oscar") as oscar, signed_in(deployment, "olga", "Work/lead") as olga:
        listed = await parts(oscar)
        found = by_id(listed)
        assert list(found) == [
            "log", "state", "runtime", "trajectory", "specifier", "explorer", "challenger", "readiness", "worker", "workshop", "planner", "classifier", "policy", "integrator", "resolver",
            "slice-coordinator", "slice-specifier", "slice-worker", "slice-reducer",
            "knowledge", "bridge", "rest", "knowledge-routes",
            "runtime-routes", "event-routes", "trajectory-routes", "session", "cors", "webserver", "parts", "ui", "health", "supervisor",
        ]
        assert {part["state"] for part in listed["parts"]} == {"active"}
        assert (found["runtime"]["kind"], found["worker"]["kind"], found["workshop"]["kind"], found["parts"]["kind"]) == ("ProtocolRuntime", "FunctionRole", "Workshop", "Parts")
        assert found["runtime"]["error"] is None
        refused = await olga.client.get("/parts")
        assert (refused.status_code, refused.json()["error"]) == (403, "PermissionDeniedError")
        assert (await olga.client.get("/parts/events")).status_code == 403
    async with httpx.AsyncClient(base_url=deployment.url) as nobody:
        assert (await nobody.get("/parts")).status_code == 401


async def test_a_broken_worker_is_given_up_and_the_corrected_file_takes_the_task_on(tmp_path: Path) -> None:
    copy = tmp_path / "operator.yml"
    copy.write_text(BROKEN, encoding="utf-8")
    async with deployed(tmp_path / "data", copy) as deployment:
        assert deployment.process is not None
        pid = deployment.process.pid
        async with signed_in(deployment, "oscar") as oscar, signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
            # 1. Oscar's page: each part, and each change from now on.
            changes: list[Json] = []
            watching = asyncio.create_task(follow(oscar.client, "/parts/events", str((await parts(oscar))["at"]), changes))
            # Olga follows the log, as her page does.
            entries: list[Json] = []
            olgas = asyncio.create_task(follow(olga.client, "/events", "earliest", entries))

            # 2. Olga assigns a task; the worker raises at its turn, and its own part fails.
            assert (await olga.client.put("/entities/Project/p", json={"project_id": "p", "name": "P"})).status_code == 200
            await olga.plan("p", "T-1", "The board", "A board of the tasks of a project")
            assert (await olga.assign("T-1")).status_code == 201

            def failures() -> list[Json]:
                return [change for change in changes if change["event"] == "failed" and change["id"] == "worker"]

            # 3. Three restarts, then the supervisor gives up at the fourth failure, and the part stays failed.
            async def given_up() -> bool:
                return len(failures()) == 4 and by_id(await parts(oscar))["worker"]["state"] == "failed"

            await until_true(given_up, "four failures of the worker")
            assert all(change["task"] and change["error"]["error"] == "WorkerBroken" for change in failures())
            restarts = [change for change in changes if change == {**change, "event": "changed", "id": "worker", "state": "active"}]
            assert len(restarts) == 3
            found = by_id(await parts(oscar))
            assert found["worker"]["error"] == {"error": "WorkerBroken", "why": "the worker is broken: it cannot answer the turn of worker"}
            # No other part failed or was mounted again: every change on the stream is the worker's.
            assert {change["id"] for change in changes} == {"worker"}
            assert all(part["state"] == "active" for id, part in found.items() if id != "worker")
            # Olga's page still answers: the board, and her task, which has no outcome.
            assert (await olga.client.get("/entities/Task")).status_code == 200
            assert "outcome" not in await olga.task("T-1")
            # The runtime runs on: what it serves is there, and her stream of the log is still open.
            assert (await olga.client.get("/turns")).status_code == 200
            assert not olgas.done()
            # Nothing was parked for the turn: it waits.
            assert [entry for entry in entries if entry["entry"]["form"] == "host.turn/1"] == []

            # 4. Oscar corrects the worker's entry and sends the hangup; the worker is active, and the task goes on.
            copy.write_text(CORRECTED, encoding="utf-8")
            deployment.process.send_signal(signal.SIGHUP)

            async def active() -> bool:
                return by_id(await parts(oscar))["worker"]["state"] == "active"

            await until_true(active, "the worker active again")
            assert changes[-1] == {**changes[-1], "id": "worker", "state": "active"}
            # Olga's session holds, and the stream that she opened at the start goes on.
            assert (await rita.take("T-1", attempt=1)).status_code == 201
            assert await outcome(olga, "T-1") == "done"
            assert deployment.process.poll() is None and deployment.process.pid == pid
            olgas.cancel()
            watching.cancel()
            for task in (olgas, watching):
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            assert "Patch" in [entry["entry"]["message"]["message"] for entry in entries if entry["entry"]["form"] == "host.entry/1"]
        said = deployment.said()
    assert "gives up on 'worker'" in said
    assert "the deployment file was applied: replaced worker" in said
