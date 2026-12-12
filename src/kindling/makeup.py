"""Import a project's architecture makeup (in ``primitives.yaml`` format) into
the Kindling knowledge base over HTTP.

    .venv/bin/python -m kindling.makeup path/to/primitives.yaml \\
        --project tinderbox --name Tinderbox --root . --key .data/keys/oscar

Runs as a standalone CLI client authenticating as a principal with write
scopes (granted to ``operator`` by ``setup.sh``). Writes:

- the ``Project`` entity;
- a ``Component`` entity per primitive, linked ``part_of`` the project;
- a ``Document`` entity per path under ``docs`` and ``adrs``, linked
  ``describes`` to each component that references it;
- a ``Section`` entity per Markdown heading, linked ``section_of`` its
  document so agents can query and read individual sections.

Diffs the parsed file against the project's existing entities and links and
submits only the delta in one atomic ``POST /batch`` call (removing stale
components, documents, or sections). Running twice on an unchanged file is a
no-op.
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
from tinderbox.knowledge import Grounding

type Json = dict[str, Any]
type Key = tuple[str, str]
"""Entity key as ``(entity_type, entity_id)``."""
type Edge = tuple[str, Key, Key]
"""Directed link as ``(link_type, source_key, target_key)``."""

IDENTITY = {"Project": "project_id", "Component": "component_id", "Document": "document_id", "Section": "section_id"}
"""Primary-key property name for each entity type managed by the importer."""
LINKS = ("part_of", "describes", "section_of")
"""Relationship types managed by the importer."""
PAGE = 100
"""Page size used when paginating ``GET /entities/{type}``."""

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")


class NotAMakeup(ValueError):
    """Raised when the input file is not a valid ``primitives.yaml`` document."""


class NoSuchDocument(FileNotFoundError):
    """Raised when a primitive references a document path missing under ``root``."""


@dataclass
class Makeup:
    """In-memory graph of entities and links representing a project's makeup.

    Every non-project entity ID is prefixed with ``<project>:``.
    """

    project: str
    entities: dict[Key, Json] = field(default_factory=dict)
    links: set[Edge] = field(default_factory=set)

    def add(self, type: str, id: str, properties: Json) -> Key:
        key = (type, id)
        self.entities[key] = {IDENTITY[type]: id, **properties}
        return key

    def owns(self, id: str) -> bool:
        """Return whether *id* belongs to this project's namespace."""
        return id.startswith(self.project + ":")


class Reader:
    """Parse a ``primitives.yaml`` file and its Markdown docs into a ``Makeup``.

    Subclasses can override ``component_id``, ``document_id``, ``component``,
    ``document``, or ``sections`` to customize extraction.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        """Base directory for resolving relative document paths."""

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
        """Build entity properties for one component.

        Rejects non-string summaries (for example, unquoted YAML containing
        colons parsed as a mapping; write multiline summaries folded with
        ``summary: >-``).
        """
        summary = primitive.get("summary", "")
        if not isinstance(summary, str):
            raise NotAMakeup(f"the summary of '{primitive['id']}' is not a text: write it folded, 'summary: >-'")
        props: Json = {
            "name": primitive["name"],
            "summary": " ".join(summary.split()),
            "group": groups.get(primitive.get("group", ""), primitive.get("group", "")),
            "code": list(primitive.get("code") or []),
        }
        if primitive.get("test_cmd"):
            props["test_cmd"] = str(primitive["test_cmd"]).strip()
        if primitive.get("invariants"):
            props["invariants"] = [str(item) for item in primitive["invariants"]]
        return props

    def document(self, made: Makeup, path: str, kind: str) -> Key:
        """Register the document at *path* and its Markdown sections once,
        even when referenced by multiple components."""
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
            section = made.add(
                "Section",
                f"{id}:{position}",
                {"heading": heading, "position": position, "text": body},
            )
            made.links.add(("section_of", section, key))
        return key

    def sections(self, text: str, path: str) -> Iterator[tuple[str, str]]:
        """Split Markdown *text* into ``(heading, body)`` pairs, ignoring
        headings inside fenced code blocks. Leading text before the first
        heading uses *path* as its heading."""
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
    """Diffs a parsed ``Makeup`` against the knowledge base and applies the
    resulting batch over HTTP."""

    def __init__(self, client: httpx.Client) -> None:
        self.client = client

    def had(self, makeup: Makeup) -> tuple[dict[Key, Json], set[Edge]]:
        """Fetch existing entities and links for *makeup*'s project."""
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
        """Compute an ordered ``/batch`` payload: puts, then links, unlinks,
        and deletes so every operation sees its referenced endpoints."""
        entities, links = self.had(makeup)
        puts: list[Json] = []
        for (type, id), properties in makeup.entities.items():
            if entities.get((type, id)) == properties:
                continue
            item: Json = {"op": "put", "type": type, "properties": properties}
            if type in ("Component", "Document", "Section"):
                item["tier"] = "gold"
                item["authored_by"] = "makeup:primitives.yaml"
                if type == "Document" and properties.get("path"):
                    item["grounding"] = Grounding(scheme="manifest", summary=str(properties["path"]), verifier="makeup").model_dump(mode="json", exclude_none=True)
            puts.append(item)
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
    """Raised when the Kindling HTTP API returns an error response."""

    def __init__(self, status: int, said: str) -> None:
        super().__init__(f"{status}: {said}")
        self.status = status


