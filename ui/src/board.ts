// Project tasks read from the knowledge base and enriched with live protocol state.

import { api, type Entity } from "./api";
import type { Story } from "./story";

export type State = "blocked" | "ready" | "escalated" | "deferred" | "dropped" | "working" | "in review" | "fixes" | "parked" | "done" | "not done";

export interface Task {
  id: string;
  project: string;
  title: string;
  brief: string;
  after: string[];
  about: string | undefined;
  kind: string | undefined;
  priority: string | undefined;
  risk: string | undefined;
  actionable: boolean | undefined;
  confidence: number | undefined;
  triageBand: string | undefined;
  triageDecision: string | undefined;
  triageReason: string | undefined;
  externalRef: string | undefined;
  issueUrl: string | undefined;
  prNumber: number | undefined;
  prUrl: string | undefined;
  passId: string | undefined;
  commit: string | undefined;
  check: string | undefined;
  merge: string | undefined;
  reason: string | undefined;
  outcome: string | undefined;
}

export class Board {
  constructor(
    readonly project: string,
    readonly tasks: Task[],
  ) {}

  static async read(project: string): Promise<Board> {
    const [ofLinks, depends, about] = await Promise.all([
      project === "" ? api.links({ type: "of_project" }) : api.links({ type: "of_project", target_type: "Project", target_id: project }),
      api.links({ type: "depends_on" }),
      api.links({ type: "about" }),
    ]);
    const taskLinks = ofLinks.filter((link) => link.source.type === "Task");
    if (taskLinks.length === 0) {
      return new Board(project, []);
    }
    const projectByTask = new Map(taskLinks.map((link) => [link.source.id, link.target.id]));
    const ids = [...projectByTask.keys()];
    // Fetch in batches of 100 to respect Tinderbox's max query limit.
    const entities: Entity[] = [];
    for (let i = 0; i < ids.length; i += 100) {
      const slice = ids.slice(i, i + 100);
      const quoted = slice.map((id) => JSON.stringify(id)).join(",");
      const batch = await api.entities("Task", { task_id: `in.(${quoted})`, limit: "100" });
      entities.push(...batch);
    }
    const tasks = entities.map((entity) =>
      toTask(
        entity,
        projectByTask.get(entity.id) ?? project,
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
    const outcome = story.outcome(task.id) ?? task.outcome;
    if (outcome === "done") return "done";
    if (outcome === "not_done") return "not done";
    if (story.parked(task.id) !== undefined) return "parked";
    if (outcome === "fixes") return "fixes";
    const lastInt = story.integrateMessages(task.id).at(-1);
    if (lastInt !== undefined) {
      if (lastInt.what === "SealedResolution") return "in review";
      return "working";
    }
    const lastWork = story.workMessages(task.id).at(-1);
    if (lastWork !== undefined) {
      if (lastWork.what === "Sealed") return "in review";
      return "working";
    }
    if (task.commit && !task.outcome) return "in review";
    if (task.passId && !task.outcome) return "working";
    if (task.triageDecision === "deferred") return "deferred";
    if (task.triageDecision === "dropped") return "dropped";
    if (task.triageBand === "escalated" && !task.triageDecision) return "escalated";
    return this.ready(task, story) ? "ready" : "blocked";
  }

  ready(task: Task, story: Story): boolean {
    return (
      story.workMessages(task.id).length === 0 &&
      !task.passId &&
      !task.outcome &&
      task.triageDecision !== "deferred" &&
      task.triageDecision !== "dropped" &&
      !(task.triageBand === "escalated" && !task.triageDecision) &&
      task.after.every((id) => {
        const dep = this.task(id);
        const outcome = story.outcome(id) ?? dep?.outcome;
        return outcome === "done" || outcome === "not_done";
      })
    );
  }
}

function str(v: unknown): string | undefined {
  return typeof v === "string" && v !== "" ? v : undefined;
}

function num(v: unknown): number | undefined {
  return typeof v === "number" ? v : undefined;
}

function bool(v: unknown): boolean | undefined {
  return typeof v === "boolean" ? v : undefined;
}

function toTask(entity: Entity, project: string, after: string[], about: string | undefined): Task {
  const p = entity.properties;
  return {
    id: entity.id,
    project,
    title: String(p.title ?? entity.id),
    brief: String(p.brief ?? ""),
    after,
    about,
    kind: str(p.kind),
    priority: str(p.priority),
    risk: str(p.risk),
    actionable: bool(p.actionable),
    confidence: num(p.confidence),
    triageBand: str(p.triage_band),
    triageDecision: str(p.triage_decision),
    triageReason: str(p.triage_reason),
    externalRef: str(p.external_ref),
    issueUrl: str(p.issue_url),
    prNumber: num(p.pr_number),
    prUrl: str(p.pr_url),
    passId: str(p.pass_id),
    commit: str(p.commit),
    check: str(p.check),
    merge: str(p.merge),
    reason: str(p.reason),
    outcome: str(p.outcome),
  };
}
