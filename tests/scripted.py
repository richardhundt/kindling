"""The agents at the worker and at the planner with the model of the tests
in place of an endpoint: Pydantic AI's ``FunctionModel``, which answers as a script says.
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

from pydantic_ai.messages import ModelMessage, ModelResponse, RetryPromptPart, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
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
        message = next(name for name in offered if name == "Patch")
        properties = offered[message]["properties"]
        keys = {name: schema["const"] for name, schema in properties["keys"]["properties"].items()}
        component = read["about"][0]["properties"]["name"]
        document = read["documents"][0]["properties"]["path"]
        section = max(read["sections"], key=lambda one: one["properties"]["position"])["properties"]["heading"]
        patch = f"In {component}: what the task asks, resting on {document}, section '{section}'"
        data = {"protocol": properties["protocol"]["const"], "message": message, "keys": keys, "out": {"patch": patch}}
        return ModelResponse(parts=[TextPart(json.dumps({"result": {"kind": message, "data": data}} if several else data))])


class ScriptedWorker(AgentRole):
    """The agent plugin, with the script's model in place of an endpoint."""

    def model(self) -> Model | str:
        return FunctionModel(Script())


PROJECT = re.compile(r'"projectId":\s*"([^"]+)"')
PLAN = re.compile(r'"planId":\s*"([^"]+)"')
PROPOSED = re.compile(r'"componentId":\s*"([^"]+)"')


class PlanScript:
    """The replies of the planner's model.  It reads the components of
    the project by ``part_of``, incoming, and proposes a task about each of
    the first two, by their ids, that it has not proposed in this plan; then
    it finishes.  What it proposed is in its record, which the first
    request of each turn has."""

    PROPOSALS = 2

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        said = "\n".join(str(part.content) for message in messages for part in message.parts if isinstance(part, UserPromptPart))
        read: dict[str, Any] = {part.tool_call_id: part.content for message in messages for part in message.parts if isinstance(part, ToolReturnPart)}
        if info.model_request_parameters.output_object is None:
            if "components" in read:
                return ModelResponse(parts=[TextPart("I have read the components of the project.")])
            project = PROJECT.search(said)
            assert project is not None, "the turn names no projectId"
            return ModelResponse(parts=[ToolCallPart(NEIGHBOURS, {"type": "Project", "id": project.group(1), "relationship": "part_of", "incoming": True}, tool_call_id="components")])
        return self.decide(info, said, read["components"])

    def decide(self, info: AgentInfo, said: str, components: list[Any]) -> ModelResponse:
        held = info.model_request_parameters.output_object
        assert held is not None
        # Propose and Finish: Pydantic AI's union of kinds (friction 011).
        offered = {one["properties"]["kind"]["const"]: one["properties"]["data"] for one in held.json_schema["properties"]["result"]["anyOf"]}
        proposed = set(PROPOSED.findall(said))
        left = sorted(component["id"] for component in components if component["id"] not in proposed)
        if len(proposed) < self.PROPOSALS and left:
            properties = offered["Propose"]["properties"]
            keys = {name: schema["const"] for name, schema in properties["keys"]["properties"].items()}
            plan = PLAN.search(said)
            assert plan is not None
            component = next(one for one in components if one["id"] == left[0])
            out = {"taskId": f"{plan.group(1)}.agent{len(proposed) + 1}", "title": f"Mend {component['properties']['name']}", "brief": f"What the goal needs of {component['properties']['name']}.", "componentId": component["id"]}
            data = {"protocol": properties["protocol"]["const"], "message": "Propose", "keys": keys, "out": out}
            return ModelResponse(parts=[TextPart(json.dumps({"result": {"kind": "Propose", "data": data}}))])
        properties = offered["Finish"]["properties"]
        keys = {name: schema["const"] for name, schema in properties["keys"]["properties"].items()}
        data = {"protocol": properties["protocol"]["const"], "message": "Finish", "keys": keys, "out": {"summary": f"Proposed {len(proposed)} tasks."}}
        return ModelResponse(parts=[TextPart(json.dumps({"result": {"kind": "Finish", "data": data}}))])


class ScriptedPlanner(AgentRole):
    """The agent plugin at the planner, with the planner's script in place
    of an endpoint."""

    def model(self) -> Model | str:
        return FunctionModel(PlanScript())


PASS = re.compile(r'"passId":\s*"([^"]+)"')
VALUE = r'"{name}":\s*"((?:[^"\\]|\\.)*)"'
LIST, CHANGES, CLOSED, RUN = "shell_list_files", "shell_changes", "shell_write_file", "shell_run"


def said_of(said: str, name: str) -> str | None:
    """The text value *name* as the turn's prompt shows it in JSON."""
    found = re.findall(VALUE.format(name=name), said)
    return json.loads(f'"{found[-1]}"') if found else None


