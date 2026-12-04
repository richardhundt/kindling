// A project's tasks, read from the knowledge base, with the state of each.
// The state is read from which facts the bridge wrote: a fact is a
// parameter of a message, so there is no status to read (docs/bridge.md).

import { api, type Entity, type Json } from "./api";

export type State = "blocked" | "ready" | "with the worker" | "in review" | "done" | "not done";

export interface Task {
  id: string;
  title: string;
  brief: string;
  facts: Json;
  after: string[];
}

export interface Step {
  what: string;
  text: string;
}

export class Board {
  constructor(
    readonly project: string,
    readonly tasks: Task[],
  ) {}

  static async read(project: string): Promise<Board> {
    const of = await api.links({ type: "of_project", target_type: "Project", target_id: project });
    const ids = of.map((link) => link.source.id);
    if (ids.length === 0) {
      return new Board(project, []);
    }
    // The ids bare: a quoted value is taken with its quotes.  Kindling's ids have no comma.
    // friction 006
    const [entities, depends] = await Promise.all([
      api.entities("Task", { task_id: `in.(${ids.join(",")})`, limit: "100" }),
      api.links({ type: "depends_on" }),
    ]);
    const tasks = entities.map((entity) => task(entity, depends.filter((link) => link.source.id === entity.id).map((link) => link.target.id)));
    tasks.sort((a, b) => ids.indexOf(a.id) - ids.indexOf(b.id));
    return new Board(project, tasks);
  }

  task(id: string): Task | undefined {
    return this.tasks.find((task) => task.id === id);
  }

  state(task: Task): State {
    const outcome = task.facts.outcome;
    if (outcome === "done") return "done";
    if (outcome === "not_done") return "not done";
    if (task.facts.assigned_by === undefined) return this.ready(task) ? "ready" : "blocked";
    const last = history(task).at(-1);
    return last?.what.startsWith("Patch") ? "in review" : "with the worker";
  }

  /** Open, and no open task that it depends on blocks it.  Only the page
   * holds this: the engine takes an Assign of any task. */
  ready(task: Task): boolean {
    // friction 004
    return task.facts.outcome === undefined && task.after.every((id) => this.task(id)?.facts.outcome !== undefined);
  }

  /** Whether a task of the board is between its assignment and its end. */
  inFlight(): boolean {
    return this.tasks.some((task) => task.facts.assigned_by !== undefined && task.facts.outcome === undefined);
  }
}

function task(entity: Entity, after: string[]): Task {
  return { id: entity.id, title: String(entity.properties.title), brief: String(entity.properties.brief ?? ""), facts: entity.properties, after };
}

/** What happened to a task, in the order of the protocol. */
export function history(task: Task): Step[] {
  const facts = task.facts;
  const steps: Step[] = [];
  if (facts.assigned_by !== undefined) steps.push({ what: "Assigned", text: `by ${facts.assigned_by}` });
  for (const pass of [1, 2, 3]) {
    if (facts[`patch${pass}`] !== undefined) steps.push({ what: `Patch ${pass}`, text: String(facts[`patch${pass}`]) });
    if (facts[`fix${pass}`] !== undefined) steps.push({ what: `Sent back ${pass}`, text: String(facts[`fix${pass}`]) });
  }
  if (facts.outcome !== undefined) steps.push({ what: "Ended", text: facts.outcome === "done" ? "done" : "not done" });
  return steps;
}
