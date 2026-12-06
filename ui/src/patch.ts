// Diff and verification check viewer for a task's sealed commit.

import { LitElement, html, nothing, type PropertyValues, type TemplateResult } from "lit";
import { customElement, property, state } from "lit/decorators.js";

import { api, Refused, type Checked, type Patch } from "./api";
import { checkSaid } from "./story";

@customElement("kindling-patch")
export class KindlingPatch extends LitElement {
  @property() task = "";
  @property() commit: string | undefined = undefined;
  @property() check: string | undefined = undefined;
  @property({ type: Number }) heard = 0;

  @state() private patch: Patch | null = null;
  @state() private said = "";
  @state() private checked: Checked | null = null;
  @state() private checkRefused = "";

  protected createRenderRoot(): HTMLElement {
    return this;
  }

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
      if (error instanceof Refused && error.status === 404) this.said = "No workspace exists for this task yet.";
      else if (error instanceof Refused && error.status === 403) this.said = "Switch to Work/lead or Work/reviewer to inspect diffs.";
      else this.said = String(error);
    }
  }

  render(): TemplateResult {
    const patch = this.patch;
    return html`
      <div class="wa-stack wa-gap-s">
        ${this.renderCheck()}
        ${patch === null
          ? html`<p class="muted">${this.said || "No diff available."}</p>`
          : html`
              <div class="wa-split wa-align-items-center">
                <div class="wa-cluster wa-gap-xs">
                  <span class="muted">
                    ${patch.files.length === 0 ? "No file changes" : `${patch.files.length} file${patch.files.length === 1 ? "" : "s"} changed`}
                  </span>
                  <span class="mono muted">${patch.base.slice(0, 10)}..${patch.head.slice(0, 10)}</span>
                  ${patch.ended ? html`<wa-tag size="small" variant="neutral">merged / closed</wa-tag>` : nothing}
                </div>
                <wa-button size="small" appearance="plain" @click=${() => this.read()}>
                  <wa-icon slot="start" name="rotate"></wa-icon>
                  Refresh
                </wa-button>
              </div>
              ${patch.files.length > 0
                ? html`<div class="wa-cluster wa-gap-2xs">
                    ${patch.files.map((file) => html`<wa-tag size="small" variant="neutral" class="mono">${file}</wa-tag>`)}
                  </div>`
                : nothing}
              ${patch.diff === ""
                ? nothing
                : html`<pre class="code-block">${patch.diff.split("\n").map((line) => html`<span class=${diffClass(line)}>${line}</span>\n`)}</pre>`}
            `}
      </div>
    `;
  }

  private renderCheck(): TemplateResult | typeof nothing {
    if (this.check === undefined) return nothing;
    const checked = this.checked;
    const variant = this.check === "passed" ? "success" : this.check === "failed" ? "danger" : "neutral";
    return html`
      <div class="wa-stack wa-gap-xs">
        <div class="wa-cluster wa-gap-xs wa-align-items-center">
          <wa-tag size="small" variant=${variant}>${checkSaid(this.check)}</wa-tag>
          ${checked !== null ? html`<span class="mono muted">${checked.check}</span>` : nothing}
        </div>
        ${checked === null
          ? this.checkRefused === ""
            ? nothing
            : html`<p class="muted">Check output unavailable: ${this.checkRefused}</p>`
          : html`<wa-details summary="Check output">
              <pre class="code-block">${checked.output}</pre>
            </wa-details>`}
      </div>
    `;
  }
}

function diffClass(line: string): string {
  if (line.startsWith("+") && !line.startsWith("+++")) return "diff-add";
  if (line.startsWith("-") && !line.startsWith("---")) return "diff-del";
  if (line.startsWith("@@")) return "diff-hunk";
  return "";
}
