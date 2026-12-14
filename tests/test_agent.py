"""The agent at the worker, laid over the function by ``agent.yml``, with
the script's model in place of an endpoint (``scripted.py``): it reads the
task's component and the component's documents through the knowledge
tools and reports a patch that rests on them.  When its turn fails for
good it is parked; the lead sees that and why, may not release it, and the
operator does.  And the agent's deployment with a model of this machine's
is planned without an error and without asking any model."""

from __future__ import annotations

import json
import subprocess

from conftest import APP, HERE, PYTHON, ROOT, Deployment, until
from people import Json, of_task, outcome, sent, signed_in

SMALL = HERE / "small" / "makeup.yaml"


async def test_the_agent_reads_the_component_and_reports_a_patch(with_agent: Deployment) -> None:
    with_agent.makeup(SMALL, "small", "Small")
    async with signed_in(with_agent, "olga", "Work/lead") as olga, signed_in(with_agent, "rita") as rita:
        await olga.plan("small", "T-1", "The board", "Show the state of each task", about="small:board")
        assert (await olga.assign("T-1")).status_code == 201
        turn = await until(lambda: rita.turn("T-1", attempt=1), "rita's turn after the agent's patch")
        [patch] = {template["in"]["patch"] for template in turn["templates"]}
        assert patch == "In The board: what the task asks, resting on docs/board.md, section 'Readiness'"

        # What the agent did in that turn is kept beside the log: one run, with the three reads that
        # the patch rests on, which ended with the message.  The lead and the reviewer may read it.
        asked = {"role": "Work/worker", "keys": json.dumps({"passId": "T-1.p1"})}

        async def ended() -> Json | None:
            answer = await olga.client.get("/trajectories", params=asked)
            assert answer.status_code == 200, answer.text
            runs: list[Json] = answer.json()
            return runs[0] if len(runs) == 1 and runs[0]["ended"] is not None else None

        run = await until(ended, "the end of the agent's run")
        assert [one["event"]["toolCallName"] for one in run["events"] if one["event"]["type"] == "TOOL_CALL_START"] == ["knowledge_neighbours"] * 3
        assert run["turn"]["role"] == "worker" and run["turn"]["keys"] == {"passId": "T-1.p1"}
        assert (await rita.client.get("/trajectories", params=asked)).json() == [run]
        assert (await rita.take("T-1", attempt=1)).status_code == 201
        assert await outcome(olga, "T-1") == "done"


async def test_a_parked_turn_is_seen_by_the_lead_and_released_by_the_operator(with_agent: Deployment) -> None:
    """7. A task that is about no component: the agent has nothing to rest
    a patch on and answers with no message, the turn fails and is parked.
    Olga sees it and why, on the stream and among the parked turns, and
    may not release it.  She says which component the task is about; Oscar
    releases the turn, and the agent reports its patch."""
    with_agent.makeup(SMALL, "small", "Small")
    async with signed_in(with_agent, "olga", "Work/lead") as olga, signed_in(with_agent, "rita") as rita, signed_in(with_agent, "oscar") as oscar:
        await olga.plan("small", "T-1", "The stream", "Follow every message")
        assert (await olga.assign("T-1")).status_code == 201

        async def parked() -> Json | None:
            answer = await olga.client.get("/parked")
            assert answer.status_code == 200, answer.text
            found: Json | None = next((turn for turn in answer.json() if turn["keys"] == {"passId": "T-1.p1"}), None)
            return found

        turn = await until(parked, "the worker's parked turn")
        assert (turn["role"], turn["error"], turn["reason"], turn["attempts"]) == ("Work/worker", "NoMessageError", "exhausted", 2)
        entries = await olga.entries(5, task="T-1")
        assert [(entry["form"], entry["kind"]) for entry in entries][-1] == ("host.turn/1", "parked")
        assert entries[-1]["why"] == turn["why"]

        release = {"role": "Work/worker", "keys": {"passId": "T-1.p1"}}
        refused = await olga.client.post("/parked/release", json=release)
        assert refused.status_code == 403 and refused.json()["error"] == "PermissionDeniedError"
        assert await parked() is not None

        await olga.link("about", ("Task", "T-1"), ("Component", "small:stream"))
        assert (await oscar.client.post("/parked/release", json=release)).status_code == 204
        turn = await until(lambda: rita.turn("T-1", attempt=1), "rita's turn after the release")
        [patch] = {template["in"]["patch"] for template in turn["templates"]}
        assert patch.startswith("In The stream: ")
        assert await parked() is None
        entries = await rita.entries(10, task="T-1")
        assert [(entry["form"], entry["kind"]) for entry in entries][4:6] == [("host.turn/1", "parked"), ("host.turn/1", "released")]
        assert sent(entries) == ["Assign", "Ready", "Patch", "Sealed"]
        assert {of_task(entry) for entry in entries} == {"T-1"}


