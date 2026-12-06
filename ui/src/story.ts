// Protocol log timeline reconstructed from GET /events across Plan, Triage, and Work.

import type { Json } from "./api";
import type { Event } from "./live";

const PLAN = new Set(["Ask", "Propose", "Accept", "Decline", "Finish"]);
const TRIAGE = new Set(["Submit", "Classify", "Proceed", "Escalate", "Decide"]);
const INTEGRATE = new Set([
  "OpenBatch",
  "Landed",
  "Split",
  "Aborted",
  "NeedsResolve",
  "Resolved",
  "SealedResolution",
  "ApproveResolution",
  "RejectResolution",
  "LandedResolved",
  "LandFailed",
  "Rejected",
]);
const ENDED = new Set(["Unavailable", "MergeFailed", "Dropped"]);

export function passId(task: string, attempt: number): string {
  return `${task}.p${attempt}`;
}

export function parsePassId(given: unknown): { task: string; attempt: number } | undefined {
  if (typeof given !== "string") return undefined;
  const at = given.lastIndexOf(".p");
  if (at <= 0) return undefined;
  const task = given.slice(0, at);
  const raw = given.slice(at + 2);
  if (!/^[1-9][0-9]*$/.test(raw)) return undefined;
  return { task, attempt: Number(raw) };
}

export interface Happening {
  offset: number;
  protocol: "Work" | "Triage" | "Plan" | "Integrate";
  kind: "message" | "parked" | "released";
  what: string;
  who: string;
  text: string;
  passId?: string;
  batchId?: string;
  attempt?: number;
  outcome?: string;
  commit?: string;
  check?: string;
}

export interface Proposal {
  task: string;
  title: string;
  brief: string;
  component: string;
  answer?: { accepted: boolean; by: string; why: string };
}

export interface Plan {
  id: string;
  project: string;
  goal: string;
  asked: Happening;
  proposals: Proposal[];
  finished?: string;
  happened: Happening[];
}

export class Story {
  private readonly tasks = new Map<string, Happening[]>();
  private readonly plans = new Map<string, Plan>();
  private last = -1;

