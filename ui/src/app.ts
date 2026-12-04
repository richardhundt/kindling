// Kindling's page: sign in, a board of a project's tasks, a project's makeup,
// a task's page with every message of it and what its reader may do now, and
// the operator's view.  Everything is read from and sent to Tinderbox's HTTP
// surface; what happens is heard on the stream of the log.

import { LitElement, css, html, nothing, type TemplateResult } from "lit";

import { api, Refused, type Consumer, type Entity, type Me, type Parked, type Template, type Turn } from "./api";
import { Board, type State, type Task } from "./board";
import { Live, type Event as Heard } from "./live";
import { Makeup, sections, type Component, type Document, type Section } from "./makeup";
import { Story } from "./story";

const LEAD = "Work/lead";
const REVIEWER = "Work/reviewer";
const OPERATOR = "operator";

const TAGS: Record<State, string> = {
  blocked: "neutral",
  ready: "brand",
  "with the worker": "warning",
  parked: "danger",
  "in review": "warning",
  done: "success",
  "not done": "danger",
};

function valueOf(event: Event): string {
  return String((event.target as HTMLInputElement).value ?? "");
}

export class KindlingApp extends LitElement {
  static properties = {
    me: { state: true },
    projects: { state: true },
    project: { state: true },
    board: { state: true },
    makeup: { state: true },
    view: { state: true },
    heard: { state: true },
    read: { state: true },
    chosen: { state: true },
    turns: { state: true },
    opening: { state: true },
    parked: { state: true },
    consumers: { state: true },
    said: { state: true },
    draft: { state: true },
  };

  declare me: Me | null;
  declare projects: Entity[];
  declare project: string;
  declare board: Board | null;
  declare makeup: Makeup | null;
  declare view: "board" | "makeup";
  /** How many entries of the stream the page has heard: a change of it
   * draws the page again. */
  declare heard: number;
  /** The sections of each document that was opened. */
  declare read: Map<string, Section[]>;
  declare chosen: string;
  declare turns: Turn[];
  declare opening: Template | null;
  declare parked: Parked[];
  declare consumers: Consumer[];
  declare said: string;
  declare draft: { title: string; brief: string; after: string[]; about: string; fix: string; project: string };

  private live?: Live;
  private story = new Story();
  private reading = false;
  private again = false;

