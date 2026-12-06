// Planning sessions view (Plan protocol).

import { LitElement, html, nothing, type TemplateResult } from "lit";
import { customElement, property, state } from "lit/decorators.js";

import { api, type Me, type Template, type Turn } from "./api";
import type { Makeup } from "./makeup";
import type { Plan, Proposal, Story } from "./story";

export const PLAN_LEAD = "Plan/lead";
export const PLANNER = "Plan/planner";

function valueOf(event: Event): string {
  return String((event.target as HTMLInputElement).value ?? "");
}

@customElement("kindling-plans")
export class KindlingPlans extends LitElement {
  @property({ attribute: false }) me: Me | null = null;
  @property() project = "";
  @property({ attribute: false }) story: Story | null = null;
  @property({ type: Number }) heard = 0;
  @property({ attribute: false }) makeup: Makeup | null = null;
  @property({ attribute: false }) turns: Turn[] = [];
  @property({ attribute: false }) opening: Template | null = null;

  @state() private chosen = "";
  @state() private goal = "";
  @state() private why = new Map<string, string>();
  @state() private said = "";

  protected createRenderRoot(): HTMLElement {
    return this;
  }

  private get leading(): boolean {
    return this.me !== null && (this.me.role === PLAN_LEAD || (this.me.role === "*" && this.me.roles.includes(PLAN_LEAD)));
  }

  private async act(what: () => Promise<unknown>): Promise<void> {
    this.said = "";
    try {
      await what();
    } catch (error) {
      this.said = error instanceof Error ? error.message : String(error);
    }
  }

  private ask(): Promise<void> {
    const opening = this.opening;
    if (opening === null) return Promise.resolve();
    const id = "PL-" + Date.now().toString(36);
    return this.act(async () => {
      await api.send(opening, { planId: id, projectId: this.project, goal: this.goal.trim() });
      this.goal = "";
      this.chosen = id;
    });
  }

  private template(plan: string, task: string, message: string): Template | undefined {
    const turn = this.turns.find((one) => one.keys.planId === plan);
    return turn?.templates.find((template) => template.message === message && template.keys.taskId === task);
  }

  private answer(template: Template, values: Record<string, string>): Promise<void> {
    return this.act(() => api.send(template, values));
  }

  render(): TemplateResult {
    const story = this.story;
    if (story === null) return html``;
    const plans = story.plansOf(this.project);
    const plan = story.plan(this.chosen) ?? plans[0];
    return html`
      <div class="wa-stack wa-gap-l">
        ${this.said ? html`<wa-callout variant="danger">${this.said}</wa-callout>` : nothing}
        <div class="workspace-split">
          <div class="wa-stack wa-gap-m">
            ${this.leading
              ? this.renderAsk()
              : html`<wa-callout variant="neutral">Switch to <strong>Plan/lead</strong> in the top bar to start a plan or accept proposals.</wa-callout>`}
            <div class="data-panel">
              ${plans.length === 0
                ? html`<div class="empty-state">No plans for this project yet.</div>`
                : html`<table class="data-table">
                    <thead>
                      <tr>
                        <th>Goal</th>
                        <th>Proposals</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      ${plans.map((one) => {
                        const pending = one.proposals.filter((p) => p.answer === undefined).length;
                        return html`<tr class="clickable" aria-selected=${one.id === plan?.id} @click=${() => (this.chosen = one.id)}>
                          <td>${one.goal}</td>
                          <td class="muted">${one.proposals.length} (${pending} pending)</td>
                          <td>
                            <wa-tag size="small" variant=${one.finished === undefined ? "warning" : "success"}>
                              ${one.finished === undefined ? "planning" : "finished"}
                            </wa-tag>
                          </td>
                        </tr>`;
                      })}
                    </tbody>
                  </table>`}
            </div>
          </div>
          <div>${plan === undefined ? html`<div class="inspector-card empty-state">Select a plan to review its proposals.</div>` : this.renderPlan(plan)}</div>
        </div>
      </div>
    `;
  }