class ShellScript:
    """The replies of the worker's model with the shell tools of
    ``kindling.shell``.  What it does is in the task: the brief of the
    first pass, and the fix of the reviewer for a later one, each a list of
    ``write PATH: TEXT`` and ``run COMMAND``, divided by ``; ``.  In each
    pass it first lists the workspace, then writes each file and runs each
    command in that order, then asks what changed.  While it
    decides it tries one write more, of ``closed.txt``, which the closed
    tools do not run.  Its patch says which workspace its record names,
    what it found and what each write and each command gave, a refusal too.

    A brief that has ``fail once`` among its parts: the first ask of the
    task writes as the brief says and then gives no message, so the turn
    fails and is asked again; the second ask works as any other."""

    FAIL = "fail once"

    def __init__(self) -> None:
        self.asks: dict[str, int] = {}
        """How often each task's turn was begun, by the task's id."""

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        said = "\n".join(str(part.content) for message in messages for part in message.parts if isinstance(part, UserPromptPart))
        found_pass = PASS.search(said)
        assert found_pass is not None, "the turn names no passId"
        if len(messages) == 1 and info.model_request_parameters.output_object is None:
            self.asks[found_pass.group(1)] = self.asks.get(found_pass.group(1), 0) + 1
        got: dict[str, str] = {}
        for message in messages:
            for part in message.parts:
                if isinstance(part, ToolReturnPart):
                    # A tool that raised is a return marked to be tried again (docs/mcp.md, MCP-4).
                    got[part.tool_call_id] = ("refused: " if part.outcome == "retried" else "") + self.text(part.content)
                elif isinstance(part, RetryPromptPart) and part.tool_name is not None:
                    got[part.tool_call_id] = f"refused: {part.content}"
        steps = self.steps(said)
        if info.model_request_parameters.output_object is None:
            call = self.next(steps, got)
            return ModelResponse(parts=[call] if call is not None else [TextPart("I have changed what the task asks.")])
        if self.FAIL in (said_of(said, "brief") or "").split("; ") and self.asks[found_pass.group(1)] == 1:
            return ModelResponse(parts=[TextPart("I wrote the files, and I give no message this time.")])
        if "closed" not in got:
            return ModelResponse(parts=[ToolCallPart(CLOSED, {"path": "closed.txt", "text": "written while deciding"}, tool_call_id="closed")])
        return self.decide(info, said_of(said, "workspace"), steps, got)

    def text(self, content: Any) -> str:
        """What a tool gave, as one text: a list as JSON, however the toolset handed it on."""
        if isinstance(content, str) and content.startswith("["):
            content = json.loads(content)
        return content if isinstance(content, str) else json.dumps(content)

    def steps(self, said: str) -> list[tuple[str, dict[str, str]]]:
        """Each tool to call, and its arguments, in the order of the task:
        ``priorFix`` when non-empty on follow-up passes, else ``brief``."""
        prior = said_of(said, "priorFix")
        asked = prior if prior else (said_of(said, "brief") or "")
        found: list[tuple[str, dict[str, str]]] = []
        for one in asked.split("; "):
            if one.startswith("write ") and ": " in one:
                path, text = one.removeprefix("write ").split(": ", 1)
                found.append((CLOSED, {"path": path, "text": text}))
            elif one.startswith("run "):
                found.append((RUN, {"command": one.removeprefix("run ")}))
        return found

    def next(self, steps: list[tuple[str, dict[str, str]]], got: dict[str, str]) -> ToolCallPart | None:
        if "list" not in got:
            return ToolCallPart(LIST, {}, tool_call_id="list")
        for number, (tool, arguments) in enumerate(steps):
            if f"step-{number}" not in got:
                return ToolCallPart(tool, arguments, tool_call_id=f"step-{number}")
        if "changes" not in got:
            return ToolCallPart(CHANGES, {}, tool_call_id="changes")
        return None

    def decide(self, info: AgentInfo, workspace: str | None, steps: list[tuple[str, dict[str, str]]], got: dict[str, str]) -> ModelResponse:
        held = info.model_request_parameters.output_object
        assert held is not None
        several = "result" in held.json_schema["properties"]
        offered = {one["properties"]["kind"]["const"]: one["properties"]["data"] for one in held.json_schema["properties"]["result"]["anyOf"]} if several else {held.json_schema["properties"]["message"]["const"]: held.json_schema}
        message = next(name for name in offered if name == "Patch")
        properties = offered[message]["properties"]
        keys = {name: schema["const"] for name, schema in properties["keys"]["properties"].items()}
        patch = "; ".join([f"in {workspace}", f"found {got['list']}", *(got[f"step-{number}"] for number in range(len(steps)))])
        data = {"protocol": properties["protocol"]["const"], "message": message, "keys": keys, "out": {"patch": patch}}
        return ModelResponse(parts=[TextPart(json.dumps({"result": {"kind": message, "data": data}} if several else data))])


class ShellWorker(AgentRole):
    """The agent plugin at the worker, with the shell's script in place of
    an endpoint."""

    def model(self) -> Model | str:
        return FunctionModel(ShellScript())


