// The patch of a task, for whoever takes part in it: the files that its
// branch changed and the difference, as git computes it, from Kindling's
// plugin of the workspaces.  It is read when the task's page opens and
// each time a message of the task is heard.  The plugin follows the log at
// its own pace, so a patch that was just reported may not be committed yet
// when the message is heard: "Read again" reads it once more.

import { LitElement, css, html, nothing, type PropertyValues, type TemplateResult } from "lit";
import { customElement, property, state } from "lit/decorators.js";

import { api, Refused, type Patch } from "./api";

@customElement("kindling-patch")
export class KindlingPatch extends LitElement {
  /** The task's id. */
  @property() task = "";
  /** How many messages of the task the page has heard: a change reads the patch again. */
  @property({ type: Number }) heard = 0;

  @state() private patch: Patch | null = null;
  @state() private said = "";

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
    .muted {
      color: var(--wa-color-text-quiet);
      font-size: var(--wa-font-size-s);
    }
  `;

  protected updated(changed: PropertyValues<this>): void {
    if (changed.has("task") || changed.has("heard")) void this.read();
  }

  private async read(): Promise<void> {
    try {
      this.patch = await api.patch(this.task);
      this.said = "";
    } catch (error) {
      this.patch = null;
      if (error instanceof Refused && error.status === 404) this.said = "No workspace: the task is not assigned, or its project has no repository.";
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
      <wa-button size="small" appearance="plain" @click=${() => this.read()}>Read again</wa-button>
    `;
  }
}

function kind(line: string): string {
  if (line.startsWith("+") && !line.startsWith("+++")) return "added";
  if (line.startsWith("-") && !line.startsWith("---")) return "removed";
  return "";
}
