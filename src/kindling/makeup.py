"""A project's makeup, from a file of the form of Tinderbox's
``docs/contributing/architecture/primitives.yaml``, into the knowledge base.

    _venv/bin/python -m kindling.makeup docs/contributing/architecture/primitives.yaml \\
        --project tinderbox --name Tinderbox --root . --key apps/kindling/.data/keys/oscar

It runs outside the deployment and writes through its HTTP surface, as a
principal whose role holds the scopes for it (``setup.sh`` grants them to
``operator``).  What it writes:

- the project;
- a ``Component`` for each primitive, ``part_of`` the project;
- a ``Document`` for each path under ``docs`` and ``adrs``, which
  ``describes`` each component that names it;
- a ``Section`` for each heading of a document, ``section_of`` it, so that
  an agent can find and read a part of a document and not only the whole.

It reads what the knowledge base has of the project first and writes only
what differs, in one batch, whole or not at all: a component, document or
section of the project that the file no longer has is taken away.  Run
twice on the same file, the second run writes nothing.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

type Json = dict[str, Any]
type Key = tuple[str, str]
"""An entity: its type and its id."""
type Edge = tuple[str, Key, Key]
"""A link: its type, its source and its target."""

IDENTITY = {"Project": "project_id", "Component": "component_id", "Document": "document_id", "Section": "section_id"}
"""The identity property of each type that the makeup writes."""
LINKS = ("part_of", "describes", "section_of")
"""The relationships that the makeup writes."""
PAGE = 100
"""The most entities that one list of the knowledge base gives."""

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")


class NotAMakeup(ValueError):
    """The file is not of the form of ``primitives.yaml``."""


class NoSuchDocument(FileNotFoundError):
    """A primitive names a document that is not under the root."""


@dataclass
class Makeup:
    """What a project is made of, as entities and links of Kindling's
    ontology.  Every id but the project's begins with the project's id and
    a colon."""

    project: str
    entities: dict[Key, Json] = field(default_factory=dict)
    links: set[Edge] = field(default_factory=set)

    def add(self, type: str, id: str, properties: Json) -> Key:
        key = (type, id)
        self.entities[key] = {IDENTITY[type]: id, **properties}
        return key

    def owns(self, id: str) -> bool:
        """Whether an id is of this project's makeup."""
        return id.startswith(self.project + ":")


class Reader:
    """A file of the form of ``primitives.yaml`` to a ``Makeup``.  One step
    for each thing that a subclass might change: the ids, a component, a
    document, and how a document is cut into sections."""

    def __init__(self, root: Path) -> None:
        self.root = root
        """Where the paths of the file are taken from."""

    def read(self, path: Path, project: str, name: str) -> Makeup:
        try:
            given = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as error:
            raise NotAMakeup(f"{path} is not YAML: {error}") from error
        if not isinstance(given, dict) or not isinstance(given.get("primitives"), list):
            raise NotAMakeup(f"{path} has no list 'primitives'")
        groups = {group["id"]: group["name"] for group in given.get("groups", [])}
        made = Makeup(project)
        made.add("Project", project, {"name": name})
        for primitive in given["primitives"]:
            component = made.add("Component", self.component_id(project, primitive["id"]), self.component(primitive, groups))
            made.links.add(("part_of", component, ("Project", project)))
            for kind, member in (("document", "docs"), ("decision", "adrs")):
                for named in primitive.get(member) or []:
                    document = self.document(made, named, kind)
                    made.links.add(("describes", document, component))
        return made

    def component_id(self, project: str, primitive: str) -> str:
        return f"{project}:{primitive}"

    def document_id(self, project: str, path: str) -> str:
        return f"{project}:{path}"

    def component(self, primitive: Json, groups: dict[str, str]) -> Json:
        """The properties of a component.  A summary that is not a text is
        refused: YAML reads ``each: blocked`` as a key and its value, so a
        summary of several lines is written folded, ``summary: >-``."""
        summary = primitive.get("summary", "")
        if not isinstance(summary, str):
            raise NotAMakeup(f"the summary of '{primitive['id']}' is not a text: write it folded, 'summary: >-'")
        return {
            "name": primitive["name"],
            "summary": " ".join(summary.split()),
            "group": groups.get(primitive.get("group", ""), primitive.get("group", "")),
            "code": list(primitive.get("code") or []),
        }

    def document(self, made: Makeup, path: str, kind: str) -> Key:
        """The document at *path*, with its sections, once however many
        components name it."""
        id = self.document_id(made.project, path)
        key = ("Document", id)
        if key in made.entities:
            return key
        file = self.root / path
        if not file.is_file():
            raise NoSuchDocument(f"{path}, which the makeup names, is not under {self.root}")
        text = file.read_text(encoding="utf-8")
        sections = list(self.sections(text, path))
        made.add("Document", id, {"path": path, "title": sections[0][0] if sections else path, "kind": kind})
        for position, (heading, body) in enumerate(sections):
            section = made.add("Section", f"{id}:{position}", {"heading": heading, "position": position, "text": body})
            made.links.add(("section_of", section, key))
        return key

    def sections(self, text: str, path: str) -> Iterator[tuple[str, str]]:
        """Each heading of a Markdown text, with what is under it up to the
        next heading.  A heading in a block of code is none; what comes
        before the first heading is under the name of the file."""
        heading, lines, fenced = path, list[str](), False
        for line in text.splitlines():
            if FENCE.match(line):
                fenced = not fenced
            found = None if fenced else HEADING.match(line)
            if found is None:
                lines.append(line)
                continue
            if heading != path or "".join(lines).strip():
                yield heading, "\n".join(lines).strip()
            heading, lines = found.group(2), []
        yield heading, "\n".join(lines).strip()