REVIEW_CHECK = "review_check"
REVIEW_DIFF = "review_diff"
REVIEW_LIST = "review_list_files"
REVIEW_READ = "review_read_file"
REVIEW_GREP = "review_grep"
REVIEW_LOG = "review_log"


class ReviewScript:
    """The replies of the reviewer's model with the read-only git review
    tools of ``kindling.review``.  Inspects the sealed commit via
    ``review_check``, ``review_diff``, ``review_log``, ``review_list_files``
    (and ``review_read_file`` + ``review_grep`` on ``calc.py`` when present),
    then decides ``Take`` when the recorded check passed or ``Return`` with
    the fix when the check failed."""

    FIX = "write calc.py: def add(a, b): return a + b\n; run python3 -c 'assert __import__(\"calc\").add(2, 3) == 5'"

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        said = "\n".join(str(part.content) for message in messages for part in message.parts if isinstance(part, UserPromptPart))
        commit = said_of(said, "commit")
        assert commit is not None, "the reviewer turn names no commit"
        got: dict[str, str] = {}
        for message in messages:
            for part in message.parts:
                if isinstance(part, ToolReturnPart):
                    got[part.tool_call_id] = self.text(part.content)
                elif isinstance(part, RetryPromptPart) and part.tool_name is not None:
                    got[part.tool_call_id] = f"refused: {part.content}"
        if info.model_request_parameters.output_object is None:
            call = self.next(commit, got)
            return ModelResponse(parts=[call] if call is not None else [TextPart("I have inspected the sealed commit.")])
        return self.decide(info, commit, got)

    def text(self, content: Any) -> str:
        if isinstance(content, str) and content.startswith("["):
            content = json.loads(content)
        return content if isinstance(content, str) else json.dumps(content)

    def next(self, commit: str, got: dict[str, str]) -> ToolCallPart | None:
        if "check" not in got:
            return ToolCallPart(REVIEW_CHECK, {"commit": commit}, tool_call_id="check")
        if "diff" not in got:
            return ToolCallPart(REVIEW_DIFF, {"commit": commit}, tool_call_id="diff")
        if "log" not in got:
            return ToolCallPart(REVIEW_LOG, {"commit": commit}, tool_call_id="log")
        if "list" not in got:
            return ToolCallPart(REVIEW_LIST, {"commit": commit}, tool_call_id="list")
        if "calc.py" in got["list"] and "read" not in got:
            return ToolCallPart(REVIEW_READ, {"commit": commit, "path": "calc.py"}, tool_call_id="read")
        if "calc.py" in got["list"] and "grep" not in got:
            return ToolCallPart(REVIEW_GREP, {"commit": commit, "pattern": "def add", "path": "calc.py"}, tool_call_id="grep")
        return None

    def choice(self, commit: str, got: dict[str, str]) -> tuple[str, dict[str, str]]:
        if "result: passed" in got.get("check", ""):
            return "Take", {"taken": commit}
        return "Return", {"fix": self.FIX}

    def decide(self, info: AgentInfo, commit: str, got: dict[str, str]) -> ModelResponse:
        held = info.model_request_parameters.output_object
        assert held is not None
        offered = {one["properties"]["kind"]["const"]: one["properties"]["data"] for one in held.json_schema["properties"]["result"]["anyOf"]}
        message, out = self.choice(commit, got)
        properties = offered[message]["properties"]
        keys = {name: schema["const"] for name, schema in properties["keys"]["properties"].items()}
        data = {"protocol": properties["protocol"]["const"], "message": message, "keys": keys, "out": out}
        return ModelResponse(parts=[TextPart(json.dumps({"result": {"kind": message, "data": data}}))])


class AlwaysReturnScript(ReviewScript):
    """Reviewer script that inspects ``review_check`` and ``review_diff`` and
    always returns the patch."""

    def choice(self, commit: str, got: dict[str, str]) -> tuple[str, dict[str, str]]:
        return "Return", {"fix": "write note.txt: needs another pass"}


class DropScript(ReviewScript):
    """Reviewer script that inspects ``review_check`` and ``review_diff`` and
    drops the task immediately."""

    def choice(self, commit: str, got: dict[str, str]) -> tuple[str, dict[str, str]]:
        return "Drop", {"dropReason": "Specification is contradictory"}


class ScriptedReviewer(AgentRole):
    """The agent plugin at ``Work/reviewer``, with ``ReviewScript`` in place
    of an endpoint."""

    def model(self) -> Model | str:
        return FunctionModel(ReviewScript())


class AlwaysReturnReviewer(AgentRole):
    """The agent plugin at ``Work/reviewer`` that always returns patches."""

    def model(self) -> Model | str:
        return FunctionModel(AlwaysReturnScript())


class DropReviewer(AgentRole):
    """The agent plugin at ``Work/reviewer`` that drops tasks immediately."""

    def model(self) -> Model | str:
        return FunctionModel(DropScript())
