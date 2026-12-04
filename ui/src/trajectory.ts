// What an agent did in a turn: each run of the turn, with the tools that it
// called, what it asked and what came back, what it wrote, and how the run
// ended.  The runs are read from GET /trajectories, and then the stream of
// that turn is followed from the last event that the page has; a run that
// is open grows as the agent works.  No timer (docs/trajectory.md, "A page").

import { LitElement, css, html, nothing, type PropertyValues, type TemplateResult } from "lit";
import { customElement, property, state } from "lit/decorators.js";

import { API, api, type Json, type Kept, type Run } from "./api";

/** One thing that a run did, as the page shows it. */
interface Step {
  kind: "tool" | "text" | "thought" | "step" | "refused" | "end";
  title: string;
  body: string;
  failed?: boolean;
}

@customElement("kindling-trajectory")
export class KindlingTrajectory extends LitElement {
  /** The role whose turn it is, by the name of its protocol: `Work/worker`. */
  @property() role = "";
  /** The keys of the turn: the value of each entry key of the enactment. */
  @property({ attribute: false }) keys: Json = {};

  @state() private runs: Run[] = [];
  @state() private said = "";

  private events?: EventSource;
  private last = -1;
  /** The turn that is followed: the page gives the keys as a new object
   * each time it draws, and the same turn is not read again for that. */
  private followed = "";

  static styles = css`
    :host {
      display: block;
    }
    ol {
      margin: 0;
      padding-left: 1.2rem;
    }
    li {
      margin-bottom: var(--wa-space-2xs);
    }
    pre {
      white-space: pre-wrap;
      word-break: break-word;
      font-size: var(--wa-font-size-xs);
      margin: var(--wa-space-3xs) 0;
      max-height: 12rem;
      overflow: auto;
    }
    .muted {
      color: var(--wa-color-text-quiet);
      font-size: var(--wa-font-size-s);
    }
    .failed {
      color: var(--wa-color-danger-on-quiet);
    }
  `;

  protected updated(changed: PropertyValues<this>): void {
    if (changed.has("role") || changed.has("keys")) this.again();
  }

  connectedCallback(): void {
    super.connectedCallback();
    if (this.hasUpdated) this.again();
  }

  disconnectedCallback(): void {
    this.events?.close();
    this.followed = "";
    super.disconnectedCallback();
  }

  private again(): void {
    const turn = `${this.role} ${JSON.stringify(this.keys)}`;
    if (turn === this.followed) return;
    this.followed = turn;
    void this.follow();
  }

  /** The runs of the turn, then its stream from the last event that they
   * have: a place on the stream is where it starts, so that one is heard
   * twice and passed over. */
  private async follow(): Promise<void> {
    this.events?.close();
    this.runs = [];
    this.last = -1;
    if (this.role === "") return;
    try {
      this.runs = await api.trajectories(this.role, this.keys);
    } catch (error) {
      this.said = error instanceof Error ? error.message : String(error);
      return;
    }
    this.last = Math.max(-1, ...this.runs.flatMap((run) => run.events.map((kept) => kept.place)));
    const from = this.last < 0 ? "earliest" : String(this.last);
    const query = new URLSearchParams({ from, role: this.role, keys: JSON.stringify(this.keys) });
    this.events = new EventSource(`${API}/trajectories/events?${query}`, { withCredentials: true });
    this.events.onmessage = (message: MessageEvent<string>) => this.heard(JSON.parse(message.data) as Kept);
  }

  private heard(kept: Kept): void {
    if (kept.place <= this.last) return;
    this.last = kept.place;
    const runs = [...this.runs];
    const index = runs.findIndex((run) => run.run === kept.run);
    if (index < 0) {
      runs.push({ run: kept.run, turn: kept.turn, began: kept.at, ended: null, outcome: null, events: [kept] });
    } else {
      const run = runs[index];
      const ended = kept.event.type === "RUN_FINISHED" || kept.event.type === "RUN_ERROR" ? kept.at : run.ended;
      runs[index] = { ...run, ended, events: [...run.events, kept] };
    }
    this.runs = runs;
  }

  render(): TemplateResult {
    if (this.said !== "") return html`<p class="muted">${this.said}</p>`;
    if (this.runs.length === 0) return html`<p class="muted">No agent has worked on this turn.</p>`;
    return html`${this.runs.map((run, index) => this.renderRun(run, index + 1))}`;
  }

  private renderRun(run: Run, number: number): TemplateResult {
    const steps = stepsOf(run.events);
    return html`
      <wa-details ?open=${run.ended === null || number === this.runs.length} summary=${`Ask ${number}: ${run.ended === null ? "the agent is working" : ended(run.events)}`}>
        <ol>
          ${steps.map(
            (step) => html`<li class=${step.failed ? "failed" : ""}>
              <strong>${step.title}</strong>
              ${step.body !== "" ? html`<pre>${step.body}</pre>` : nothing}
            </li>`,
          )}
        </ol>
      </wa-details>
    `;
  }
}

/** How a run ended, from its last event. */
function ended(events: Kept[]): string {
  const last = events.at(-1)?.event;
  if (last?.type === "RUN_ERROR") return `failed: ${last.code}, ${last.message}`;
  const result = (last?.result ?? {}) as Json;
  if (typeof result.message === "string") return `sent ${result.message}`;
  if (result.refused !== undefined) return `refused by the engine`;
  return "ended";
}

/** The events of a run as steps: a text is three events and a tool call
 * four, each joined here by its id. */
function stepsOf(events: Kept[]): Step[] {
  const steps: Step[] = [];
  const texts = new Map<string, Step>();
  const calls = new Map<string, Step>();
  for (const { event } of events) {
    // A tool's result has a messageId of its own beside the id of its call.
    const id = String(event.toolCallId ?? event.messageId ?? "");
    switch (event.type) {
      case "STEP_STARTED":
        steps.push({ kind: "step", title: `The ${event.stepName} step`, body: "" });
        break;
      case "TEXT_MESSAGE_START": {
        const role = String(event.role);
        const step: Step = { kind: "text", title: role === "assistant" ? "The model wrote" : role === "user" ? "The model was asked" : "The model was told", body: "" };
        texts.set(id, step);
        if (role === "assistant") steps.push(step);
        break;
      }
      case "REASONING_MESSAGE_START": {
        const step: Step = { kind: "thought", title: "The model thought", body: "" };
        texts.set(id, step);
        steps.push(step);
        break;
      }
      case "TEXT_MESSAGE_CONTENT":
      case "REASONING_MESSAGE_CONTENT": {
        const step = texts.get(id);
        if (step !== undefined) step.body += String(event.delta);
        break;
      }
      case "TOOL_CALL_START": {
        const step: Step = { kind: "tool", title: `Called ${event.toolCallName}`, body: "" };
        calls.set(id, step);
        steps.push(step);
        break;
      }
      case "TOOL_CALL_ARGS": {
        const step = calls.get(id);
        if (step !== undefined) step.body += String(event.delta);
        break;
      }
      case "TOOL_CALL_RESULT": {
        const step = calls.get(id);
        if (step !== undefined) step.body += `\n→ ${String(event.content)}`;
        break;
      }
      case "CUSTOM":
        if (event.name === "refused") steps.push({ kind: "refused", title: "The engine did not take the answer", body: String((event.value as Json | undefined)?.why ?? ""), failed: true });
        break;
      case "RUN_FINISHED":
      case "RUN_ERROR":
        steps.push({ kind: "end", title: ended([{ event } as Kept]), body: "", failed: event.type === "RUN_ERROR" });
        break;
    }
  }
  return steps;
}
