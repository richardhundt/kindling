"""The four questions of iteration 3, answered on the host before anything
is built on ``Plan`` (docs/iteration-3.md, "Find out first").

1. The planner is asked again after its own ``Propose``, until ``Finish``
   (docs/host.md, DISP-6).
2. An agent mints the key of a round, ``taskId``: the agent harness holds
   its answer to the schema that flint-lang publishes for the message, and
   a minted key is a value that the sender supplies (docs/actors.md,
   AGENT-5; flint-lang's specification, 9.6, the notes of TPL-3).
3. ``Finish`` ends the proposing: ``summary`` has the plan as its home, and
   ``Propose`` adorns it ``nil`` (flint-lang's specification, 9.3 "value
   that a role has seen" and "knows"; OUT-8, ``must be unknown``; TPL-3).
4. The lead has one turn for the plan, with a template of ``Accept`` and
   of ``Decline`` for each proposal, by both keys (docs/host.md, HOST-4;
   docs/runtime.md, ``GET /turns``).

No deployment and no model: the host on a log of the test's own, with a
function at the planner, and once Pydantic AI's function model behind the
agent harness."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from flint.engine import Engine
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from tinderbox.actors import AgentActor
from tinderbox.host import Dispatcher, Host, MemoryState, SubmitResult, Turn
from tinderbox.log import SqliteLog
from tinderbox.runtime import load_protocol

from conftest import APP

PLAN = load_protocol(APP / "protocols" / "plan.protocol.json")
ASK = {"planId": "P-1", "projectId": "small", "goal": "small:board small:stream"}


def asked(tmp_path: Path) -> tuple[SqliteLog, Host]:
    """A host of both roles, on a new log, with the plan asked for."""
    log = SqliteLog.create(tmp_path / "plan.log")
    host = Host(log, [(PLAN, "lead"), (PLAN, "planner")], MemoryState())
    opening = host.opening(PLAN.content_hash, "lead")
    assert opening is not None
    [template] = opening["templates"]
    assert word(host.submit("lead", Engine.fill(template, ASK))) == "accepted"
    return log, host


def propose_twice(turn: Turn) -> Any:
    """Two proposals, each with a key of its own, and then the finish."""
    proposed = sum(1 for cell in turn["record"]["cells"] for message in cell["messages"] if message == "Propose")
    by = {template["message"]: template for template in turn["templates"]}
    if proposed < 2:
        number = proposed + 1
        return Engine.fill(by["Propose"], {"taskId": f"P-1/{number}", "title": f"Task {number}", "brief": "A brief", "componentId": "small:board"})
    return Engine.fill(by["Finish"], {"summary": "Two tasks"})


def word(submitted: SubmitResult) -> str:
    """The engine's word on a transaction."""
    said: str = submitted["outcome"]["outcome"]
    return said


def sent(log: SqliteLog) -> list[str]:
    return [kept.value["message"]["message"] for kept in log.read(0, 100) if kept.value.get("kind") == "sent"]


async def test_the_planner_is_asked_again_until_it_finishes_and_then_proposes_nothing(tmp_path: Path) -> None:
    log, host = asked(tmp_path)
    async for _ in Dispatcher(host, log, [(PLAN, "planner", propose_twice)]).run():
        pass
    # 1. Asked after each of its own messages: two proposals and the finish.
    assert sent(log) == ["Ask", "Propose", "Propose", "Finish"]
    # 3. After the finish the planner can send nothing, and a proposal is refused: summary is known.
    assert host.turns(PLAN.content_hash, "planner") == []
    record = host.record(PLAN.content_hash, "planner", {"planId": "P-1"})
    assert record is not None
    late = {"protocol": PLAN.content_hash, "message": "Propose", "keys": {"planId": "P-1"}, "out": {"taskId": "P-1/3", "title": "Late", "brief": "Late", "componentId": "small:board"}}
    refused = host.submit("planner", late)
    said: dict[str, Any] = dict(refused["outcome"])
    assert said["outcome"] == "refused"
    assert {"parameter": "summary", "reason": "must be unknown"} in said["reasons"]


async def test_the_lead_has_a_template_for_each_proposal_by_both_keys(tmp_path: Path) -> None:
    log, host = asked(tmp_path)
    async for _ in Dispatcher(host, log, [(PLAN, "planner", propose_twice)]).run():
        pass
    # 4. One turn for the plan; in it, Accept and Decline of each proposal, each with both keys.
    [turn] = host.turns(PLAN.content_hash, "lead")
    offered = sorted((template["message"], template["keys"]["planId"], template["keys"]["taskId"]) for template in turn["templates"])
    assert offered == [("Accept", "P-1", "P-1/1"), ("Accept", "P-1", "P-1/2"), ("Decline", "P-1", "P-1/1"), ("Decline", "P-1", "P-1/2")]
    accept = next(template for template in turn["templates"] if template["message"] == "Accept" and template["keys"]["taskId"] == "P-1/1")
    assert accept["in"] == {"projectId": "small", "title": "Task 1", "brief": "A brief", "componentId": "small:board"}
    assert word(host.submit("lead", Engine.fill(accept, {"acceptedBy": "olga"}))) == "accepted"
    [turn] = host.turns(PLAN.content_hash, "lead")
    assert sorted((template["message"], template["keys"]["taskId"]) for template in turn["templates"]) == [("Accept", "P-1/2"), ("Decline", "P-1/2")]


def minting(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """A model that reads nothing and proposes one task, with a taskId of
    its own making."""
    held = info.model_request_parameters.output_object
    if held is None:
        return ModelResponse(parts=[TextPart("Nothing to read.")])
    offered = {one["properties"]["kind"]["const"]: one["properties"]["data"] for one in held.json_schema["properties"]["result"]["anyOf"]}
    propose = offered["Propose"]["properties"]
    assert "taskId" in propose["out"]["properties"], "the schema of Propose asks the agent for the key"
    keys = {name: schema["const"] for name, schema in propose["keys"]["properties"].items()}
    data = {"protocol": propose["protocol"]["const"], "message": "Propose", "keys": keys, "out": {"taskId": "minted-by-the-agent", "title": "The board", "brief": "Show each task", "componentId": "small:board"}}
    return ModelResponse(parts=[TextPart(json.dumps({"result": {"kind": "Propose", "data": data}}))])


async def test_an_agent_mints_the_key_of_a_round(tmp_path: Path) -> None:
    log, host = asked(tmp_path)
    # 2. The agent harness at the planner: its answer has a taskId that it made, and the engine takes it.
    planner = AgentActor(PLAN, FunctionModel(minting), brief="You plan.")
    [turn] = host.turns(PLAN.content_hash, "planner")
    transaction = await planner(turn)
    assert transaction["out"]["taskId"] == "minted-by-the-agent"
    assert word(host.submit("planner", transaction)) == "accepted"
    [turn] = host.turns(PLAN.content_hash, "lead")
    assert {template["keys"]["taskId"] for template in turn["templates"]} == {"minted-by-the-agent"}
