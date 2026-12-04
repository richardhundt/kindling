// What happened to each task, from the stream of the log alone: each message
// that was sent, and each turn that was parked or released.  The log is
// read from its start at each load of the page, and the entries of each task
// are kept here.
// friction 012

import type { Json } from "./api";
import type { Event } from "./live";

export interface Happening {
  offset: number;
  kind: "message" | "parked" | "released";
  /** The message, or the role whose turn it is. */
  what: string;
  /** The role that sent it, and who when a person did. */
  who: string;
  text: string;
}

export class Story {
  private readonly tasks = new Map<string, Happening[]>();
  private last = -1;

  /** Takes one event of the stream; false for one that was had already. */
  add(event: Event): boolean {
    if (event.offset <= this.last) return false;
    this.last = event.offset;
    const happening = happeningOf(event);
    if (happening === undefined) return true;
    const [task, said] = happening;
    this.tasks.set(task, [...(this.tasks.get(task) ?? []), said]);
    return true;
  }

  of(task: string): Happening[] {
    return this.tasks.get(task) ?? [];
  }

  /** The messages of a task, in the order of the log. */
  messages(task: string): Happening[] {
    return this.of(task).filter((one) => one.kind === "message");
  }

  /** The turn of a task that is parked now, with why, or undefined. */
  parked(task: string): Happening | undefined {
    const turns = this.of(task).filter((one) => one.kind !== "message");
    const last = turns.at(-1);
    const after = this.messages(task).at(-1);
    return last?.kind === "parked" && (after === undefined || after.offset < last.offset) ? last : undefined;
  }

  /** The outcome of a task when it has ended. */
  outcome(task: string): "done" | "not_done" | undefined {
    const last = this.messages(task).at(-1);
    if (last === undefined || !(last.what.startsWith("Take") || last.what === "Drop")) return undefined;
    return last.what === "Drop" ? "not_done" : "done";
  }
}

function happeningOf(event: Event): [string, Happening] | undefined {
  const entry = event.entry;
  if (entry.form === "host.entry/1") {
    if (entry.kind !== "sent") return undefined;
    const message = entry.message as { message: string; keys: Json; out: Json };
    const envelope = (entry.envelope ?? {}) as Json;
    const who = typeof envelope.by === "string" ? `${entry.role} (${envelope.by})` : String(entry.role);
    return [String(message.keys.taskId), { offset: event.offset, kind: "message", what: message.message, who, text: said(message.message, message.out) }];
  }
  if (entry.form === "host.turn/1") {
    const keys = entry.keys as Json;
    const kind = entry.kind === "parked" ? "parked" : "released";
    const text = kind === "parked" ? `${entry.error}: ${entry.why} (${entry.reason}, after ${entry.attempts} asks)` : "asked again";
    return [String(keys.taskId), { offset: event.offset, kind, what: String(entry.role), who: String(entry.role), text }];
  }
  return undefined;
}

function said(message: string, out: Json): string {
  if (message === "Assign") return `by ${out.assignedBy}`;
  if (message.startsWith("Take")) return "taken: done";
  if (message === "Drop") return `sent back, the task ends as not done: ${out.fix3}`;
  return Object.values(out).map(String).join("; ");
}
