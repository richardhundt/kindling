"""The agent at the worker with the model of the tests in place of an
endpoint: Pydantic AI's ``FunctionModel``, which answers as a script says.
No test reaches a model.

``agent.yml`` lays the agent over the worker; the tests' patch then names
this plugin for the same entry:

    - {id: worker-agent, name: "scripted:ScriptedWorker", config: {model: {name: scripted}}}

The script reads as a worker should: the task's component by ``about``,
the component's documents by ``describes``, and the first document's
sections by ``section_of``.  Its patch names the component, the document
and a section that it read.  A task that is about no component has nothing
to rest a patch on, and the script then answers in prose, which is no
message: the turn fails, and is parked when the retries are spent.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from tinderbox.runtime import AgentRole

TASK = re.compile(r'"taskId":\s*"([^"]+)"')
NEIGHBOURS = "knowledge_neighbours"


class Script:
    """The replies of the model, from what the conversation has."""

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        read = {part.tool_call_id: part.content for message in messages for part in message.parts if isinstance(part, ToolReturnPart)}
        if info.model_request_parameters.output_object is None:
            call = self.next(self.task(messages), read)
            return ModelResponse(parts=[call] if call is not None else [TextPart("I have read what I need.")])
        return self.decide(info, read)

    def task(self, messages: list[ModelMessage]) -> str:
        said = "\n".join(str(part.content) for message in messages for part in message.parts if isinstance(part, UserPromptPart))
        found = TASK.search(said)
        assert found is not None, "the turn names no taskId"
        return found.group(1)

    def next(self, task: str, read: dict[str, Any]) -> ToolCallPart | None:
        """The next read: the component, its documents, the first
        document's sections; or none when that is done or there is no
        component."""
        if "about" not in read:
            return ToolCallPart(NEIGHBOURS, {"type": "Task", "id": task, "relationship": "about"}, tool_call_id="about")
        if not read["about"]:
            return None
        if "documents" not in read:
            return ToolCallPart(NEIGHBOURS, {"type": "Component", "id": read["about"][0]["id"], "relationship": "describes", "incoming": True}, tool_call_id="documents")
        if read["documents"] and "sections" not in read:
            return ToolCallPart(NEIGHBOURS, {"type": "Document", "id": read["documents"][0]["id"], "relationship": "section_of", "incoming": True}, tool_call_id="sections")
        return None

    def decide(self, info: AgentInfo, read: dict[str, Any]) -> ModelResponse:
        if not read.get("about") or not read.get("sections"):
            return ModelResponse(parts=[TextPart("The task is about no component, so I have nothing to rest a patch on.")])
        held = info.model_request_parameters.output_object
        assert held is not None
        # One message that the role can send is the schema of its
        # transaction itself; several are Pydantic AI's union of kinds.
        # friction 011
        several = "result" in held.json_schema["properties"]
        offered = {one["properties"]["kind"]["const"]: one["properties"]["data"] for one in held.json_schema["properties"]["result"]["anyOf"]} if several else {held.json_schema["properties"]["message"]["const"]: held.json_schema}
        message = next(name for name in offered if name.startswith("Patch"))
        properties = offered[message]["properties"]
        keys = {name: schema["const"] for name, schema in properties["keys"]["properties"].items()}
        component = read["about"][0]["properties"]["name"]
        document = read["documents"][0]["properties"]["path"]
        section = max(read["sections"], key=lambda one: one["properties"]["position"])["properties"]["heading"]
        patch = f"In {component}: what the task asks, resting on {document}, section '{section}'"
        data = {"protocol": properties["protocol"]["const"], "message": message, "keys": keys, "out": {message.lower(): patch}}
        return ModelResponse(parts=[TextPart(json.dumps({"result": {"kind": message, "data": data}} if several else data))])


class ScriptedWorker(AgentRole):
    """The agent plugin, with the script's model in place of an endpoint."""

    def model(self) -> Model | str:
        return FunctionModel(Script())
