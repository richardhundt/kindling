// What happened to each task and to each plan, from the stream of the log
// alone: each message that was sent, and each turn that was parked or
// released.  The log is read from its start at each load of the page, and
// the entries of each task and of each plan are kept here.
// friction 012

import type { Json } from "./api";
import type { Event } from "./live";

/** The messages of each protocol, by name: an entry says the hash of its
 * protocol, and the page knows the two protocols by their messages. */
const PLAN = new Set(["Ask", "Propose", "Accept", "Decline", "Finish"]);

/** The workshop's messages that end a task as not done. */
const ENDED = new Set(["Unavailable", "MergeFailed", "Dropped"]);

export interface Happening {
  offset: number;
  kind: "message" | "parked" | "released";
  /** The message, or the role whose turn it is. */
  what: string;
  /** The role that sent it, and who when a person did. */
  who: string;
  text: string;
  /** The commit's id of a patch that the workshop sealed. */
  commit?: string;
  /** What the project's check said of that commit: passed, failed, or none when the project has no check. */
  check?: string;
}

export interface Proposal {
  task: string;
  title: string;
  brief: string;
  component: string;
  /** What the lead answered, when she has. */
  answer?: { accepted: boolean; by: string; why: string };
}

export interface Plan {
  id: string;
  project: string;
  goal: string;
  asked: Happening;
  proposals: Proposal[];
  /** The planner's summary, once it has finished. */
  finished?: string;
  /** Each message of the plan and each turn that was parked or released. */
  happened: Happening[];
}

export class Story {
  private readonly tasks = new Map<string, Happening[]>();
  private readonly plans = new Map<string, Plan>();
  private last = -1;

  /** Takes one event of the stream; false for one that was had already. */
  add(event: Event): boolean {
    if (event.offset <= this.last) return false;
    this.last = event.offset;
    const entry = event.entry;
    if (entry.form === "host.entry/1" && entry.kind === "sent") {
      const message = entry.message as { message: string; keys: Json; in: Json; out: Json };
      if (PLAN.has(message.message)) this.planned(event.offset, message, who(entry));
      else this.worked(String(message.keys.taskId), { offset: event.offset, kind: "message", what: message.message, who: who(entry), text: said(message.message, message.out), commit: commitOf(message.message, message.out), check: checkOf(message.message, message.out) });
    }
    if (entry.form === "host.turn/1") {
      const keys = entry.keys as Json;
      const kind = entry.kind === "parked" ? "parked" : "released";
      const text = kind === "parked" ? `${entry.error}: ${entry.why} (${entry.reason}, after ${entry.attempts} asks)` : "asked again";
      const happening: Happening = { offset: event.offset, kind, what: String(entry.role), who: String(entry.role), text };
      if (typeof keys.planId === "string") this.plans.get(keys.planId)?.happened.push(happening);
      else this.worked(String(keys.taskId), happening);
    }
    return true;
  }

  private worked(task: string, happening: Happening): void {
    this.tasks.set(task, [...(this.tasks.get(task) ?? []), happening]);
  }

  private planned(offset: number, message: { message: string; keys: Json; in: Json; out: Json }, by: string): void {
    const values = { ...message.keys, ...message.in, ...message.out };
    const id = String(values.planId);
    const happening: Happening = { offset, kind: "message", what: message.message, who: by, text: "" };
    if (message.message === "Ask") {
      happening.text = String(values.goal);
      this.plans.set(id, { id, project: String(values.projectId), goal: String(values.goal), asked: happening, proposals: [], happened: [happening] });
      return;
    }
    const plan = this.plans.get(id);
    if (plan === undefined) return;
    const proposal = plan.proposals.find((one) => one.task === values.taskId);
    if (message.message === "Propose") {
      happening.text = `${values.title}, about ${values.componentId}`;
      plan.proposals.push({ task: String(values.taskId), title: String(values.title), brief: String(values.brief), component: String(values.componentId) });
    } else if (message.message === "Accept" && proposal !== undefined) {
      happening.text = `${proposal.title}, by ${values.acceptedBy}`;
      proposal.answer = { accepted: true, by: String(values.acceptedBy), why: "" };
    } else if (message.message === "Decline" && proposal !== undefined) {
      happening.text = `${proposal.title}: ${values.why}`;
      proposal.answer = { accepted: false, by, why: String(values.why) };
    } else if (message.message === "Finish") {
      happening.text = String(values.summary);
      plan.finished = String(values.summary);
    }
    plan.happened.push(happening);
  }