async def test_the_agent_at_the_planner_proposes_two_tasks_and_finishes(with_agent: Deployment) -> None:
    """The planner's agent reads the project's components through the
    knowledge tools, proposes a task about each of two of them with a key
    that it mints, and finishes.  The lead accepts one and assigns it, and
    the worker's agent patches it.  What both agents did is read over HTTP
    by the lead and by the reviewer."""
    with_agent.makeup(SMALL, "small", "Small")
    async with signed_in(with_agent, "olga", "Plan/lead") as planning, signed_in(with_agent, "olga", "Work/lead") as olga, signed_in(with_agent, "rita") as rita:
        assert (await planning.ask("PL-1", "small", "Make the board and the stream plain")).status_code == 201
        proposals = await planning.proposals("PL-1", 2)
        assert sorted((one["keys"]["taskId"], one["in"]["componentId"], one["in"]["title"]) for one in proposals) == [
            ("PL-1.agent1", "small:board", "Mend The board"),
            ("PL-1.agent2", "small:stream", "Mend The stream"),
        ]
        plan = {"role": "Plan/planner", "keys": json.dumps({"planId": "PL-1"})}

        async def three() -> list[Json] | None:
            answer = await planning.client.get("/trajectories", params=plan)
            assert answer.status_code == 200, answer.text
            runs: list[Json] = answer.json()
            return runs if len(runs) == 3 and all(run["ended"] is not None for run in runs) else None

        runs = await until(three, "the planner's three runs")
        assert [run["events"][-1]["event"]["result"]["message"] for run in runs] == ["Propose", "Propose", "Finish"]
        for run in runs:
            calls = [one["event"] for one in run["events"] if one["event"]["type"] == "TOOL_CALL_START"]
            assert [call["toolCallName"] for call in calls] == ["knowledge_neighbours"]

        assert (await planning.answer("PL-1", "PL-1.agent1", "Accept", {"acceptedBy": "olga"})).status_code == 201
        assert (await planning.answer("PL-1", "PL-1.agent2", "Decline", {"why": "Later"})).status_code == 201

        async def made() -> Json | None:
            answer = await olga.client.get("/entities/Task/PL-1.agent1")
            found: Json | None = answer.json() if answer.status_code == 200 else None
            return found

        await until(made, "the accepted task")
        assert (await olga.assign("PL-1.agent1")).status_code == 201
        turn = await until(lambda: rita.turn("PL-1.agent1", attempt=1), "rita's turn after the agent's patch")
        [patch] = {template["in"]["patch"] for template in turn["templates"]}
        assert patch.startswith("In The board: ")

        # The lead, in either of her roles, and the reviewer read the runs of both turns.
        work = {"role": "Work/worker", "keys": json.dumps({"passId": "PL-1.agent1.p1"})}
        for person in (planning, olga, rita):
            for asked, count in ((plan, 3), (work, 1)):
                answer = await person.client.get("/trajectories", params=asked)
                assert answer.status_code == 200, (person.role, answer.text)
                assert len(answer.json()) == count, person.role
        [worked] = (await rita.client.get("/trajectories", params=work)).json()
        assert worked["events"][-1]["event"]["result"]["message"] == "Patch"


def test_the_agent_s_deployment_is_planned() -> None:
    """``plan`` of the root with ``agent.yml`` and the example of a
    machine's model patch: the agent at the worker, the function not, and
    the tools offered.  ``plan`` mounts nothing and asks no model."""
    done = subprocess.run(
        [str(PYTHON), "-m", "firebox", "plan", str(APP / "tinderbox.yml"), "--patch", str(APP / "agent.yml"), "--patch", str(APP / "model.example.yml")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert any(line.startswith("worker-agent: AgentRole, needs Runtime, Toolsets") for line in lines)
    assert any(line.startswith("planner-agent: AgentRole, needs Runtime, Toolsets") for line in lines)
    assert "knowledge-tools: KnowledgeToolsPlugin, needs KnowledgeService, Toolsets, provides nothing" in lines
    assert "trajectory: TrajectoryFile, needs Runtime, provides Recorder" in lines
    # Stock runtime provides Runtime, Toolsets (+ RoleDirectory, MemoryStore in 0.6.0); Workshop provides WorkshopInfo.
    assert any(line.startswith("runtime: ProtocolRuntime, needs Log, StateStore, provides Runtime, Toolsets") for line in lines)
    assert any(line.startswith("workshop: Workshop, needs Runtime, RestApp") and "provides WorkshopInfo" in line for line in lines)
    assert "shell: ShellMcp, needs Toolsets, WorkshopInfo, provides nothing" in lines and "    module: kindling.shell" in lines
    assert not any(line.startswith(("worker:", "planner:")) for line in lines)
