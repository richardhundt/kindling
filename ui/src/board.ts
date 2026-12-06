// A project's tasks, read from the knowledge base: what the lead planned,
// with what each depends on and which component it is about.  The state of
// a task is read from the stream of the log (story.ts), which is level with
// each event; the facts that the bridge writes can come after it
// (docs/runtime.md, "What a nudge does not promise").

import { api, type Entity } from "./api";
import type { Story } from "./story";

export type State = "blocked" | "ready" | "with the workshop" | "with the worker" | "parked" | "in review" | "fixes" | "done" | "not done";

export interface Task {
  id: string;
  title: string;
  brief: string;
  after: string[];
  about: string | undefined;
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
    // The ids bare: Kindling makes them, and none has a comma.
    const [entities, depends, about] = await Promise.all([
      api.entities("Task", { task_id: `in.(${ids.join(",")})`, limit: "100" }),
      api.links({ type: "depends_on" }),
      api.links({ type: "about" }),
    ]);
    const tasks = entities.map((entity) =>
      task(
        entity,
        depends.filter((link) => link.source.id === entity.id).map((link) => link.target.id),
        about.find((link) => link.source.id === entity.id)?.target.id,
      ),
    );
    tasks.sort((a, b) => ids.indexOf(a.id) - ids.indexOf(b.id));
    return new Board(project, tasks);
  }

  task(id: string): Task | undefined {
    return this.tasks.find((task) => task.id === id);
  }

  state(task: Task, story: Story): State {
    const outcome = story.outcome(task.id);
    if (outcome === "done") return "done";
    if (outcome === "not_done") return "not done";
    if (outcome === "fixes") return "fixes";
    const last = story.messages(task.id).at(-1);
    if (last === undefined) return this.ready(task, story) ? "ready" : "blocked";
    if (story.parked(task.id) !== undefined) return "parked";
    if (last.what === "Sealed") return "in review";
    return last.what === "Ready" ? "with the worker" : "with the workshop";
  }

  /** Open, and no open task that it depends on blocks it.  Only the page
   * holds this: the engine takes an Assign of any task. */
  ready(task: Task, story: Story): boolean {
    // friction 004
    return (
      story.messages(task.id).length === 0 &&
      task.after.every((id) => {
        const outcome = story.outcome(id);
        return outcome === "done" || outcome === "not_done";
      })
    );
  }
}

function task(entity: Entity, after: string[], about: string | undefined): Task {
  return { id: entity.id, title: String(entity.properties.title), brief: String(entity.properties.brief ?? ""), after, about };
}