  of(task: string): Happening[] {
    return this.tasks.get(task) ?? [];
  }

  /** The messages of a task's work, in the order of the log. */
  messages(task: string): Happening[] {
    return this.of(task).filter((one) => one.kind === "message");
  }

  /** The turn of a task that is parked now, with why, or undefined. */
  parked(task: string): Happening | undefined {
    return parkedIn(this.of(task));
  }

  /** The outcome of a task when it has ended: the workshop's last message
   * says it, Merged or one of the three that end a task as not done. */
  outcome(task: string): "done" | "not_done" | undefined {
    const last = this.messages(task).at(-1)?.what;
    if (last === "Merged") return "done";
    return last !== undefined && ENDED.has(last) ? "not_done" : undefined;
  }

  /** The commit of the last patch that the workshop sealed, as its message
   * gives it: what the reviewer reads and takes. */
  sealed(task: string): string | undefined {
    return this.messages(task).filter((one) => one.commit !== undefined).at(-1)?.commit;
  }

  /** What the project's check said of the last patch that the workshop sealed. */
  checked(task: string): string | undefined {
    return this.messages(task).filter((one) => one.commit !== undefined).at(-1)?.check;
  }

  /** The plans of a project, the last asked first. */
  plansOf(project: string): Plan[] {
    return [...this.plans.values()].filter((plan) => plan.project === project).reverse();
  }

  plan(id: string): Plan | undefined {
    return this.plans.get(id);
  }

  /** The planner's turn of a plan that is parked now, with why. */
  planParked(id: string): Happening | undefined {
    return parkedIn(this.plans.get(id)?.happened ?? []);
  }
}

function parkedIn(happened: Happening[]): Happening | undefined {
  const turns = happened.filter((one) => one.kind !== "message");
  const last = turns.at(-1);
  const after = happened.filter((one) => one.kind === "message").at(-1);
  return last?.kind === "parked" && (after === undefined || after.offset < last.offset) ? last : undefined;
}

function who(entry: Json): string {
  const envelope = (entry.envelope ?? {}) as Json;
  return typeof envelope.by === "string" ? `${entry.role} (${envelope.by})` : String(entry.role);
}

function said(message: string, out: Json): string {
  if (message === "Assign") return `of ${out.projectId}, by ${out.assignedBy}`;
  if (message === "Ready") return `the workspace is ready, on the branch ${out.workspace}`;
  if (message === "Unavailable") return `no workspace, and the task ends as not done: ${out.reason}`;
  if (message.startsWith("Sealed")) return `the patch is committed as ${short(out[`commit${message.slice(-1)}`])}; ${checkSaid(String(out[`check${message.slice(-1)}`]))}`;
  if (message.startsWith("Take")) return `taken: ${short(out.taken)}`;
  if (message === "Drop") return `sent back for the last time: ${out.fix3}`;
  if (message === "Merged") return `merged into the project's branch as ${short(out.merge)}: done`;
  if (message === "MergeFailed") return `not merged, and the task ends as not done: ${out.reason}`;
  if (message === "Dropped") return "the workspace has ended, and the task ends as not done";
  return Object.values(out).map(String).join("; ");
}

function commitOf(message: string, out: Json): string | undefined {
  return message.startsWith("Sealed") ? String(out[`commit${message.slice(-1)}`]) : undefined;
}

function checkOf(message: string, out: Json): string | undefined {
  return message.startsWith("Sealed") ? String(out[`check${message.slice(-1)}`]) : undefined;
}

/** What a sealed patch says of the project's check, in words. */
export function checkSaid(check: string): string {
  if (check === "passed") return "the project's check passed";
  if (check === "failed") return "the project's check failed";
  return "the project names no check";
}

function short(commit: unknown): string {
  return String(commit).slice(0, 12);
}