class Changes:
    """What the knowledge base has of a project's makeup, and the batch
    that makes it what the file says."""

    def __init__(self, client: httpx.Client) -> None:
        self.client = client

    def had(self, makeup: Makeup) -> tuple[dict[Key, Json], set[Edge]]:
        """The entities and links of the makeup that are there now."""
        entities: dict[Key, Json] = {}
        answer = self.client.get(f"/entities/Project/{makeup.project}")
        if answer.status_code != 404:
            entities[("Project", makeup.project)] = self.ok(answer)["properties"]
        for type in ("Component", "Document", "Section"):
            for entity in self.every(type, {IDENTITY[type]: f"like.{makeup.project}:*"}):
                entities[(type, entity["id"])] = entity["properties"]
        links: set[Edge] = set()
        for kind in LINKS:
            for link in self.ok(self.client.get("/links", params={"type": kind})):
                edge: Edge = (kind, (link["source"]["type"], link["source"]["id"]), (link["target"]["type"], link["target"]["id"]))
                if makeup.owns(edge[1][1]) and (edge[1] in entities or edge[2] in entities):
                    links.add(edge)
        return entities, links

    def every(self, type: str, condition: dict[str, str]) -> Iterator[Json]:
        offset = 0
        while True:
            page: list[Json] = self.ok(self.client.get(f"/entities/{type}", params={**condition, "order": f"{IDENTITY[type]}.asc", "limit": str(PAGE), "offset": str(offset)}))
            yield from page
            if len(page) < PAGE:
                return
            offset += PAGE

    def batch(self, makeup: Makeup) -> list[Json]:
        """The changes, in an order in which each sees what it needs: the
        entities, the links, then what is to go."""
        entities, links = self.had(makeup)
        puts = [{"op": "put", "type": type, "properties": properties} for (type, id), properties in makeup.entities.items() if entities.get((type, id)) != properties]
        joins = [self.edge("link", edge) for edge in sorted(makeup.links - links)]
        gone = [key for key in entities if key not in makeup.entities]
        parts = [self.edge("unlink", edge) for edge in sorted(links - makeup.links) if edge[1] not in gone and edge[2] not in gone]
        deletes = [{"op": "delete", "type": type, "id": id} for type, id in sorted(gone)]
        return puts + joins + parts + deletes

    def edge(self, op: str, edge: Edge) -> Json:
        kind, source, target = edge
        return {"op": op, "type": kind, "source": {"type": source[0], "id": source[1]}, "target": {"type": target[0], "id": target[1]}}

    def apply(self, changes: list[Json]) -> None:
        if changes:
            self.ok(self.client.post("/batch", json=changes))

    def ok(self, answer: httpx.Response) -> Any:
        if answer.is_error:
            raise Refused(answer.status_code, answer.text)
        return None if answer.status_code == 204 else answer.json()


class Refused(RuntimeError):
    """The deployment refused a request: its status and what it said."""

    def __init__(self, status: int, said: str) -> None:
        super().__init__(f"{status}: {said}")
        self.status = status


def signed_in(api: str, name: str, key: str) -> httpx.Client:
    """A client with a bearer token for *name*'s one role."""
    answer = httpx.post(api + "/token", data={"username": name, "password": key})
    if answer.is_error:
        raise Refused(answer.status_code, answer.text)
    return httpx.Client(base_url=api, headers={"Authorization": f"Bearer {answer.json()['access_token']}"}, timeout=60.0)


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kindling.makeup", description="A project's makeup, from a file of the form of primitives.yaml, into Kindling's knowledge base.")
    parser.add_argument("file", type=Path, help="the file of the makeup")
    parser.add_argument("--project", required=True, help="the id of the project; each id of its makeup begins with it")
    parser.add_argument("--name", required=True, help="the name of the project")
    parser.add_argument("--root", type=Path, default=Path("."), help="where the paths of the file are taken from")
    parser.add_argument("--api", default="http://localhost:8765", help="the deployment's HTTP surface")
    parser.add_argument("--as", dest="name_as", default="oscar", help="the principal that writes")
    parser.add_argument("--key", type=Path, required=True, help="a file with the principal's key")
    options = parser.parse_args(arguments)
    makeup = Reader(options.root).read(options.file, options.project, options.name)
    with signed_in(options.api, options.name_as, options.key.read_text(encoding="utf-8").strip()) as client:
        changes = Changes(client)
        batch = changes.batch(makeup)
        changes.apply(batch)
    counts = {op: sum(1 for change in batch if change["op"] == op) for op in ("put", "link", "unlink", "delete")}
    kinds = {type: sum(1 for key in makeup.entities if key[0] == type) for type in IDENTITY}
    print(f"{options.project}: {kinds['Component']} components, {kinds['Document']} documents, {kinds['Section']} sections; "
          + ("nothing changed" if not batch else ", ".join(f"{count} {op}" for op, count in counts.items() if count)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
