// Kindling HTTP client: authenticates via Tinderbox's HttpOnly session cookie
// (never handling bearer tokens in JavaScript).

export const API = import.meta.env.VITE_API ?? (import.meta.env.DEV ? "http://localhost:8765" : "");

export type Json = { [name: string]: unknown };

export interface Me {
  principal: string;
  role: string;
  roles: string[];
  expires: number;
}

export interface Entity {
  type: string;
  id: string;
  properties: Json;
}

export interface EntityVersion {
  type: string;
  id: string;
  version: number;
  op: "put" | "patch" | "promote" | "revoke" | "delete";
  properties: Json;
  tier: "gold" | "silver" | "bronze";
  status: "active" | "superseded" | "revoked" | "expired";
  valid_from: string;
  valid_to: string | null;
  recorded_at: string;
  superseded_at: string | null;
  authored_by: string | null;
  grounding: string | null;
}

export interface Ref {
  type: string;
  id: string;
}

export interface Link {
  type: string;
  source: Ref;
  target: Ref;
}

export interface OntologyProperty {
  name: string;
  type: string;
  required: boolean;
  identity: boolean;
  description: string | null;
}

export interface OntologyEntityType {
  label: string;
  description: string | null;
  properties: OntologyProperty[];
}

export interface OntologyRelationship {
  type: string;
  source: string;
  target: string;
  description: string | null;
}

export interface OntologyEnumValue {
  value: string;
  description: string | null;
}

export interface Ontology {
  entity_types: OntologyEntityType[];
  relationships: OntologyRelationship[];
  enumerations: Record<string, OntologyEnumValue[]>;
}

export interface SearchHit {
  entity: Entity;
  score: number;
}

export interface Template {
  protocol: string;
  message: string;
  keys: Json;
  in: Json;
  supply: string[];
}

export interface Turn {
  role: string;
  protocol: string;
  keys: Json;
  templates: Template[];
  record: Json;
}

export interface Parked {
  role: string;
  keys: Json;
  cause: number | null;
  error: string;
  why: string;
  reason: string;
  attempts: number;
}

export interface Kept {
  place: number;
  run: number;
  at: number;
  turn: { protocol: string; role: string; keys: Json };
  event: Json & { type: string };
}

export interface Run {
  run: number;
  turn: { protocol: string; role: string; keys: Json };
  began: number;
  ended: number | null;
  outcome: Json | null;
  events: Kept[];
}

export interface Consumer {
  name: string;
  offset: number;
  end: number;
  set_aside: { offset: number; error: string; why: string }[];
}

export interface PartError {
  error: string;
  why: string;
}

export interface Part {
  id: string;
  kind: string;
  state: "inactive" | "loading" | "active" | "unloading" | "failed";
  waits: string[];
  error: PartError | null;
}

export interface Parts {
  at: number;
  parts: Part[];
}

export interface Change {
  number: number;
  event: "changed" | "removed" | "failed";
  id: string;
  state: string | null;
  error: PartError | null;
  task: boolean | null;
}

export interface Patch {
  task: string;
  project: string;
  base: string;
  head: string;
  ended: boolean;
  files: string[];
  diff: string;
}

export interface Checked {
  task: string;
  commit: string;
  check: string;
  result: "passed" | "failed";
  status: number | null;
  output: string;
}

export interface EndpointHealth {
  id: string;
  kind: "chat" | "decision";
  url: string;
  model: string;
  roles: string[];
  plugins: string[];
  status: "healthy" | "degraded" | "down" | "unknown";
  probe_class: string;
  probe_detail: string | null;
  latency_ms: number | null;
  checked_at: number | null;
  actor_error: string | null;
  actor_class: string | null;
  actor_failed_at: number | null;
}

export interface ProjectSyncResult {
  project: string;
  repo: string;
  open_issues: number;
  created: string[];
  skipped: string[];
  drifted: string[];
  triaged: string[];
}

export interface SyncReport {
  projects: ProjectSyncResult[];
}

export interface ForgeProjectStatus {
  project: string;
  name: string;
  provider?: "forgejo" | "github";
  url?: string;
  repo: string;
  branch: string;
  remote: string;
  grants: string[];
  auto_triage: boolean;
  pr_on: string;
  checkout: string | null;
  last_sync: ProjectSyncResult | null;
}

export interface ForgeProfileSummary {
  id: string;
  provider: "forgejo" | "github";
  url: string;
  configured: boolean;
}

export interface ForgeProfilesResponse {
  profiles: ForgeProfileSummary[];
  default_image: string | null;
  images: string[];
}

