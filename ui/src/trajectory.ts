// Live AG-UI agent trajectory viewer: formats tool calls, model responses, and
// engine decisions cleanly without raw JSON walls.

import { LitElement, html, nothing, type PropertyValues, type TemplateResult } from "lit";
import { customElement, property, state } from "lit/decorators.js";

import { API, api, type Json, type Kept, type Run } from "./api";

interface Step {
  kind: "tool" | "text" | "thought" | "step" | "refused" | "end";
  title: string;
  body: string;
  failed?: boolean;
}

@customElement("kindling-trajectory")
export class KindlingTrajectory extends LitElement {
  @property() role = "";
  @property({ attribute: false }) keys: Json = {};

  @state() private runs: Run[] = [];
  @state() private said = "";

  private events?: EventSource;
  private last = -1;
  private followed = "";

  protected createRenderRoot(): HTMLElement {
    return this;
  }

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

  private async follow(): Promise<void> {
    this.events?.close();
    this.runs = [];
    this.last = -1;
    this.said = "";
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
    if (this.runs.length === 0) return html`<p class="muted">No agent runs recorded for ${this.role}.</p>`;
    return html`<div class="wa-stack wa-gap-xs">${this.runs.map((run, index) => this.renderRun(run, index + 1))}</div>`;
  }

  private renderRun(run: Run, number: number): TemplateResult {
    const steps = stepsOf(run.events);
    const status = run.ended === null ? "running" : ended(run.events);
    const toolCount = steps.filter((s) => s.kind === "tool").length;
    const summary = `${this.role} · Run ${number} · ${status}${toolCount > 0 ? ` (${toolCount} tool calls)` : ""}`;
    return html`
      <wa-details ?open=${run.ended === null} summary=${summary}>
        <ol class="timeline-list">
          ${steps.map(
            (step) => html`<li class="timeline-item">
              <div class="wa-stack wa-gap-2xs">
                <div class="wa-cluster wa-gap-xs wa-align-items-center">
                  <wa-tag size="small" variant=${stepVariant(step)}>${step.kind}</wa-tag>
                  <strong>${step.title}</strong>
                </div>
                ${step.body !== "" ? html`<pre class="code-block">${formatBody(step.body)}</pre>` : nothing}
              </div>
            </li>`,
          )}
        </ol>
      </wa-details>
    `;
  }
}

function stepVariant(step: Step): string {
  if (step.failed) return "danger";
  if (step.kind === "tool") return "brand";
  if (step.kind === "end") return "success";
  if (step.kind === "thought") return "neutral";
  return "neutral";
}

function formatBody(raw: string): string {
  const trimmed = raw.trim();
  if ((trimmed.startsWith("{") && trimmed.endsWith("}")) || (trimmed.startsWith("[") && trimmed.endsWith("]"))) {
    try {
      return JSON.stringify(JSON.parse(trimmed), null, 2);
    } catch {
      return trimmed;
    }
  }
  return trimmed;
}

function ended(events: Kept[]): string {
  const last = events.at(-1)?.event;
  if (last?.type === "RUN_ERROR") return `failed (${last.code}: ${last.message})`;
  const result = (last?.result ?? {}) as Json;
  if (typeof result.message === "string") return `sent ${result.message}`;
  if (result.refused !== undefined) return "rejected by engine";
  return "finished";
}

function stepsOf(events: Kept[]): Step[] {
  const steps: Step[] = [];
  const texts = new Map<string, Step>();
  const calls = new Map<string, Step>();
  for (const { event } of events) {
    const id = String(event.toolCallId ?? event.messageId ?? "");
    switch (event.type) {
      case "STEP_STARTED":
        steps.push({ kind: "step", title: `Stage: ${event.stepName}`, body: "" });
        break;
      case "TEXT_MESSAGE_START": {
        const role = String(event.role);
        const step: Step = { kind: "text", title: role === "assistant" ? "Model response" : `Message (${role})`, body: "" };
        texts.set(id, step);
        if (role === "assistant") steps.push(step);
        break;
      }
      case "REASONING_MESSAGE_START": {
        const step: Step = { kind: "thought", title: "Reasoning", body: "" };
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
        const step: Step = { kind: "tool", title: String(event.toolCallName ?? "tool"), body: "" };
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
        if (step !== undefined) {
          const result = String(event.content ?? "");
          step.body += `\n\nResult:\n${result}`;
        }
        break;
      }
      case "CUSTOM":
        if (event.name === "refused") {
          steps.push({ kind: "refused", title: "Engine rejected transaction", body: String((event.value as Json | undefined)?.why ?? ""), failed: true });
        }
        break;
      case "RUN_FINISHED":
      case "RUN_ERROR":
        steps.push({ kind: "end", title: ended([{ event } as Kept]), body: "", failed: event.type === "RUN_ERROR" });
        break;
    }
  }
  return steps;
}
