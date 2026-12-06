// Live deployment component monitor (GET /parts, GET /parts/events).

import { LitElement, html, nothing, type TemplateResult } from "lit";
import { customElement, state } from "lit/decorators.js";

import { API, api, type Change, type Part } from "./api";

const VARIANTS: Record<Part["state"], string> = {
  active: "success",
  inactive: "warning",
  loading: "neutral",
  unloading: "neutral",
  failed: "danger",
};

const SHOWN = 30;

@customElement("kindling-parts")
export class KindlingParts extends LitElement {
  @state() private parts: Part[] = [];
  @state() private changes: Change[] = [];
  @state() private said = "";
  @state() private following = false;

  private events?: EventSource;
  private reading = false;
  private again = false;

  protected createRenderRoot(): HTMLElement {
    return this;
  }

  connectedCallback(): void {
    super.connectedCallback();
    void this.follow();
  }

  disconnectedCallback(): void {
    this.events?.close();
    super.disconnectedCallback();
  }

  private async follow(): Promise<void> {
    this.events?.close();
    this.said = "";
    let at: number;
    try {
      const listed = await api.parts();
      this.parts = listed.parts;
      at = listed.at;
    } catch (error) {
      this.said = error instanceof Error ? error.message : String(error);
      return;
    }
    const events = new EventSource(`${API}/parts/events?from=${at}`, { withCredentials: true });
    events.onopen = () => (this.following = true);
    events.onmessage = (message: MessageEvent<string>) => this.heard(JSON.parse(message.data) as Change);
    events.onerror = () => {
      if (events.readyState === EventSource.CLOSED) this.following = false;
    };
    this.events = events;
  }

  private heard(change: Change): void {
    this.changes = [change, ...this.changes].slice(0, SHOWN);
    void this.read();
  }

  private async read(): Promise<void> {
    if (this.reading) {
      this.again = true;
      return;
    }
    this.reading = true;
    try {
      do {
        this.again = false;
        this.parts = (await api.parts()).parts;
      } while (this.again);
    } catch (error) {
      this.said = error instanceof Error ? error.message : String(error);
    } finally {
      this.reading = false;
    }
  }

  render(): TemplateResult {
    const failed = this.parts.filter((part) => part.state === "failed");
    return html`
      <div class="wa-stack wa-gap-m">
        ${this.said ? html`<wa-callout variant="danger">${this.said}</wa-callout>` : nothing}
        ${failed.map(
          (part) => html`<wa-callout variant="danger">
            <strong>${part.id}</strong> failed (${part.error?.error}: ${part.error?.why}). Update its entry in the deployment config and send SIGHUP to remount.
          </wa-callout>`,
        )}
        <div class="data-panel">
          <table class="data-table">
            <thead>
              <tr>
                <th>Plugin ID</th>
                <th>Class</th>
                <th>State</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody>
              ${this.parts.map(
                (part) => html`<tr>
                  <td class="mono">${part.id}</td>
                  <td class="muted mono">${part.kind}</td>
                  <td><wa-tag size="small" variant=${VARIANTS[part.state]}>${part.state}</wa-tag></td>
                  <td class="muted">${part.error ? html`<span class="text-danger">${part.error.error}: ${part.error.why}</span>` : part.waits.length > 0 ? `Waiting for ${part.waits.join(", ")}` : "—"}</td>
                </tr>`,
              )}
            </tbody>
          </table>
        </div>
        <div class="wa-stack wa-gap-xs">
          <div class="wa-split wa-align-items-center">
            <h3 class="section-heading">Lifecycle events</h3>
            ${this.following
              ? html`<wa-tag size="small" variant="success">Live</wa-tag>`
              : html`<wa-button size="small" appearance="outlined" @click=${() => this.follow()}>Reconnect</wa-button>`}
          </div>
          ${this.changes.length === 0
            ? html`<p class="muted">No lifecycle changes since page load.</p>`
            : html`<ol class="timeline-list">
                ${this.changes.map((change) => html`<li class="timeline-item">${describe(change)}</li>`)}
              </ol>`}
        </div>
      </div>
    `;
  }
}

function describe(change: Change): TemplateResult {
  const error = change.error ? html`: <span class="text-danger">${change.error.error}: ${change.error.why}</span>` : nothing;
  if (change.event === "removed") return html`<strong class="mono">${change.id}</strong> removed`;
  if (change.event === "failed") return html`<strong class="mono">${change.id}</strong> failed (${change.task ? "task error" : "mount error"})${error}`;
  return html`<strong class="mono">${change.id}</strong> → ${change.state}${error}`;
}
