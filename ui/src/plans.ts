// The plans of a project: the lead of Plan asks for a plan of a goal, sees
// each proposal of the planner as it arrives with its component by name,
// and accepts or declines it; whether the planner has finished, and what it
// did in each of its turns.  The plans are heard on the stream of the log
// (story.ts); what the lead may answer is her turn of the plan.

import { LitElement, css, html, nothing, type TemplateResult } from "lit";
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
  /** How many entries of the stream the page has heard: a change of it
   * draws the plans again. */
  @property({ type: Number }) heard = 0;
  @property({ attribute: false }) makeup: Makeup | null = null;
  /** The turns of the lead of Plan: one for each plan with a proposal
   * that she has not answered. */
  @property({ attribute: false }) turns: Turn[] = [];
  /** The template of Ask, for the lead of Plan. */
  @property({ attribute: false }) opening: Template | null = null;

  @state() private chosen = "";
  @state() private goal = "";
  @state() private why = new Map<string, string>();
  @state() private said = "";

  static styles = css`
    :host {
      display: block;
    }
    .columns {
      display: grid;
      grid-template-columns: minmax(0, 2fr) minmax(0, 3fr);
      gap: var(--wa-space-l);
      align-items: start;
    }
    .stack {
      display: flex;
      flex-direction: column;
      gap: var(--wa-space-s);
    }
    .row {
      display: flex;
      gap: var(--wa-space-s);
      align-items: end;
      flex-wrap: wrap;
    }
    ul.plans {
      list-style: none;
      padding: 0;
      margin: 0;
    }
    ul.plans li {
      padding: var(--wa-space-2xs) var(--wa-space-xs);
      border-bottom: 1px solid var(--wa-color-surface-border);
      cursor: pointer;
    }
    ul.plans li[aria-selected="true"] {
      background: var(--wa-color-brand-fill-quiet);
    }
    .muted {
      color: var(--wa-color-text-quiet);
      font-size: var(--wa-font-size-s);
    }
  `;

  private get leading(): boolean {
    return this.me?.role === PLAN_LEAD;
  }

  private async act(what: () => Promise<unknown>): Promise<void> {
    this.said = "";
    try {
      await what();
    } catch (error) {
      this.said = error instanceof Error ? error.message : String(error);
    }
  }

  /** Ask for a plan: the page mints the plan's key. */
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

  /** The template of Accept or Decline of one proposal, from the lead's
   * turn of the plan, by both keys. */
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
    const plan = story.plan(this.chosen);
    return html`
      ${this.said ? html`<wa-callout variant="danger">${this.said}</wa-callout>` : nothing}
      <div class="columns">
        <div class="stack">
          ${this.leading ? this.renderAsk() : html`<p class="muted">The lead of Plan asks for a plan, and answers its proposals: sign in as Plan/lead to do so.</p>`}
          <h2>Plans</h2>
          ${plans.length === 0
            ? html`<p class="muted">No plan of this project yet.</p>`
            : html`<ul class="plans">
                ${plans.map(
                  (one) => html`<li aria-selected=${one.id === this.chosen} @click=${() => (this.chosen = one.id)}>
                    ${one.goal}
                    <div class="muted">${one.proposals.length} proposed, ${one.proposals.filter((proposal) => proposal.answer === undefined).length} to answer, ${one.finished === undefined ? "the planner is at work" : "finished"}</div>
                  </li>`,
                )}
              </ul>`}
        </div>
        <div class="stack">${plan === undefined ? html`<p class="muted">Choose a plan to see its proposals.</p>` : this.renderPlan(plan)}</div>
      </div>
    `;
  }

  private renderAsk(): TemplateResult {
    return html`
      <form
        class="stack"
        @submit=${(event: SubmitEvent) => {
          event.preventDefault();
          void this.ask();
        }}
      >
        <h2>Ask for a plan</h2>
        <wa-textarea label="Goal" hint="One sentence of what the project should be able to do." .value=${this.goal} @input=${(event: Event) => (this.goal = valueOf(event))}></wa-textarea>
        <wa-button type="submit" variant="brand" ?disabled=${this.goal.trim() === "" || this.opening === null || this.project === ""}>Ask the planner</wa-button>
      </form>
    `;
  }

  private renderPlan(plan: Plan): TemplateResult {
    const parked = this.story?.planParked(plan.id);
    return html`
      <wa-card>
        <div class="stack">
          <h2>${plan.goal}</h2>
          <p class="muted">Asked by ${plan.asked.who}</p>
          ${plan.finished === undefined
            ? html`<wa-tag variant="warning">The planner is at work</wa-tag>`
            : html`<wa-tag variant="success">Finished</wa-tag>
                <p>${plan.finished}</p>`}
          ${parked ? html`<wa-callout variant="danger">The planner's turn is parked: ${parked.text}. The operator releases it.</wa-callout>` : nothing}
          <h3>Proposals</h3>
          ${plan.proposals.length === 0 ? html`<p class="muted">None yet.</p>` : plan.proposals.map((proposal) => this.renderProposal(plan, proposal))}
          <h3>What the planner did</h3>
          <kindling-trajectory .role=${PLANNER} .keys=${{ planId: plan.id }}></kindling-trajectory>
        </div>
      </wa-card>
    `;
  }

  private renderProposal(plan: Plan, proposal: Proposal): TemplateResult {
    const component = this.makeup?.component(proposal.component);
    const accept = this.leading ? this.template(plan.id, proposal.task, "Accept") : undefined;
    const decline = this.leading ? this.template(plan.id, proposal.task, "Decline") : undefined;
    const why = this.why.get(proposal.task) ?? "";
    return html`
      <wa-card>
        <div class="stack">
          <strong>${proposal.title}</strong>
          <span class="muted">${proposal.task}</span>
          <p>${proposal.brief}</p>
          ${component === undefined
            ? html`<wa-callout variant="warning">About ${proposal.component}, which is no component of this project. Accepted, it makes no task: the bridge sets the entry aside, and the operator sees why.</wa-callout>`
            : html`<span>About: ${component.name}</span>`}
          ${proposal.answer === undefined
            ? accept !== undefined && decline !== undefined
              ? html`<div class="row">
                  <wa-button variant="success" @click=${() => this.answer(accept, { acceptedBy: this.me?.principal ?? "" })}>Accept</wa-button>
                  <wa-input label="Why not" .value=${why} @input=${(event: Event) => (this.why = new Map([...this.why, [proposal.task, valueOf(event)]]))}></wa-input>
                  <wa-button variant="neutral" ?disabled=${why.trim() === ""} @click=${() => this.answer(decline, { why: why.trim() })}>Decline</wa-button>
                </div>`
              : html`<span class="muted">Not answered yet.</span>`
            : proposal.answer.accepted
              ? html`<wa-tag variant="success">Accepted by ${proposal.answer.by}</wa-tag>`
              : html`<wa-tag variant="neutral">Declined: ${proposal.answer.why}</wa-tag>`}
        </div>
      </wa-card>
    `;
  }
}