export interface OnboardProjectRequest {
  project_id: string;
  name: string;
  forge_profile?: string | null;
  repo?: string | null;
  branch?: string;
  remote?: string;
  grants?: string[];
  auto_triage?: boolean;
  pr_on?: "merged" | "sealed" | "manual";
  checkout?: string | null;
  auto_clone?: boolean;
  image?: string | null;
  check?: string | null;
  scoped_check?: string | null;
  fast_check?: string | null;
  sync_makeup?: boolean;
}

export interface OnboardProjectResult {
  project_id: string;
  name: string;
  forge_profile: string | null;
  provider: "forgejo" | "github" | null;
  forge_url: string | null;
  repo: string | null;
  branch: string;
  checkout: string | null;
  cloned: boolean;
  makeup_synced: boolean;
  makeup_components: number;
  makeup_documents: number;
  makeup_sections: number;
}

export interface PullRequestResult {
  task_id: string;
  project: string;
  repo: string;
  branch: string;
  base: string;
  pushed: boolean;
  pr_number: number | null;
  pr_url: string | null;
  created: boolean;
  commented: boolean;
}

export interface QueueItem {
  task_id: string;
  project: string;
  commit: string;
  branch: string;
  touched_files: string[];
  status: "queued" | "in_batch" | "landed" | "failed";
  batch_id: string | null;
  merge_sha: string | null;
  reason: string | null;
  requeues: number;
  enqueued_at: string;
}

export interface BatchSummary {
  batch_id: string;
  project: string;
  target_branch: string;
  base_sha: string;
  task_ids: string[];
  status: "open" | "resolving" | "in_review" | "landed" | "split" | "failed";
  outcome: string | null;
  merge_sha: string | null;
  check: string | null;
  conflict_task: string | null;
  conflict_files: string[];
  conflict_reason: string | null;
  resolution_summary: string | null;
  resolved_commit: string | null;
  resolved_check: string | null;
  split_left: string[];
  split_right: string[];
  reason: string | null;
}

export interface QueueSnapshot {
  projects: Record<string, QueueItem[]>;
  active_batches: Record<string, string | null>;
  batches: BatchSummary[];
}

export class Refused extends Error {
  constructor(
    readonly status: number,
    readonly error: string,
    readonly why: string,
  ) {
    super(`${status} ${error}: ${why}`);
    this.name = "Refused";
  }
}

async function call<T>(method: string, path: string, body?: unknown, form?: URLSearchParams): Promise<T> {
  const init: RequestInit = { method, credentials: "include" };
  if (form !== undefined) {
    init.body = form;
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers = { "Content-Type": "application/json" };
  }
  const answer = await fetch(API + path, init);
  if (!answer.ok) {
    const said = await answer.json().catch(() => ({}));
    const error = typeof said.error === "string" ? said.error : answer.statusText;
    const why = typeof said.why === "string" ? said.why : JSON.stringify(said.detail ?? said);
    throw new Refused(answer.status, error, why);
  }
  return answer.status === 204 ? (undefined as T) : ((await answer.json()) as T);
}

function query(parameters: Record<string, string>): string {
  const encoded = new URLSearchParams(parameters).toString();
  return encoded ? "?" + encoded : "";
}

function encodeEntityPath(id: string): string {
  return id.split("/").map(encodeURIComponent).join("/");
}

