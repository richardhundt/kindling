// Kindling's page: sign in, a board of a project's tasks, a project's plans,
// a project's makeup, a task's page with every message of it, what the
// worker's agent did, and what its reader may do now, and the operator's view.  Everything is read from and sent to Tinderbox's HTTP
// surface; what happens is heard on the stream of the log.

import { LitElement, css, html, nothing, type TemplateResult } from "lit";
import { customElement, state } from "lit/decorators.js";

import { api, Refused, routeGone, type Consumer, type Entity, type Me, type Parked, type Template, type Turn } from "./api";
import { Board, type State, type Task } from "./board";
import { Live, type Event as Heard } from "./live";
import { Makeup, sections, type Component, type Document, type Section } from "./makeup";
import { PLAN_LEAD } from "./plans";
import { Story, parsePassId, passId } from "./story";
import "./parts";
import "./patch";
import "./plans";
import "./trajectory";

const LEAD = "Work/lead";
const TRIAGE_LEAD = "Triage/lead";
const REVIEWER = "Work/reviewer";
const OPERATOR = "operator";
const WORKER = "Work/worker";

/** The roles shown on the sign-in form for multi-role principals. */
const ROLES = [LEAD, PLAN_LEAD, TRIAGE_LEAD, REVIEWER, OPERATOR];

const TAGS: Record<State, string> = {
  blocked: "neutral",
  ready: "brand",
  "with the workshop": "warning",
  "with the worker": "warning",
  parked: "danger",
  "in review": "warning",
  fixes: "warning",
  done: "success",
  "not done": "danger",
};

function valueOf(event: Event): string {
  return String((event.target as HTMLInputElement).value ?? "");
}

@customElement("kindling-app")
export class KindlingApp extends LitElement {
  @state() me: Me | null = null;
  @state() projects: Entity[] = [];
  @state() project = "";
  @state() board: Board | null = null;
  @state() makeup: Makeup | null = null;
  @state() view: "board" | "plans" | "makeup" = "board";
  /** How many entries of the stream the page has heard: a change of it
   * draws the page again. */
  @state() heard = 0;
  /** The sections of each document that was opened. */
  @state() read = new Map<string, Section[]>();
  @state() chosen = "";
  @state() turns: Turn[] = [];
  /** The template that begins an enactment: Assign for the lead of Work,
   * Ask for the lead of Plan. */
  @state() opening: Template | null = null;
  @state() parked: Parked[] = [];
  @state() consumers: Consumer[] = [];
  @state() said = "";
  /** Whether the stream of the log is open, as far as the page knows. */
  @state() following = true;
  /** Whether the routes of the runtime were gone at the last read: the
   * runtime is failed or being mounted again. */
  @state() runtimeAway = false;
  @state() draft = { fix: "", project: "", after: "" };

  private live?: Live;
  private story = new Story();
  private reading = false;
  private again = false;

