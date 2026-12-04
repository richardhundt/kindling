// What a project is made of: its components, the documents that describe
// each, and the sections of a document.  The operator puts them into the
// knowledge base with `python -m kindling.makeup`; the page only reads them.

import { api, type Entity } from "./api";

export interface Component {
  id: string;
  name: string;
  summary: string;
  group: string;
  documents: Document[];
}

export interface Document {
  id: string;
  path: string;
  title: string;
  kind: string;
}

export interface Section {
  id: string;
  heading: string;
  position: number;
  text: string;
}

const IDENTITY: Record<string, string> = { Component: "component_id", Document: "document_id", Section: "section_id" };

/** The entities of a type by their ids, in lists of a hundred.  A document's
 * id has its path in it, and an id with a slash has no route of its own:
 * `GET /entities/Document/{id}` is 404 for it.  Each id is quoted, so that
 * a comma in one does not divide it (docs/knowledge.md, FIND-9). */
export async function byIds(type: string, ids: string[]): Promise<Entity[]> {
  // friction 009
  const found: Entity[] = [];
  for (let start = 0; start < ids.length; start += 100) {
    const some = ids.slice(start, start + 100).map((id) => JSON.stringify(id));
    found.push(...(await api.entities(type, { [IDENTITY[type]]: `in.(${some.join(",")})`, limit: "100" })));
  }
  return found;
}

export class Makeup {
  constructor(
    readonly project: string,
    readonly components: Component[],
  ) {}

  static async read(project: string): Promise<Makeup> {
    const parts = await api.links({ type: "part_of", target_type: "Project", target_id: project });
    const ids = parts.map((link) => link.source.id);
    if (ids.length === 0) return new Makeup(project, []);
    const [components, describes] = await Promise.all([byIds("Component", ids), api.links({ type: "describes" })]);
    const mine = describes.filter((link) => ids.includes(link.target.id));
    const documents = new Map((await byIds("Document", [...new Set(mine.map((link) => link.source.id))])).map((entity) => [entity.id, document(entity)]));
    const made = components.map((entity) => ({
      id: entity.id,
      name: String(entity.properties.name),
      summary: String(entity.properties.summary ?? ""),
      group: String(entity.properties.group ?? ""),
      documents: mine
        .filter((link) => link.target.id === entity.id)
        .map((link) => documents.get(link.source.id))
        .filter((one): one is Document => one !== undefined)
        .sort((a, b) => a.path.localeCompare(b.path)),
    }));
    made.sort((a, b) => a.group.localeCompare(b.group) || a.name.localeCompare(b.name));
    return new Makeup(project, made);
  }

  component(id: string): Component | undefined {
    return this.components.find((one) => one.id === id);
  }
}

function document(entity: Entity): Document {
  return { id: entity.id, path: String(entity.properties.path), title: String(entity.properties.title ?? entity.properties.path), kind: String(entity.properties.kind ?? "document") };
}

/** The sections of a document, in their order. */
export async function sections(document: string): Promise<Section[]> {
  const within = await api.links({ type: "section_of", target_type: "Document", target_id: document });
  const found = await byIds(
    "Section",
    within.map((link) => link.source.id),
  );
  return found
    .map((entity) => ({ id: entity.id, heading: String(entity.properties.heading), position: Number(entity.properties.position), text: String(entity.properties.text ?? "") }))
    .sort((a, b) => a.position - b.position);
}
