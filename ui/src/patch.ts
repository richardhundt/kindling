// The patch of a task, for whoever takes part in it: the files that its
// branch changed and the difference, as git computes it, from Kindling's
// workshop, up to the commit of the last patch that the workshop sealed.
// That commit is in the workshop's message, so the patch is there when the
// message is heard.  It is read when the task's page opens and each time a
// message of the task is heard; "Read again" reads it once more.  Beside it,
// what the project's check said of that commit, which the workshop's
// message carries, and the check's output.

import { LitElement, css, html, nothing, type PropertyValues, type TemplateResult } from "lit";
import { customElement, property, state } from "lit/decorators.js";

import { api, Refused, type Checked, type Patch } from "./api";
import { checkSaid } from "./story";

@customElement("kindling-patch")
export class KindlingPatch extends LitElement {
  /** The task's id. */
  @property() task = "";
  /** The commit of the last sealed patch; with none, the branch's last commit. */
  @property() commit: string | undefined = undefined;
  /** What the project's check said of that commit: passed, failed or none. */
  @property() check: string | undefined = undefined;
  /** How many messages of the task the page has heard: a change reads the patch again. */
  @property({ type: Number }) heard = 0;

  @state() private patch: Patch | null = null;
  @state() private said = "";
  @state() private checked: Checked | null = null;
  @state() private checkRefused = "";

  static styles = css`
    :host {
      display: block;
    }
    pre {
      white-space: pre-wrap;
      word-break: break-word;
      font-size: var(--wa-font-size-xs);
      max-height: 32rem;
      overflow: auto;
      margin: var(--wa-space-2xs) 0;
    }
    .added {
      color: var(--wa-color-success-on-quiet);
    }
    .removed {
      color: var(--wa-color-danger-on-quiet);
    }
    .passed {
      color: var(--wa-color-success-on-quiet);
    }
    .failed {
      color: var(--wa-color-danger-on-quiet);
    }
    .muted {
      color: var(--wa-color-text-quiet);
      font-size: var(--wa-font-size-s);
    }
  `;

  protected updated(changed: PropertyValues<this>): void {
    if (changed.has("task") || changed.has("commit") || changed.has("heard")) void this.read();
    if (changed.has("task") || changed.has("commit") || changed.has("check")) void this.readCheck();
  }

  private async readCheck(): Promise<void> {
    this.checked = null;
    this.checkRefused = "";
    if (this.commit === undefined || (this.check !== "passed" && this.check !== "failed")) return;
    try {
      this.checked = await api.check(this.task, this.commit);
    } catch (error) {
      this.checkRefused = String(error);
    }
  }

  private async read(): Promise<void> {
    try {
      this.patch = await api.patch(this.task, this.commit);
      this.said = "";
    } catch (error) {
      this.patch = null;
      if (error instanceof Refused && error.status === 404) this.said = "No workspace: the task is not assigned, or the workshop could not make one.";
      else if (error instanceof Refused && error.status === 403) this.said = "Only the roles of Work that take part in the task read its patch.";
      else this.said = String(error);
    }
  }

  render(): TemplateResult {
    const patch = this.patch;
    return html`
      ${patch === null
        ? html`<p class="muted">${this.said}</p>`
        : html`
            <p class="muted">
              ${patch.files.length === 0 ? "Nothing changed yet" : `${patch.files.length} file${patch.files.length === 1 ? "" : "s"}: ${patch.files.join(", ")}`}, from
              <code>${patch.base.slice(0, 12)}</code> to <code>${patch.head.slice(0, 12)}</code>${patch.ended ? ", and the workspace has ended" : ""}.
            </p>
            ${patch.diff === "" ? nothing : html`<pre>${patch.diff.split("\n").map((line) => html`<span class=${kind(line)}>${line}</span>\n`)}</pre>`}
          `}
      ${this.renderCheck()}
      <wa-button size="small" appearance="plain" @click=${() => this.read()}>Read again</wa-button>
    `;
  }

  private renderCheck(): TemplateResult | typeof nothing {
    if (this.check === undefined) return nothing;
    const checked = this.checked;
    return html`
      <p class=${this.check}><strong>${checkSaid(this.check)}</strong>${checked === null ? "" : html`: <code>${checked.check}</code>`}</p>
      ${checked === null
        ? this.checkRefused === "" ? nothing : html`<p class="muted">The check's output is not there: ${this.checkRefused}</p>`
        : html`<details>
            <summary class="muted">What the check printed</summary>
            <pre>${checked.output}</pre>
          </details>`}
    `;
  }
}

function kind(line: string): string {
  if (line.startsWith("+") && !line.startsWith("+++")) return "added";
  if (line.startsWith("-") && !line.startsWith("---")) return "removed";
  return "";
}