  add(event: Event): boolean {
    if (event.offset <= this.last) return false;
    this.last = event.offset;
    const entry = event.entry;
    if (entry.form === "host.entry/1" && entry.kind === "sent") {
      const message = entry.message as { message: string; keys: Json; in: Json; out: Json };
      if (PLAN.has(message.message)) {
        this.planned(event.offset, message, who(entry));
      } else if (TRIAGE.has(message.message)) {
        const task = String(message.keys.taskId ?? message.in.taskId ?? message.out.taskId ?? "");
        if (task) {
          this.recorded(task, {
            offset: event.offset,
            protocol: "Triage",
            kind: "message",
            what: message.message,
            who: who(entry),
            text: said(message.message, message.out),
          });
        }
      } else if (INTEGRATE.has(message.message)) {
        const batchId = String(message.keys.batchId ?? message.in.batchId ?? message.out.batchId ?? "");
        const conflictTask = String(message.in.conflictTask ?? message.out.conflictTask ?? "");
        const taskIdsRaw = String(message.in.taskIds ?? message.out.taskIds ?? "");
        const targets = conflictTask
          ? [conflictTask]
          : taskIdsRaw
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean);
        for (const task of targets) {
          this.recorded(task, {
            offset: event.offset,
            protocol: "Integrate",
            kind: "message",
            what: message.message,
            who: who(entry),
            text: `${batchId ? `[${batchId}] ` : ""}${said(message.message, message.out)}`,
            batchId: batchId || undefined,
            outcome: typeof message.out.outcome === "string" ? message.out.outcome : undefined,
          });
        }
      } else {
        const pass = typeof message.keys.passId === "string" ? message.keys.passId : undefined;
        const parsed = parsePassId(pass);
        const task = parsed?.task ?? String(message.in.taskId ?? message.out.taskId ?? message.keys.taskId ?? "");
        if (task) {
          this.recorded(task, {
            offset: event.offset,
            protocol: "Work",
            kind: "message",
            what: message.message,
            who: who(entry),
            text: said(message.message, message.out),
            passId: pass,
            attempt: parsed?.attempt,
            outcome: typeof message.out.outcome === "string" ? message.out.outcome : undefined,
            commit: commitOf(message.message, message.out),
            check: checkOf(message.message, message.out),
          });
        }
      }
    }
    if (entry.form === "host.turn/1") {
      const keys = entry.keys as Json;
      const kind = entry.kind === "parked" ? "parked" : "released";
      const text = kind === "parked" ? `${entry.error}: ${entry.why} (${entry.reason}, attempts=${entry.attempts})` : "released for retry";
      if (typeof keys.planId === "string") {
        this.plans.get(keys.planId)?.happened.push({ offset: event.offset, protocol: "Plan", kind, what: String(entry.role), who: String(entry.role), text });
      } else {
        const pass = typeof keys.passId === "string" ? keys.passId : undefined;
        const parsed = parsePassId(pass);
        const task = parsed?.task ?? String(keys.taskId ?? "");
        if (task) {
          this.recorded(task, {
            offset: event.offset,
            protocol: pass ? "Work" : "Triage",
            kind,
            what: String(entry.role),
            who: String(entry.role),
            text,
            passId: pass,
            attempt: parsed?.attempt,
          });
        }
      }
    }
    return true;
  }

  private recorded(task: string, happening: Happening): void {
    this.tasks.set(task, [...(this.tasks.get(task) ?? []), happening]);
  }

  private planned(offset: number, message: { message: string; keys: Json; in: Json; out: Json }, by: string): void {
    const values = { ...message.keys, ...message.in, ...message.out };
    const id = String(values.planId);
    const happening: Happening = { offset, protocol: "Plan", kind: "message", what: message.message, who: by, text: "" };
    if (message.message === "Ask") {
      happening.text = String(values.goal);
      this.plans.set(id, { id, project: String(values.projectId), goal: String(values.goal), asked: happening, proposals: [], happened: [happening] });
      return;
    }
    const plan = this.plans.get(id);
    if (plan === undefined) return;
    const proposal = plan.proposals.find((one) => one.task === values.taskId);
    if (message.message === "Propose") {
      happening.text = `${values.title} (${values.componentId})`;
      plan.proposals.push({ task: String(values.taskId), title: String(values.title), brief: String(values.brief), component: String(values.componentId) });
    } else if (message.message === "Accept" && proposal !== undefined) {
      happening.text = `${proposal.title} — accepted by ${values.acceptedBy}`;
      proposal.answer = { accepted: true, by: String(values.acceptedBy), why: "" };
    } else if (message.message === "Decline" && proposal !== undefined) {
      happening.text = `${proposal.title} — declined: ${values.why}`;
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

  workMessages(task: string): Happening[] {
    return this.of(task).filter((one) => one.kind === "message" && one.protocol === "Work");
  }

  integrateMessages(task: string): Happening[] {
    return this.of(task).filter((one) => one.kind === "message" && one.protocol === "Integrate");
  }

  batches(task: string): string[] {
    const seen: string[] = [];
    for (const one of this.of(task)) {
      if (one.batchId !== undefined && !seen.includes(one.batchId)) seen.push(one.batchId);
    }
    return seen;
  }

  messages(task: string): Happening[] {
    return this.of(task).filter((one) => one.kind === "message");
  }

  passes(task: string): string[] {
    const seen: string[] = [];
    for (const one of this.of(task)) {
      if (one.passId !== undefined && !seen.includes(one.passId)) seen.push(one.passId);
    }
    return seen;
  }

  parked(task: string): Happening | undefined {
    return parkedIn(this.of(task));
  }

  outcome(task: string): string | undefined {
    const relevant = this.of(task).filter((one) => one.kind === "message" && (one.protocol === "Work" || one.protocol === "Integrate"));
    const last = relevant.at(-1);
    if (last === undefined) return undefined;
    if (last.protocol === "Integrate") {
      if (last.what === "Landed" || last.what === "LandedResolved") return "done";
      if (last.what === "Rejected" || last.what === "Aborted" || last.what === "LandFailed") return "not_done";
      return undefined;
    }
    if (last.what === "Merged") return "done";
    if (ENDED.has(last.what)) return "not_done";
    if (last.what === "Returned") return last.outcome ?? "not_done";
    return undefined;
  }

  sealed(task: string): string | undefined {
    const last = this.workMessages(task)
      .filter((one) => one.commit !== undefined)
      .at(-1);
    return last?.commit;
  }

  checked(task: string): string | undefined {
    const last = this.workMessages(task)
      .filter((one) => one.check !== undefined)
      .at(-1);
    return last?.check;
  }

  plansOf(project: string): Plan[] {
    return [...this.plans.values()].filter((plan) => plan.project === project).reverse();
  }

  plan(id: string): Plan | undefined {
    return this.plans.get(id);
  }

  planParked(id: string): Happening | undefined {
    const plan = this.plans.get(id);
    return plan === undefined ? undefined : parkedIn(plan.happened);
  }
}

function parkedIn(happened: Happening[]): Happening | undefined {
  const last = happened.filter((one) => one.kind !== "message").at(-1);
  return last?.kind === "parked" ? last : undefined;
}

function who(entry: Json): string {
  const envelope = entry.envelope as Json | undefined;
  const by = typeof envelope?.by === "string" ? envelope.by : undefined;
  const role = String(entry.role);
  return by ? `${by} (${role})` : role;
}

function commitOf(message: string, out: Json): string | undefined {
  return message === "Sealed" && typeof out.commit === "string" ? out.commit : undefined;
}

function checkOf(message: string, out: Json): string | undefined {
  return message === "Sealed" && typeof out.check === "string" ? out.check : undefined;
}

export function checkSaid(check: string): string {
  if (check === "passed") return "Checks passed";
  if (check === "failed") return "Checks failed";
  return "No check configured";
}

function said(message: string, out: Json): string {
  if (message === "Submit") return `submitted by ${out.submittedBy}`;
  if (message === "Classify") {
    const conf = typeof out.confidence === "number" ? ` · confidence ${(out.confidence * 100).toFixed(0)}%` : "";
    return `${out.kind} / ${out.priority} / risk=${out.risk} / actionable=${out.actionable}${conf}`;
  }
  if (message === "Proceed") return `auto-approved (${out.policyReason})`;
  if (message === "Escalate") return `escalated (${out.policyReason})`;
  if (message === "Decide") return `${out.decision} by ${out.overrideBy}${out.overrideNote ? ` — ${out.overrideNote}` : ""}`;
  if (message === "Assign") return `pass ${out.attempt} assigned by ${out.assignedBy}`;
  if (message === "Ready") return `branch ${out.workspace}`;
  if (message === "Unavailable") return String(out.reason);
  if (message === "Patch") {
    const summary = String(out.patch ?? "");
    return summary.length > 220 ? summary.slice(0, 220) + "…" : summary;
  }
  if (message === "Sealed") return `commit ${String(out.commit).slice(0, 12)} · ${checkSaid(String(out.check))}`;
  if (message === "Return") return String(out.fix);
  if (message === "Returned") return out.outcome === "fixes" ? "returned for next pass" : "pass budget exhausted";
  if (message === "Take") return `approved commit ${String(out.taken).slice(0, 12)}`;
  if (message === "Drop") return String(out.dropReason);
  if (message === "Dropped") return "dropped";
  if (message === "Merged") return `merged ${String(out.merge).slice(0, 12)}`;
  if (message === "MergeFailed") return String(out.reason);
  if (message === "OpenBatch") return `batch opened (${out.taskIds}) on ${out.targetBranch}@${String(out.baseSha).slice(0, 10)}`;
  if (message === "Landed" || message === "LandedResolved") return `landed ${String(out.mergeSha).slice(0, 12)}`;
  if (message === "Split") return `split into [${out.splitLeft}] and [${out.splitRight}]`;
  if (message === "Aborted") return String(out.abortReason);
  if (message === "NeedsResolve") return `conflict in ${out.conflictFiles || "check"}: ${String(out.conflictReason).slice(0, 140)}`;
  if (message === "Resolved") return String(out.resolutionSummary).slice(0, 180);
  if (message === "SealedResolution") return `commit ${String(out.resolvedCommit).slice(0, 12)} · ${checkSaid(String(out.resolvedCheck))}`;
  if (message === "ApproveResolution") return `approved ${String(out.takenCommit).slice(0, 12)}`;
  if (message === "RejectResolution") return String(out.dropReason);
  if (message === "LandFailed") return String(out.landError);
  if (message === "Rejected") return "resolution rejected";
  return Object.entries(out)
    .map(([name, value]) => `${name}=${value}`)
    .join(", ");
}
