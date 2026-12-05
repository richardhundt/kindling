// The operator's parts: each plugin of the deployment with its class and its
// state, what an inactive part waits for and what a failed part failed with,
// and each change as it comes on the stream of Kindling's own plugin
// (GET /parts, GET /parts/events).  The list is read once, and again at
// each change that the stream brings; no timer.

import { LitElement, css, html, nothing, type TemplateResult } from "lit";
import { customElement, state } from "lit/decorators.js";

import { API, api, type Change, type Part } from "./api";

const VARIANTS: Record<Part["state"], string> = {
  active: "success",
  inactive: "warning",
  loading: "neutral",
  unloading: "neutral",
  failed: "danger",
};

/** How many changes the page shows, the newest first. */
const SHOWN = 30;

@customElement("kindling-parts")
export class KindlingParts extends LitElement {
  @state() private parts: Part[] = [];
  @state() private changes: Change[] = [];
  @state() private said = "";
  /** Whether the stream of the changes is open. */
  @state() private following = false;

  private events?: EventSource;
  private reading = false;
  private again = false;

  static styles = css`
    :host {
      display: block;
    }
    table {
      width: 100%;
      border-collapse: collapse;
    }
    td,
    th {
      text-align: left;
      padding: var(--wa-space-3xs) var(--wa-space-xs);
      border-bottom: 1px solid var(--wa-color-surface-border);
      vertical-align: top;
    }
    ol {
      margin: 0;
      padding-left: 1.2rem;
      font-size: var(--wa-font-size-s);
    }
    .muted {
      color: var(--wa-color-text-quiet);
      font-size: var(--wa-font-size-s);
    }
    .failed {
      color: var(--wa-color-danger-on-quiet);
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    void this.follow();
  }

  disconnectedCallback(): void {
    this.events?.close();
    super.disconnectedCallback();
  }

  /** Read the list, and follow the changes from the one after it. */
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

  /** Read the list again.  A read that is asked for while one is under way
   * is made once when that one ends. */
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
      ${this.said ? html`<wa-callout variant="danger">${this.said}</wa-callout>` : nothing}
      ${failed.map(
        // friction 020: a part that was given up is mounted again only when its own entry changed.
        (part) => html`<wa-callout variant="danger">
          <strong>${part.id}</strong> failed: ${part.error?.error}: ${part.error?.why}. To have it mounted again, correct the deployment file, change the entry
          <code>${part.id}</code> too, and send the process SIGHUP.
        </wa-callout>`,
      )}
      <table>
        <thead>
          <tr>
            <th>Part</th>
            <th>Class</th>
            <th>State</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          ${this.parts.map(
            (part) => html`<tr>
              <td>${part.id}</td>
              <td class="muted">${part.kind}</td>
              <td><wa-tag size="small" variant=${VARIANTS[part.state]}>${part.state}</wa-tag></td>
              <td class="muted">${part.error ? html`<span class="failed">${part.error.error}: ${part.error.why}</span>` : part.waits.length > 0 ? `waits for ${part.waits.join(", ")}` : ""}</td>
            </tr>`,
          )}
        </tbody>
      </table>
      <h4>Changes ${this.following ? html`<span class="muted">as they come</span>` : nothing}</h4>
      ${this.following ? nothing : html`<p class="muted">The stream of the changes is closed. <wa-button size="small" @click=${() => this.follow()}>Follow again</wa-button></p>`}
      ${this.changes.length === 0
        ? html`<p class="muted">None since the page was opened.</p>`
        : html`<ol reversed>
            ${this.changes.map((change) => html`<li>${describe(change)}</li>`)}
          </ol>`}
    `;
  }
}

/** One change in words. */
function describe(change: Change): TemplateResult {
  const error = change.error ? html`: <span class="failed">${change.error.error}: ${change.error.why}</span>` : nothing;
  if (change.event === "removed") return html`<strong>${change.id}</strong> was removed`;
  if (change.event === "failed") return html`<strong>${change.id}</strong> failed, ${change.task ? "a task of it ended with an error" : "its mount raised"}${error}`;
  return html`<strong>${change.id}</strong> is ${change.state}${error}`;
}