def find_makeup_file(root: Path) -> Path | None:
    """Locate a repository's ``primitives.yaml`` manifest if present."""
    for rel in ("primitives.yaml", ".kindling/primitives.yaml", "docs/primitives.yaml"):
        candidate = root / rel
        if candidate.is_file():
            return candidate
    return None


def check_makeup(path: Path, root: Path) -> list[str]:
    """Mechanically validate a ``primitives.yaml`` file against *root*.

    Checks YAML syntax, required fields, unique primitive IDs, group references,
    and existence of every declared ``code``, ``docs``, and ``adrs`` path under *root*.
    Returns a list of human-readable error strings (empty when valid).
    """
    errors: list[str] = []
    if not path.is_file():
        return [f"makeup file not found: {path}"]
    try:
        given = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        return [f"{path} is not valid YAML: {error}"]
    if not isinstance(given, dict):
        return [f"{path} must be a YAML mapping"]

    raw_groups = given.get("groups") or []
    if not isinstance(raw_groups, list):
        errors.append("'groups' must be a list")
        group_ids: set[str] = set()
    else:
        group_ids = set()
        for idx, grp in enumerate(raw_groups):
            if not isinstance(grp, dict) or not grp.get("id") or not grp.get("name"):
                errors.append(f"groups[{idx}] must declare 'id' and 'name'")
            else:
                gid = str(grp["id"])
                if gid in group_ids:
                    errors.append(f"duplicate group id '{gid}'")
                group_ids.add(gid)

    primitives = given.get("primitives")
    if not isinstance(primitives, list) or not primitives:
        errors.append(f"{path} must declare a non-empty 'primitives' list")
        return errors

    seen_ids: set[str] = set()
    for idx, prim in enumerate(primitives):
        if not isinstance(prim, dict):
            errors.append(f"primitives[{idx}] must be a mapping")
            continue
        pid = prim.get("id")
        if not isinstance(pid, str) or not pid.strip():
            errors.append(f"primitives[{idx}] missing string 'id'")
            pid = f"#{idx}"
        elif pid in seen_ids:
            errors.append(f"duplicate primitive id '{pid}'")
        else:
            seen_ids.add(pid)
        if not isinstance(prim.get("name"), str) or not str(prim["name"]).strip():
            errors.append(f"primitive '{pid}' missing string 'name'")
        summary = prim.get("summary", "")
        if not isinstance(summary, str):
            errors.append(f"primitive '{pid}' summary must be a string (use 'summary: >-')")
        grp = prim.get("group")
        if grp and group_ids and str(grp) not in group_ids:
            errors.append(f"primitive '{pid}' references unknown group '{grp}'")
        for rel in prim.get("code") or []:
            target = root / str(rel)
            if not target.exists():
                errors.append(f"primitive '{pid}' code path missing: {rel}")
        for field_name in ("docs", "adrs"):
            for rel in prim.get(field_name) or []:
                target = root / str(rel)
                if not target.is_file():
                    errors.append(f"primitive '{pid}' {field_name} file missing: {rel}")
    return errors