  static styles = css`
    :host {
      display: block;
      max-width: 72rem;
      margin: 0 auto;
      padding: var(--wa-space-l);
      font-family: var(--wa-font-family-body);
    }
    header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: var(--wa-space-m);
    }
    .columns {
      display: grid;
      grid-template-columns: minmax(0, 3fr) minmax(0, 2fr);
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
    table {
      width: 100%;
      border-collapse: collapse;
    }
    td,
    th {
      text-align: left;
      padding: var(--wa-space-2xs) var(--wa-space-xs);
      border-bottom: 1px solid var(--wa-color-surface-border);
      vertical-align: top;
    }
    tr.task {
      cursor: pointer;
    }
    tr.task[aria-selected="true"] {
      background: var(--wa-color-brand-fill-quiet);
    }
    ol.history {
      margin: 0;
      padding-left: 1.2rem;
    }
    ol.history li {
      margin-bottom: var(--wa-space-xs);
    }
    .component {
      margin-bottom: var(--wa-space-m);
    }
    .component h3 {
      margin: 0;
    }
    pre.section {
      white-space: pre-wrap;
      font-family: var(--wa-font-family-body);
      font-size: var(--wa-font-size-s);
      margin: 0 0 var(--wa-space-s) 0;
    }
    .muted {
      color: var(--wa-color-text-quiet);
      font-size: var(--wa-font-size-s);
    }
    form.signin {
      max-width: 24rem;
      margin: 4rem auto;
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    void this.begin();
  }

  disconnectedCallback(): void {
    this.live?.stop();
    super.disconnectedCallback();
  }

  private async begin(): Promise<void> {
    try {
      this.me = await api.me();
    } catch (error) {
      if (error instanceof Refused && error.status === 401) return;
      this.fail(error);
      return;
    }
    await this.signedIn();
  }

  private async signedIn(): Promise<void> {
    this.live?.stop();
    this.story = new Story();
    this.live = new Live(
      (event) => this.hear(event),
      () => {
        this.following = false;
        void this.readAll();
      },
    );
    this.follow();
    await this.readAll();
  }

  /** Open the stream of the log, again after the browser gave it up. */
  // friction 022
  private follow(): void {
    this.following = true;
    this.live?.start();
    void this.readAll();
  }

  /** An entry of the stream: it is part of what happened to its task now,
   * and what the page read of the knowledge base and of the turns may have
   * changed with it. */
  private hear(event: Heard): void {
    if (!this.story.add(event)) return;
    this.heard += 1;
    void this.readAll();
  }

  /** Read everything that the page shows again.  A read that is asked for
   * while one is under way is made once when that one ends. */
  private async readAll(): Promise<void> {
    if (this.me === null) return;
    if (this.reading) {
      this.again = true;
      return;
    }
    this.reading = true;
    try {
      do {
        this.again = false;
        await this.readOnce(this.me.role);
      } while (this.again);
    } catch (error) {
      this.fail(error);
    } finally {
      this.reading = false;
    }
  }

  private async readOnce(role: string): Promise<void> {
    this.projects = await api.entities("Project", { order: "name.asc", limit: "100" });
    if (this.project === "" && this.projects.length > 0) this.project = this.projects[0].id;
    if (this.project !== "" && this.makeup?.project !== this.project) this.makeup = await Makeup.read(this.project);
    this.board = this.project === "" ? null : await Board.read(this.project);
    try {
      if (role === LEAD || role === REVIEWER || role === PLAN_LEAD) this.turns = await api.turns();
      if (role === LEAD || role === PLAN_LEAD) this.opening = (await api.opening()).templates[0] ?? null;
      if (role === OPERATOR) [this.parked, this.consumers] = await Promise.all([api.parked(), api.consumers()]);
      this.runtimeAway = false;
    } catch (error) {
      // friction 019: while the runtime is failed, its routes are not there, and the board still is.
      if (!routeGone(error)) throw error;
      this.runtimeAway = true;
      this.turns = [];
      this.opening = null;
    }
  }

  /** The sections of a document, read when it is first opened. */
  private async open(event: Event, document: Document): Promise<void> {
    if (event.target !== event.currentTarget || this.read.has(document.id)) return;
    try {
      this.read = new Map([...this.read, [document.id, await sections(document.id)]]);
    } catch (error) {
      this.fail(error);
    }
  }

  private fail(error: unknown): void {
    this.said = error instanceof Error ? error.message : String(error);
  }

  private async act(what: () => Promise<unknown>): Promise<void> {
    this.said = "";
    try {
      await what();
    } catch (error) {
      this.fail(error);
    }
    await this.readAll();
  }

  // -- signing in and out -----------------------------------------------------------

  private async signIn(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const form = new FormData(event.target as HTMLFormElement);
    this.said = "";
    try {
      this.me = await api.signIn(String(form.get("name")), String(form.get("key")).trim(), String(form.get("role") ?? ""));
    } catch (error) {
      this.fail(error);
      return;
    }
    await this.signedIn();
  }

  private async switchRole(role: string): Promise<void> {
    if (this.me === null || this.me.role === role) return;
    this.said = "";
    try {
      this.me = await api.switchRole(role);
    } catch (error) {
      this.fail(error);
      return;
    }
    this.turns = [];
    this.opening = null;
    this.parked = [];
    this.consumers = [];
    await this.signedIn();
  }

  private async signOut(): Promise<void> {
    this.live?.stop();
    await api.signOut().catch((error) => this.fail(error));
    this.me = null;
    this.board = null;
    this.makeup = null;
    this.project = "";
    this.chosen = "";
  }

  // -- the lead's actions -----------------------------------------------------------

  private addProject(): Promise<void> {
    const name = this.draft.project.trim();
    const id = "P-" + Date.now().toString(36);
    return this.act(async () => {
      await api.put("Project", id, { project_id: id, name });
      this.project = id;
      this.draft = { ...this.draft, project: "" };
    });
  }

  /** A task is made from the lead's Accept of a plan; which task depends
   * on which she links herself. */
  private dependOn(task: Task, other: string): Promise<void> {
    return this.act(async () => {
      await api.link({ type: "depends_on", source: { type: "Task", id: task.id }, target: { type: "Task", id: other } });
      this.draft = { ...this.draft, after: "" };
    });
  }

  /** The assignment goes to the workshop, with the task's project, as pass 1. */
  private assign(board: Board, task: Task): Promise<void> {
    const opening = this.opening;
    if (opening === null) return Promise.resolve();
    return this.act(() =>
      api.send(opening, {
        passId: passId(task.id, 1),
        taskId: task.id,
        projectId: board.project,
        title: task.title,
        brief: task.brief,
        assignedBy: this.me?.principal ?? "",
        attempt: 1,
        priorCommit: "",
        priorFix: "",
      }),
    );
  }

  // -- the reviewer's actions -------------------------------------------------------

  /** A take names the commit that it takes, as the workshop sealed it: the
   * page copies it from the template, and nobody types it.  Return supplies
   * `fix`, and Drop supplies `dropReason`. */
  private review(template: Template): Promise<void> {
    const values: Record<string, string> = {};
    for (const name of template.supply) {
      if (name === "taken") values[name] = String(template.in.commit);
      else values[name] = this.draft.fix.trim();
    }
    return this.act(async () => {
      await api.send(template, values);
      this.draft = { ...this.draft, fix: "" };
    });
  }

  // -- the operator's actions -------------------------------------------------------

  private release(turn: Parked): Promise<void> {
    return this.act(() => api.release(turn.role, turn.keys));
  }

  private retry(name: string): Promise<void> {
    return this.act(() => api.retry(name));
  }

  // -- what is shown ----------------------------------------------------------------

  render(): TemplateResult {
    if (this.me === null) return this.renderSignIn();
    const board = this.board;
    const task = board?.task(this.chosen);
    const makeup = this.makeup;
    return html`
      <header>
        <h1>Kindling</h1>
        <div class="row">
          <span>${this.me.principal} <span class="muted">as ${this.me.role}</span></span>
          ${this.me.roles.length > 1
            ? html`<div class="row">
                ${this.me.roles.map(
                  (role) => html`<wa-button
                    size="small"
                    appearance=${role === this.me?.role ? "accent" : "outlined"}
                    ?disabled=${role === this.me?.role}
                    @click=${() => this.switchRole(role)}
                    >${role}</wa-button
                  >`,
                )}
              </div>`
            : nothing}
          <wa-button size="small" appearance="outlined" @click=${() => this.signOut()}>Sign out</wa-button>
        </div>
      </header>
      ${this.said ? html`<wa-callout variant="danger">${this.said}</wa-callout>` : nothing}
      ${this.runtimeAway
        ? html`<wa-callout variant="warning">The runtime of the protocols is not there now: no turn can be read or sent, and what was assigned waits. The board is as the knowledge base has it.</wa-callout>`
        : nothing}
      ${this.following
        ? nothing
        : html`<wa-callout variant="warning"
            >The stream of the log has stopped, so the page does not follow what happens. <wa-button size="small" @click=${() => this.follow()}>Follow again</wa-button></wa-callout
          >`}
      ${this.renderProjects()}
      ${this.me.role === OPERATOR ? this.renderOperator() : nothing}
      <div class="row">
        <wa-button size="small" appearance=${this.view === "board" ? "accent" : "outlined"} @click=${() => (this.view = "board")}>Board</wa-button>
        <wa-button size="small" appearance=${this.view === "plans" ? "accent" : "outlined"} @click=${() => (this.view = "plans")}>Plans</wa-button>
        <wa-button size="small" appearance=${this.view === "makeup" ? "accent" : "outlined"} @click=${() => (this.view = "makeup")}>What the project is made of</wa-button>
      </div>
      ${this.view === "makeup"
        ? this.renderMakeup(makeup)
        : this.view === "plans"
          ? html`<kindling-plans
              .me=${this.me}
              .project=${this.project}
              .story=${this.story}
              .heard=${this.heard}
              .makeup=${makeup}
              .turns=${this.me.role === PLAN_LEAD ? this.turns : []}
              .opening=${this.me.role === PLAN_LEAD ? this.opening : null}
            ></kindling-plans>`
          : html`<div class="columns">
              <div class="stack">${board ? this.renderBoard(board, makeup) : html`<p class="muted">No project yet.</p>`}</div>
              <div class="stack">${board && task ? this.renderTask(board, task, makeup) : this.renderWaiting()}</div>
            </div>`}
    `;
  }

  private renderSignIn(): TemplateResult {
    return html`
      <form class="signin stack" @submit=${(event: SubmitEvent) => this.signIn(event)}>
        <h1>Kindling</h1>
        <wa-input name="name" label="Name" required autocomplete="username"></wa-input>
        <wa-input name="key" label="Key" type="password" required autocomplete="current-password" hint="The key that setup.sh wrote to .data/keys/"></wa-input>
        <wa-select name="role" label="As" value="" hint="Who has one role signs in to it. The lead signs in to Work/lead to assign, and to Plan/lead to plan.">
          <wa-option value="">My one role</wa-option>
          ${ROLES.map((role) => html`<wa-option value=${role}>${role}</wa-option>`)}
        </wa-select>
        <wa-button type="submit" variant="brand">Sign in</wa-button>
        ${this.said ? html`<wa-callout variant="danger">${this.said}</wa-callout>` : nothing}
      </form>
    `;
  }

  private renderProjects(): TemplateResult {
    return html`
      <div class="row">
        <wa-select
          label="Project"
          .value=${this.project}
          @change=${(event: Event) => {
            this.project = valueOf(event);
            this.chosen = "";
            void this.readAll();
          }}
        >
          ${this.projects.map((project) => html`<wa-option value=${project.id}>${project.properties.name}</wa-option>`)}
        </wa-select>
        ${this.me?.role === LEAD
          ? html`
              <wa-input label="New project" .value=${this.draft.project} @input=${(event: Event) => (this.draft = { ...this.draft, project: valueOf(event) })}></wa-input>
              <wa-button ?disabled=${this.draft.project.trim() === ""} @click=${() => this.addProject()}>Add project</wa-button>
            `
          : nothing}
      </div>
    `;
  }

  private renderBoard(board: Board, makeup: Makeup | null): TemplateResult {
    return html`
      <h2>Board</h2>
      <table>
        <thead>
          <tr>
            <th>Task</th>
            <th>About</th>
            <th>State</th>
            <th>Depends on</th>
          </tr>
        </thead>
        <tbody>
          ${board.tasks.map((task) => {
            const state = board.state(task, this.story);
            return html`
              <tr class="task" aria-selected=${task.id === this.chosen} @click=${() => (this.chosen = task.id)}>
                <td>${task.title}</td>
                <td class="muted">${this.componentName(task, makeup)}</td>
                <td><wa-tag size="small" variant=${TAGS[state]}>${state}</wa-tag></td>
                <td class="muted">${task.after.map((id) => board.task(id)?.title ?? id).join(", ")}</td>
              </tr>
            `;
          })}
        </tbody>
      </table>
    `;
  }

  private componentName(task: Task, makeup: Makeup | null): string {
    if (task.about === undefined) return "";
    return makeup?.component(task.about)?.name ?? task.about;
  }

  private renderTask(board: Board, task: Task, makeup: Makeup | null): TemplateResult {
    const state = board.state(task, this.story);
    const happened = this.story.of(task.id);
    const parked = this.story.parked(task.id);
    return html`
      <wa-card>
        <div class="stack">
          <h2>${task.title}</h2>
          <wa-tag variant=${TAGS[state]}>${state}</wa-tag>
          <p>${task.brief}</p>
          <p class="muted">About: ${task.about === undefined ? "no component" : this.componentName(task, makeup)}</p>
          ${parked
            ? html`<wa-callout variant="danger">The turn of ${parked.what} is parked: ${parked.text}. ${this.me?.role === OPERATOR ? "Release it when what was wrong is mended." : "The operator releases it."}</wa-callout>`
            : nothing}
          <h3>What happened</h3>
          ${happened.length === 0
            ? html`<p class="muted">Nothing yet.</p>`
            : html`<ol class="history">
                ${happened.map(
                  (step) =>
                    html`<li>
                      ${step.attempt !== undefined ? html`<span class="muted">[p${step.attempt}]</span> ` : nothing}<strong>${step.kind === "message" ? step.what : step.kind}</strong>
                      <span class="muted">${step.who}</span>: ${step.text}
                    </li>`,
                )}
              </ol>`}
          ${this.me?.role === LEAD || this.me?.role === REVIEWER
            ? html`<h3>The patch</h3>
                <kindling-patch .task=${task.id} .commit=${this.story.sealed(task.id)} .check=${this.story.checked(task.id)} .heard=${this.story.messages(task.id).length}></kindling-patch>`
            : nothing}
          <h3>What the worker's agent did</h3>
          ${this.renderTrajectories(task.id)}
          <h3>What you may do now</h3>
          ${this.renderActions(board, task)}
          <wa-button size="small" appearance="plain" @click=${() => (this.chosen = "")}>Back to what waits</wa-button>
        </div>
      </wa-card>
    `;
  }

  private renderActions(board: Board, task: Task): TemplateResult {
    const role = this.me?.role;
    if (role === LEAD) {
      const state = board.state(task, this.story);
      const others = board.tasks.filter((other) => other.id !== task.id && !task.after.includes(other.id));
      const depend = html`<div class="row">
        <wa-select label="Depends on" .value=${this.draft.after} @change=${(event: Event) => (this.draft = { ...this.draft, after: valueOf(event) })}>
          ${others.map((other) => html`<wa-option value=${other.id}>${other.title}</wa-option>`)}
        </wa-select>
        <wa-button ?disabled=${this.draft.after === ""} @click=${() => this.dependOn(task, this.draft.after)}>Add</wa-button>
      </div>`;
      if (state === "ready" && this.opening !== null) {
        return html`<wa-button variant="brand" @click=${() => this.assign(board, task)}>Assign</wa-button> ${depend}`;
      }
      return html`<p class="muted">Nothing: ${state === "blocked" ? "a task that it depends on is open" : "the task is not open to assign"}.</p>
        ${unassigned(state) ? depend : nothing}`;
    }
    if (role === OPERATOR) {
      const parked = this.parked.find((turn) => parsePassId(turn.keys.passId)?.task === task.id);
      if (parked !== undefined) return html`<wa-button @click=${() => this.release(parked)}>Release the parked turn</wa-button>`;
    }
    const turn = this.turns.find((one) => parsePassId(one.keys.passId)?.task === task.id);
    if (role !== REVIEWER || turn === undefined) return html`<p class="muted">Nothing.</p>`;
    const take = turn.templates.find((template) => template.message === "Take");
    const ret = turn.templates.find((template) => template.message === "Return");
    const drop = turn.templates.find((template) => template.message === "Drop");
    return html`
      <div class="stack">
        ${take ? html`<wa-button variant="success" @click=${() => this.review(take)}>Take the patch, ${String(take.in.commit).slice(0, 12)}</wa-button>` : nothing}
        ${ret || drop
          ? html`
              <wa-textarea label="What to fix or why to drop" .value=${this.draft.fix} @input=${(event: Event) => (this.draft = { ...this.draft, fix: valueOf(event) })}></wa-textarea>
              <div class="row">
                ${ret ? html`<wa-button variant="neutral" ?disabled=${this.draft.fix.trim() === ""} @click=${() => this.review(ret)}>Send back</wa-button>` : nothing}
                ${drop ? html`<wa-button variant="danger" ?disabled=${this.draft.fix.trim() === ""} @click=${() => this.review(drop)}>Drop: end as not done</wa-button>` : nothing}
              </div>
            `
          : nothing}
      </div>
    `;
  }

  private renderTrajectories(task: string): TemplateResult {
    const passes = this.story.passes(task);
    if (passes.length <= 1) {
      return html`<kindling-trajectory .role=${WORKER} .keys=${{ passId: passes[0] ?? passId(task, 1) }}></kindling-trajectory>`;
    }
    return html`${passes.map((id) => {
      const attempt = parsePassId(id)?.attempt;
      return html`<div class="stack">
        <span class="muted">Pass ${attempt ?? id}</span>
        <kindling-trajectory .role=${WORKER} .keys=${{ passId: id }}></kindling-trajectory>
      </div>`;
    })}`;
  }

  private renderWaiting(): TemplateResult {
    if (this.me?.role !== REVIEWER) return html`<p class="muted">Choose a task to see what happened to it.</p>`;
    return html`
      <h2>Waiting for you</h2>
      ${this.turns.length === 0
        ? html`<p class="muted">Nothing waits for a review.</p>`
        : html`<ul>
            ${this.turns.map((turn) => {
              const parsed = parsePassId(turn.keys.passId);
              const id = parsed?.task ?? String(turn.keys.passId);
              return html`<li>
                <a href="#" @click=${(event: Event) => (event.preventDefault(), (this.chosen = id))}>${this.board?.task(id)?.title ?? id}</a>
                ${parsed !== undefined ? html` <span class="muted">(pass ${parsed.attempt})</span>` : nothing}
              </li>`;
            })}
          </ul>`}
    `;
  }

  private renderMakeup(makeup: Makeup | null): TemplateResult {
    if (makeup === null || makeup.components.length === 0) {
      return html`<p class="muted">Nothing is written of what this project is made of. The operator puts it in with <code>python -m kindling.makeup</code>.</p>`;
    }
    return html`<div class="stack">${makeup.components.map((component) => this.renderComponent(component))}</div>`;
  }

  private renderComponent(component: Component): TemplateResult {
    return html`
      <div class="component stack">
        <h3>${component.name} <span class="muted">${component.group}</span></h3>
        <p>${component.summary}</p>
        ${component.documents.map(
          (document) => html`
            <wa-details summary=${`${document.title} (${document.path}${document.kind === "decision" ? ", a decision" : ""})`} @wa-show=${(event: Event) => this.open(event, document)}>
              ${(this.read.get(document.id) ?? []).map((section) => html`<h4>${section.heading}</h4><pre class="section">${section.text}</pre>`)}
            </wa-details>
          `,
        )}
      </div>
    `;
  }

  private renderOperator(): TemplateResult {
    return html`
      <h2>Operator</h2>
      <h3>The parts of the deployment</h3>
      <kindling-parts></kindling-parts>
      <div class="columns">
        <div class="stack">
          <h3>Parked turns</h3>
          ${this.parked.length === 0
            ? html`<p class="muted">None.</p>`
            : this.parked.map(
                (turn) => html`<div class="row">
                  <span>${turn.role} ${JSON.stringify(turn.keys)}: ${turn.error}, ${turn.why} <span class="muted">(${turn.reason})</span></span>
                  <wa-button size="small" @click=${() => this.release(turn)}>Release</wa-button>
                </div>`,
              )}
        </div>
        <div class="stack">
          <h3>Consumers of the log</h3>
          ${this.consumers.map(
            (consumer) => html`<div class="row">
              <span>${consumer.name}: ${consumer.offset} of ${consumer.end}, ${consumer.set_aside.length} set aside</span>
              ${consumer.set_aside.length > 0 ? html`<wa-button size="small" @click=${() => this.retry(consumer.name)}>Retry</wa-button>` : nothing}
            </div>`,
          )}
        </div>
      </div>
    `;
  }
}

/** A task that nobody has assigned can still be given a dependency. */
function unassigned(state: State): boolean {
  return state === "ready" || state === "blocked";
}