  private renderAsk(): TemplateResult {
    return html`
      <form
        class="inspector-card wa-stack wa-gap-s"
        @submit=${(event: SubmitEvent) => {
          event.preventDefault();
          void this.ask();
        }}
      >
        <h3 class="section-heading">Start a plan</h3>
        <wa-textarea
          label="Goal"
          rows="2"
          placeholder="Describe what the project should do in one or two sentences."
          .value=${this.goal}
          @input=${(event: Event) => (this.goal = valueOf(event))}
        ></wa-textarea>
        <div class="wa-cluster">
          <wa-button type="submit" variant="brand" size="small" ?disabled=${this.goal.trim() === "" || this.opening === null || this.project === ""}>
            <wa-icon slot="start" name="paper-plane"></wa-icon>
            Request plan
          </wa-button>
        </div>
      </form>
    `;
  }

  private renderPlan(plan: Plan): TemplateResult {
    const parked = this.story?.planParked(plan.id);
    return html`
      <div class="inspector-card wa-stack wa-gap-m">
        <div class="wa-split wa-align-items-start">
          <div class="wa-stack wa-gap-2xs">
            <span class="mono muted">${plan.id}</span>
            <h3 class="section-heading">${plan.goal}</h3>
            <span class="muted">Requested by ${plan.asked.who}</span>
          </div>
          <wa-tag size="small" variant=${plan.finished === undefined ? "warning" : "success"}>
            ${plan.finished === undefined ? "planning" : "finished"}
          </wa-tag>
        </div>
        ${plan.finished ? html`<p class="muted">${plan.finished}</p>` : nothing}
        ${parked ? html`<wa-callout variant="danger">Planner turn parked: ${parked.text}.</wa-callout>` : nothing}
        <wa-divider></wa-divider>
        <div class="wa-stack wa-gap-s">
          <h4 class="section-heading">Proposals</h4>
          ${plan.proposals.length === 0 ? html`<p class="muted">Waiting for proposals…</p>` : plan.proposals.map((proposal) => this.renderProposal(plan, proposal))}
        </div>
        <wa-divider></wa-divider>
        <div class="wa-stack wa-gap-xs">
          <h4 class="section-heading">Planner trajectory</h4>
          <kindling-trajectory .role=${PLANNER} .keys=${{ planId: plan.id }}></kindling-trajectory>
        </div>
      </div>
    `;
  }

  private renderProposal(plan: Plan, proposal: Proposal): TemplateResult {
    const component = this.makeup?.component(proposal.component);
    const accept = this.leading ? this.template(plan.id, proposal.task, "Accept") : undefined;
    const decline = this.leading ? this.template(plan.id, proposal.task, "Decline") : undefined;
    const why = this.why.get(proposal.task) ?? "";
    return html`
      <div class="action-box wa-stack wa-gap-s">
        <div class="wa-split wa-align-items-center">
          <strong>${proposal.title}</strong>
          <span class="mono muted">${proposal.task}</span>
        </div>
        <p class="muted">${proposal.brief}</p>
        ${component === undefined
          ? html`<wa-callout variant="warning">Unknown component <span class="mono">${proposal.component}</span>. Accepting will set the bridge entry aside until the component is imported.</wa-callout>`
          : html`<span class="muted">Component: <strong>${component.name}</strong></span>`}
        ${proposal.answer === undefined
          ? accept !== undefined && decline !== undefined
            ? html`<div class="wa-stack wa-gap-xs">
                <wa-input size="small" label="Decline reason (optional for accept)" .value=${why} @input=${(event: Event) => (this.why = new Map([...this.why, [proposal.task, valueOf(event)]]))}></wa-input>
                <div class="wa-cluster wa-gap-xs">
                  <wa-button size="small" variant="success" @click=${() => this.answer(accept, { acceptedBy: this.me?.principal ?? "" })}>Accept</wa-button>
                  <wa-button size="small" variant="neutral" appearance="outlined" ?disabled=${why.trim() === ""} @click=${() => this.answer(decline, { why: why.trim() })}>Decline</wa-button>
                </div>
              </div>`
            : html`<span class="muted">Pending decision.</span>`
          : proposal.answer.accepted
            ? html`<wa-tag size="small" variant="success">Accepted by ${proposal.answer.by}</wa-tag>`
            : html`<wa-tag size="small" variant="neutral">Declined: ${proposal.answer.why}</wa-tag>`}
      </div>
    `;
  }
}