async def sync_makeup_to_knowledge(
    knowledge: Any,
    path: Path,
    project: str,
    name: str,
    *,
    root: Path,
) -> dict[str, int]:
    """Diff *path* (``primitives.yaml``) against *knowledge* and apply one atomic batch.

    Preserves existing ``Project`` metadata (``forge_url``, ``forge_repo``, ``branch``,
    ``grants``, ``checkout``) and non-makeup links (``about``, ``applies_to``).
    """
    from tinderbox.knowledge import Delete, Join, NotFoundError, Part, Put, Ref, parse_query_params

    makeup = Reader(root).read(path, project, name)
    existing_entities: dict[Key, Json] = {}
    try:
        proj_ent = await knowledge.get("Project", project)
        existing_entities[("Project", project)] = dict(proj_ent.properties)
        # Preserve forge/checkout metadata already stored on Project.
        merged_proj = {**proj_ent.properties, "project_id": project, "name": name}
        makeup.entities[("Project", project)] = merged_proj
    except NotFoundError:
        pass

    for etype in ("Component", "Document", "Section"):
        offset = 0
        while True:
            page = await knowledge.find(
                etype,
                parse_query_params({IDENTITY[etype]: f"like.{project}:*", "order": f"{IDENTITY[etype]}.asc", "limit": str(PAGE), "offset": str(offset)}),
            )
            for entity in page:
                existing_entities[(etype, entity.id)] = dict(entity.properties)
            if len(page) < PAGE:
                break
            offset += PAGE

    existing_links: set[Edge] = set()
    for kind in LINKS:
        for link in await knowledge.links(type=kind):
            edge: Edge = (kind, (link.source.type, link.source.id), (link.target.type, link.target.id))
            if makeup.owns(edge[1][1]) and (edge[1] in existing_entities or edge[2] in existing_entities):
                existing_links.add(edge)

    changes: list[Any] = []
    counts = {"put": 0, "link": 0, "unlink": 0, "delete": 0}
    for (etype, eid), properties in makeup.entities.items():
        if existing_entities.get((etype, eid)) != properties:
            if etype in ("Component", "Document", "Section"):
                doc_grounding = (
                    Grounding(scheme="manifest", summary=str(properties["path"]), verifier="makeup")
                    if etype == "Document" and properties.get("path")
                    else None
                )
                changes.append(
                    Put(
                        type=etype,
                        properties=properties,
                        tier="gold",
                        authored_by="makeup:primitives.yaml",
                        grounding=doc_grounding,
                    )
                )
            else:
                changes.append(Put(type=etype, properties=properties))
            counts["put"] += 1
    for kind, src, dst in sorted(makeup.links - existing_links):
        changes.append(Join(type=kind, source=Ref(type=src[0], id=src[1]), target=Ref(type=dst[0], id=dst[1])))
        counts["link"] += 1
    gone = {key for key in existing_entities if key not in makeup.entities}
    for kind, src, dst in sorted(existing_links - makeup.links):
        if src not in gone and dst not in gone:
            changes.append(Part(type=kind, source=Ref(type=src[0], id=src[1]), target=Ref(type=dst[0], id=dst[1])))
            counts["unlink"] += 1
    for etype, eid in sorted(gone):
        changes.append(Delete(type=etype, id=eid))
        counts["delete"] += 1
    if changes:
        await knowledge.apply(changes)
    counts["components"] = sum(1 for k in makeup.entities if k[0] == "Component")
    counts["documents"] = sum(1 for k in makeup.entities if k[0] == "Document")
    counts["sections"] = sum(1 for k in makeup.entities if k[0] == "Section")
    return counts


def signed_in(api: str, name: str, key: str) -> httpx.Client:
    """Authenticate *name* via ``POST /token`` and return an authorized HTTP client."""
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
