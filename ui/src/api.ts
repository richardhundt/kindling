// Tinderbox's HTTP surface, as the page calls it: with the session cookie,
// never a token in the page's hands (docs/server.md, "For a page in a browser").

export const API = import.meta.env.VITE_API ?? "http://localhost:8765";

export type Json = { [name: string]: unknown };

export interface Me {
  principal: string;
  role: string;
  expires: number;
}

export interface Entity {
  type: string;
  id: string;
  properties: Json;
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

/** One event of AG-UI as the trajectory keeps it (docs/trajectory.md). */
export interface Kept {
  place: number;
  run: number;
  at: number;
  turn: { protocol: string; role: string; keys: Json };
  event: Json & { type: string };
}

/** One ask of a turn of an agent, with its events in order. */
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

/** What a failed part of the deployment failed with: no traceback. */
export interface PartError {
  error: string;
  why: string;
}

/** One part of the deployment, as Kindling's own plugin lists it (GET /parts). */
export interface Part {
  id: string;
  kind: string;
  state: "inactive" | "loading" | "active" | "unloading" | "failed";
  waits: string[];
  error: PartError | null;
}

export interface Parts {
  /** The number of the next change: the stream starts there. */
  at: number;
  parts: Part[];
}

/** One change of a part, as the kernel told it (GET /parts/events). */
export interface Change {
  number: number;
  event: "changed" | "removed" | "failed";
  id: string;
  state: string | null;
  error: PartError | null;
  task: boolean | null;
}

/** The patch of a task, as Kindling's workshop gives it
 * (GET /workspaces/{task}/patch?commit=): what the task's branch changed from
 * the commit that its workspace began from up to a commit, as git computes it. */
export interface Patch {
  task: string;
  project: string;
  base: string;
  head: string;
  ended: boolean;
  files: string[];
  diff: string;
}

/** The project's check of a sealed commit, as Kindling's workshop kept it
 * (GET /workspaces/{task}/check?commit=). */
export interface Checked {
  task: string;
  commit: string;
  /** The command, as the deployment names it. */
  check: string;
  result: "passed" | "failed";
  /** The exit status; null when the check was ended at its time limit. */
  status: number | null;
  /** The status or the time limit, then the end of what the check printed. */
  output: string;
}

/** What Tinderbox refused: its status, the name of its error and what it said. */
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
  return "?" + new URLSearchParams(parameters).toString();
}

export const api = {
  /** A session is for one role: a person with several names the one
   * (docs/server.md, "Known limits"). */
  signIn: (username: string, key: string, role: string) =>
    call<Me>("POST", "/session", undefined, new URLSearchParams({ username, password: key, ...(role === "" ? {} : { scope: role }) })),
  signOut: () => call<void>("DELETE", "/session"),
  me: () => call<Me>("GET", "/me"),

  entities: (type: string, parameters: Record<string, string> = {}) => call<Entity[]>("GET", `/entities/${type}` + query(parameters)),
  entity: (type: string, id: string) => call<Entity>("GET", `/entities/${type}/${encodeURIComponent(id)}`),
  put: (type: string, id: string, properties: Json) => call<Entity>("PUT", `/entities/${type}/${encodeURIComponent(id)}`, properties),
  links: (parameters: Record<string, string>) => call<Link[]>("GET", "/links" + query(parameters)),
  link: (link: Link) => call<void>("PUT", "/links", link),

  turns: () => call<Turn[]>("GET", "/turns" + query({ limit: "100" })),
  opening: () => call<Turn>("GET", "/opening"),
  send: (template: Template, values: Json) => call<Json>("POST", "/messages", { transaction: fill(template, values) }),

  trajectories: (role: string, keys: Json) => call<Run[]>("GET", "/trajectories" + query({ role, keys: JSON.stringify(keys) })),

  parked: () => call<Parked[]>("GET", "/parked"),
  release: (role: string, keys: Json) => call<void>("POST", "/parked/release", { role, keys }),
  consumers: () => call<Consumer[]>("GET", "/consumers"),
  retry: (name: string) => call<Json>("POST", `/consumers/${encodeURIComponent(name)}/retry`),

  parts: () => call<Parts>("GET", "/parts"),
  check: (task: string, commit: string) => call<Checked>("GET", `/workspaces/${encodeURIComponent(task)}/check` + query({ commit })),
  patch: (task: string, commit?: string) => call<Patch>("GET", `/workspaces/${encodeURIComponent(task)}/patch` + (commit === undefined ? "" : query({ commit }))),
};

/** Whether *error* is the answer to a route that is not there now: the
 * plugin that adds it is not mounted, as the routes of the runtime are not
 * while the runtime is failed.  FastAPI's own 404 has no name of an error,
 * where a route's 404 names one (ResourceNotFoundError, NotFoundError). */
// friction 022
export function routeGone(error: unknown): boolean {
  return error instanceof Refused && error.status === 404 && error.why === JSON.stringify("Not Found");
}

/** A template filled with what its role supplies: `in` is left out and
 * `out` has each value of `supply` (docs/runtime.md, beside POST /messages). */
export function fill(template: Template, values: Json): Json {
  return { protocol: template.protocol, message: template.message, keys: template.keys, out: values };
}