export const api = {
  signIn: (username: string, key: string, role: string) =>
    call<Me>("POST", "/session", undefined, new URLSearchParams({ username, password: key, ...(role === "" ? {} : { scope: role }) })),
  switchRole: (role: string) => call<Me>("PATCH", "/session", { role }),
  signOut: () => call<void>("DELETE", "/session"),
  me: () => call<Me>("GET", "/me"),

  ontology: () => call<Ontology>("GET", "/ontology"),
  scopes: () => call<string[]>("GET", "/scopes"),

  entities: (type: string, parameters: Record<string, string> = {}) =>
    call<Entity[]>("GET", `/entities/${encodeURIComponent(type)}` + query(parameters)),
  entity: (type: string, id: string) =>
    call<Entity>("GET", `/entities/${encodeURIComponent(type)}/${encodeEntityPath(id)}`),
  put: (type: string, id: string, properties: Json) =>
    call<Entity>("PUT", `/entities/${encodeURIComponent(type)}/${encodeEntityPath(id)}`, properties),
  patchEntity: (type: string, id: string, properties: Json) =>
    call<Entity>("PATCH", `/entities/${encodeURIComponent(type)}/${encodeEntityPath(id)}`, properties),
  deleteEntity: (type: string, id: string) =>
    call<void>("DELETE", `/entities/${encodeURIComponent(type)}/${encodeEntityPath(id)}`),
  entityVersions: (type: string, options: { limit?: number; offset?: number } = {}) =>
    call<EntityVersion[]>(
      "GET",
      `/versions/${encodeURIComponent(type)}` +
        query({
          limit: String(options.limit ?? 200),
          ...(options.offset ? { offset: String(options.offset) } : {}),
        }),
    ),
  entityHistory: (type: string, id: string) =>
    call<EntityVersion[]>("GET", `/history/${encodeURIComponent(type)}/${encodeEntityPath(id)}`),
  entityAt: (type: string, id: string, options: { valid_at?: string; recorded_at?: string } = {}) =>
    call<EntityVersion>(
      "GET",
      `/at/${encodeURIComponent(type)}/${encodeEntityPath(id)}` +
        query({
          ...(options.valid_at ? { valid_at: options.valid_at } : {}),
          ...(options.recorded_at ? { recorded_at: options.recorded_at } : {}),
        }),
    ),
  promoteEntity: (type: string, id: string, body: { target_tier: "gold" | "silver" | "bronze"; grounding?: string; ttl_days?: number | null }) =>
    call<EntityVersion>("POST", `/medallion/${encodeURIComponent(type)}/${encodeEntityPath(id)}/promote`, body),
  revokeEntity: (type: string, id: string, body: { reason?: string; superseded_by?: string } = {}) =>
    call<EntityVersion>("POST", `/medallion/${encodeURIComponent(type)}/${encodeEntityPath(id)}/revoke`, body),
  links: (parameters: Record<string, string>) => call<Link[]>("GET", "/links" + query(parameters)),
  link: (link: Link) => call<void>("PUT", "/links", link),
  unlink: (link: Link) => call<void>("DELETE", "/links", link),
  searchKnowledge: (q: string, options: { type?: string; limit?: number; least?: number } = {}) =>
    call<SearchHit[]>(
      "GET",
      "/search" +
        query({
          q,
          ...(options.type ? { type: options.type } : {}),
          ...(options.limit !== undefined ? { limit: String(options.limit) } : {}),
          ...(options.least !== undefined ? { least: String(options.least) } : {}),
        }),
    ),

  turns: (role?: string) => call<Turn[]>("GET", "/turns" + query({ limit: "100", ...(role ? { role } : {}) })),
  opening: (role?: string) => call<Turn>("GET", "/opening" + (role ? query({ role }) : "")),
  send: (template: Template, values: Json) => call<Json>("POST", "/messages", { transaction: fill(template, values) }),

  trajectories: (role: string, keys: Json) => call<Run[]>("GET", "/trajectories" + query({ role, keys: JSON.stringify(keys) })),

  parked: () => call<Parked[]>("GET", "/parked"),
  release: (role: string, keys: Json) => call<void>("POST", "/parked/release", { role, keys }),
  consumers: () => call<Consumer[]>("GET", "/consumers"),
  retry: (name: string) => call<Json>("POST", `/consumers/${encodeURIComponent(name)}/retry`),

  parts: () => call<Parts>("GET", "/parts"),
  check: (task: string, commit: string) => call<Checked>("GET", `/workspaces/${encodeURIComponent(task)}/check` + query({ commit })),
  patch: (task: string, commit?: string) => call<Patch>("GET", `/workspaces/${encodeURIComponent(task)}/patch` + (commit === undefined ? "" : query({ commit }))),

  healthModels: () => call<EndpointHealth[]>("GET", "/health/models"),
  probeModels: () => call<EndpointHealth[]>("POST", "/health/models/probe"),

  forgeProjects: () => call<ForgeProjectStatus[]>("GET", "/forge/projects"),
  forgeProfiles: () => call<ForgeProfilesResponse>("GET", "/forge/profiles"),
  onboardProject: (body: OnboardProjectRequest) => call<OnboardProjectResult>("POST", "/projects/onboard", body),
  offboardProject: (project: string) => call<void>("DELETE", `/projects/${encodeURIComponent(project)}/onboard`),
  forgeSync: (project?: string) => call<SyncReport>("POST", "/forge/sync" + (project ? query({ project }) : "")),
  forgePr: (task: string) => call<PullRequestResult>("POST", `/forge/pr/${encodeURIComponent(task)}`),

  integrateQueue: (project?: string) => call<QueueSnapshot>("GET", "/integrate/queue" + (project ? query({ project }) : "")),
  integrateEnqueue: (project: string, task_id: string, commit?: string, flush = true) =>
    call<{ item: QueueItem; batch_id: string | null }>("POST", "/integrate/enqueue", { project, task_id, ...(commit ? { commit } : {}), flush }),
  integrateFlush: (project?: string) => call<{ started: string[] }>("POST", "/integrate/flush", project ? { project } : {}),
};

export function routeGone(error: unknown): boolean {
  return error instanceof Refused && error.status === 404 && error.why === JSON.stringify("Not Found");
}

export function fill(template: Template, values: Json): Json {
  return { protocol: template.protocol, message: template.message, keys: template.keys, out: values };
}