  constructor() {
    super();
    this.me = null;
    this.projects = [];
    this.project = "";
    this.board = null;
    this.makeup = null;
    this.view = "board";
    this.heard = 0;
    this.read = new Map();
    this.chosen = "";
    this.turns = [];
    this.opening = null;
    this.parked = [];
    this.consumers = [];
    this.said = "";
    this.draft = { title: "", brief: "", after: [], about: "", fix: "", project: "" };
  }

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
    this.story = new Story();
    this.live = new Live((event) => this.hear(event));
    this.live.start();
    await this.readAll();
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
    if (role === LEAD || role === REVIEWER) this.turns = await api.turns();
    if (role === LEAD) this.opening = (await api.opening()).templates.find((template) => template.message === "Assign") ?? null;
    if (role === OPERATOR) [this.parked, this.consumers] = await Promise.all([api.parked(), api.consumers()]);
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
      this.me = await api.signIn(String(form.get("name")), String(form.get("key")).trim());
    } catch (error) {
      this.fail(error);
      return;
    }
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

  private addTask(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const { title, brief, after, about } = this.draft;
    const id = "T-" + Date.now().toString(36);
    return this.act(async () => {
      await api.put("Task", id, { task_id: id, title, brief });
      await api.link({ type: "of_project", source: { type: "Task", id }, target: { type: "Project", id: this.project } });
      for (const other of after) await api.link({ type: "depends_on", source: { type: "Task", id }, target: { type: "Task", id: other } });
      if (about !== "") await api.link({ type: "about", source: { type: "Task", id }, target: { type: "Component", id: about } });
      this.draft = { ...this.draft, title: "", brief: "", after: [], about: "" };
      this.chosen = id;
    });
  }

  private assign(task: Task): Promise<void> {
    const opening = this.opening;
    if (opening === null) return Promise.resolve();
    return this.act(() => api.send(opening, { taskId: task.id, title: task.title, brief: task.brief, assignedBy: this.me?.principal ?? "" }));
  }

  // -- the reviewer's actions -------------------------------------------------------

  private review(template: Template): Promise<void> {
    const values: Record<string, string> = {};
    for (const name of template.supply) {
      if (name === "outcome") values[name] = template.message === "Drop" ? "not_done" : "done";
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
          <wa-button size="small" appearance="outlined" @click=${() => this.signOut()}>Sign out</wa-button>
        </div>
      </header>
      ${this.said ? html`<wa-callout variant="danger">${this.said}</wa-callout>` : nothing} ${this.renderProjects()}
      ${this.me.role === OPERATOR ? this.renderOperator() : nothing}
      <div class="row">
        <wa-button size="small" appearance=${this.view === "board" ? "accent" : "outlined"} @click=${() => (this.view = "board")}>Board</wa-button>
        <wa-button size="small" appearance=${this.view === "makeup" ? "accent" : "outlined"} @click=${() => (this.view = "makeup")}>What the project is made of</wa-button>
      </div>
      ${this.view === "makeup"
        ? this.renderMakeup(makeup)
        : html`<div class="columns">
            <div class="stack">${board ? this.renderBoard(board, makeup) : html`<p class="muted">No project yet.</p>`} ${this.me.role === LEAD && board ? this.renderAdd(board, makeup) : nothing}</div>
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

  private renderAdd(board: Board, makeup: Makeup | null): TemplateResult {
    const draft = this.draft;
    return html`
      <wa-divider></wa-divider>
      <form class="stack" @submit=${(event: SubmitEvent) => this.addTask(event)}>
        <h3>Add a task</h3>
        <wa-input label="Title" required .value=${draft.title} @input=${(event: Event) => (this.draft = { ...draft, title: valueOf(event) })}></wa-input>
        <wa-textarea label="What is to be done" .value=${draft.brief} @input=${(event: Event) => (this.draft = { ...this.draft, brief: valueOf(event) })}></wa-textarea>
        <wa-select label="About" .value=${draft.about} @change=${(event: Event) => (this.draft = { ...this.draft, about: valueOf(event) })}>
          ${(makeup?.components ?? []).map((component) => html`<wa-option value=${component.id}>${component.name}</wa-option>`)}
        </wa-select>
        <wa-select
          label="Depends on"
          multiple
          .value=${draft.after}
          @change=${(event: Event) => (this.draft = { ...this.draft, after: [...((event.target as HTMLSelectElement & { value: string[] }).value ?? [])] })}
        >
          ${board.tasks.map((task) => html`<wa-option value=${task.id}>${task.title}</wa-option>`)}
        </wa-select>
        <wa-button type="submit" ?disabled=${draft.title.trim() === ""}>Add task</wa-button>
      </form>
    `;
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
                ${happened.map((step) => html`<li><strong>${step.kind === "message" ? step.what : step.kind}</strong> <span class="muted">${step.who}</span>: ${step.text}</li>`)}
              </ol>`}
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
      if (state === "ready" && this.opening !== null) {
        return html`<wa-button variant="brand" @click=${() => this.assign(task)}>Assign to the worker</wa-button>`;
      }
      return html`<p class="muted">Nothing: ${state === "blocked" ? "a task that it depends on is open" : "the task is not open to assign"}.</p>`;
    }
    if (role === OPERATOR) {
      const parked = this.parked.find((turn) => turn.keys.taskId === task.id);
      if (parked !== undefined) return html`<wa-button @click=${() => this.release(parked)}>Release the parked turn</wa-button>`;
    }
    const turn = this.turns.find((one) => one.keys.taskId === task.id);
    if (role !== REVIEWER || turn === undefined) return html`<p class="muted">Nothing.</p>`;
    const take = turn.templates.find((template) => template.message.startsWith("Take"));
    const back = turn.templates.find((template) => !template.message.startsWith("Take"));
    return html`
      <div class="stack">
        ${take ? html`<wa-button variant="success" @click=${() => this.review(take)}>Take the patch</wa-button>` : nothing}
        ${back
          ? html`
              <wa-textarea label="What to fix" .value=${this.draft.fix} @input=${(event: Event) => (this.draft = { ...this.draft, fix: valueOf(event) })}></wa-textarea>
              <wa-button variant=${back.message === "Drop" ? "danger" : "neutral"} ?disabled=${this.draft.fix.trim() === ""} @click=${() => this.review(back)}>
                ${back.message === "Drop" ? "Send back: the task ends as not done" : "Send back"}
              </wa-button>
            `
          : nothing}
      </div>
    `;
  }

  private renderWaiting(): TemplateResult {
    if (this.me?.role !== REVIEWER) return html`<p class="muted">Choose a task to see what happened to it.</p>`;
    return html`
      <h2>Waiting for you</h2>
      ${this.turns.length === 0
        ? html`<p class="muted">Nothing waits for a review.</p>`
        : html`<ul>
            ${this.turns.map((turn) => {
              const id = String(turn.keys.taskId);
              return html`<li><a href="#" @click=${(event: Event) => (event.preventDefault(), (this.chosen = id))}>${this.board?.task(id)?.title ?? id}</a></li>`;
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

customElements.define("kindling-app", KindlingApp);
