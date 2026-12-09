// Kindling operator console on Web Awesome <wa-page> (dark foundry theme).

import { LitElement, html, nothing, type TemplateResult } from "lit";
import { customElement, state } from "lit/decorators.js";

import {
  api,
  Refused,
  routeGone,
  type BatchSummary,
  type Consumer,
  type EndpointHealth,
  type Entity,
  type ForgeProfilesResponse,
  type ForgeProjectStatus,
  type Me,
  type OnboardProjectRequest,
  type Parked,
  type QueueSnapshot,
  type Ref,
  type SyncReport,
  type Template,
  type Turn,
} from "./api";
import { Board, type State, type Task } from "./board";
import { Live, type Event as Heard } from "./live";
import { Makeup, sections, type Component, type Document, type Section } from "./makeup";
import { PLAN_LEAD } from "./plans";
import { Story, parsePassId, passId } from "./story";
import "./knowledge";
import "./parts";
import "./patch";
import "./plans";
import "./trajectory";

const ALL_ROLES = "*";
const LEAD = "Work/lead";
const TRIAGE_LEAD = "Triage/lead";
const INTEGRATE_LEAD = "Integrate/lead";
const INTEGRATE_REVIEWER = "Integrate/reviewer";
const INTEGRATE_RESOLVER = "Integrate/resolver";
const REVIEWER = "Work/reviewer";
const OPERATOR = "operator";
const WORKER = "Work/worker";

const SIGNIN_ROLES = [LEAD, PLAN_LEAD, TRIAGE_LEAD, INTEGRATE_LEAD, REVIEWER, INTEGRATE_REVIEWER, OPERATOR];

type View = "board" | "triage" | "queue" | "plans" | "projects" | "models" | "architecture" | "knowledge" | "operations";
type DetailDrawer = { kind: "task"; id: string } | { kind: "batch"; id: string } | null;

const STATE_VARIANT: Record<State, string> = {
  blocked: "neutral",
  ready: "brand",
  escalated: "warning",
  deferred: "neutral",
  dropped: "danger",
  working: "warning",
  "in review": "brand",
  fixes: "warning",
  parked: "danger",
  done: "success",
  "not done": "danger",
};

const HEALTH_VARIANT: Record<EndpointHealth["status"], string> = {
  healthy: "success",
  degraded: "warning",
  down: "danger",
  unknown: "neutral",
};

function valueOf(event: Event): string {
  return String((event.target as HTMLInputElement).value ?? "");
}

@customElement("kindling-app")
export class KindlingApp extends LitElement {
  @state() me: Me | null = null;
  @state() projects: Entity[] = [];
  @state() forgeProjects: ForgeProjectStatus[] = [];
  @state() forgeProfiles: ForgeProfilesResponse | null = null;
  @state() onboarding = false;
  @state() models: EndpointHealth[] = [];
  @state() queue: QueueSnapshot | null = null;
  @state() flushing = false;
  @state() project = "";
  @state() board: Board | null = null;
  @state() allTasks: Task[] = [];
  @state() makeup: Makeup | null = null;
  @state() view: View = "board";
  @state() heard = 0;
  @state() read = new Map<string, Section[]>();
  @state() drawer: DetailDrawer = null;
  @state() kbFocus: Ref | null = null;
  @state() turns: Turn[] = [];
  @state() openings: Record<string, Template | null> = {};
  @state() parked: Parked[] = [];
  @state() consumers: Consumer[] = [];
  @state() errorBanner = "";
  @state() noticeBanner = "";
  @state() following = true;
  @state() runtimeAway = false;
  @state() probing = false;
  @state() syncing = false;
  @state() showNewTask = false;
  @state() showNewProject = false;
  @state() draft = {
    fix: "",
    triageNote: "",
    project: "",
    projectId: "",
    forgeProfile: "",
    forgeRepo: "",
    branch: "main",
    checkoutMode: "local" as "local" | "clone",
    checkout: "",
    image: "",
    checkCmd: "",
    scopedCheck: "",
    fastCheck: "",
    grants: ["comment", "push", "pr"] as string[],
    autoTriage: true,
    prOn: "merged" as "merged" | "sealed" | "manual",
    syncMakeup: true,
    after: "",
    taskTitle: "",
    taskBrief: "",
  };

  private live?: Live;
  private story = new Story();
  private reading = false;
  private again = false;
  private noticeTimer?: number;

  protected createRenderRoot(): HTMLElement {
    return this;
  }

  connectedCallback(): void {
    super.connectedCallback();
    void this.begin();
  }

  disconnectedCallback(): void {
    this.live?.stop();
    if (this.noticeTimer !== undefined) window.clearTimeout(this.noticeTimer);
    super.disconnectedCallback();
  }

  private hasRole(role: string): boolean {
    if (this.me === null) return false;
    return this.me.role === role || (this.me.role === ALL_ROLES && this.me.roles.includes(role));
  }

  private openingOf(role: string): Template | null {
    return this.openings[role] ?? null;
  }

  private flashNotice(message: string): void {
    this.noticeBanner = message;
    if (this.noticeTimer !== undefined) window.clearTimeout(this.noticeTimer);
    this.noticeTimer = window.setTimeout(() => {
      this.noticeBanner = "";
      this.noticeTimer = undefined;
    }, 5000);
  }

  private openInKb(type: string, id: string): void {
    this.drawer = null;
    this.kbFocus = { type, id };
    this.view = "knowledge";
  }

  // -- Session & data loading ---------------------------------------------------------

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

  private follow(): void {
    this.following = true;
    this.live?.start();
    void this.readAll();
  }

  private hear(event: Heard): void {
    if (!this.story.add(event)) return;
    this.heard += 1;
    void this.readAll();
  }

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
    const [projects, fullBoard] = await Promise.all([
      api.entities("Project", { order: "name.asc", limit: "100" }),
      Board.read(""),
    ]);
    this.projects = projects;
    this.allTasks = fullBoard.tasks;
    if (this.project !== "" && !projects.some((p) => p.id === this.project)) {
      this.project = "";
    }
    const visible = this.project === "" ? fullBoard.tasks : fullBoard.tasks.filter((t) => t.project === this.project);
    this.board = new Board(this.project, visible);
    const activeProject = this.project || projects[0]?.id || "";
    if (activeProject !== "" && this.makeup?.project !== activeProject) {
      this.makeup = await Makeup.read(activeProject);
    }

    // Optional plugin routes (gracefully skipped on 403/404)
    this.models = await api.healthModels().catch(() => []);
    this.forgeProjects = await api.forgeProjects().catch(() => []);
    this.forgeProfiles = await api.forgeProfiles().catch(() => null);
    this.queue = await api.integrateQueue(this.project || undefined).catch(() => null);

    try {
      if ([LEAD, REVIEWER, PLAN_LEAD, TRIAGE_LEAD, INTEGRATE_LEAD, INTEGRATE_REVIEWER].some((r) => this.hasRole(r))) {
        this.turns = await api.turns();
      } else {
        this.turns = [];
      }
      const nextOpenings: Record<string, Template | null> = {};
      for (const openRole of [LEAD, PLAN_LEAD, TRIAGE_LEAD]) {
        if (this.hasRole(openRole)) {
          const got = await api.opening(role === ALL_ROLES ? openRole : undefined).catch(() => null);
          nextOpenings[openRole] = got?.templates[0] ?? null;
        }
      }
      this.openings = nextOpenings;
      if ([OPERATOR, LEAD, TRIAGE_LEAD, INTEGRATE_LEAD].some((r) => this.hasRole(r))) {
        this.parked = await api.parked().catch(() => []);
      } else {
        this.parked = [];
      }
      if (this.hasRole(OPERATOR)) {
        this.consumers = await api.consumers().catch(() => []);
      } else {
        this.consumers = [];
      }
      this.runtimeAway = false;
    } catch (error) {
      if (!routeGone(error)) throw error;
      this.runtimeAway = true;
      this.turns = [];
      this.openings = {};
    }
  }

  private async openDoc(event: Event, document: Document): Promise<void> {
    if (event.target !== event.currentTarget || this.read.has(document.id)) return;
    try {
      this.read = new Map([...this.read, [document.id, await sections(document.id)]]);
    } catch (error) {
      this.fail(error);
    }
  }

  private fail(error: unknown): void {
    this.errorBanner = error instanceof Error ? error.message : String(error);
  }

  private async act(what: () => Promise<unknown>, notice?: string): Promise<void> {
    this.errorBanner = "";
    this.noticeBanner = "";
    try {
      await what();
      if (notice) this.flashNotice(notice);
    } catch (error) {
      this.fail(error);
    }
    await this.readAll();
  }

  // -- Authentication & role switching ------------------------------------------------

  private async signIn(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const form = new FormData(event.target as HTMLFormElement);
    this.errorBanner = "";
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
    this.errorBanner = "";
    this.noticeBanner = "";
    try {
      this.me = await api.switchRole(role);
    } catch (error) {
      this.fail(error);
      return;
    }
    this.turns = [];
    this.openings = {};
    this.parked = [];
    this.consumers = [];
    await this.signedIn();
  }

  private async signOut(): Promise<void> {
    this.live?.stop();
    await api.signOut().catch((error) => this.fail(error));
    this.me = null;
    this.board = null;
    this.allTasks = [];
    this.makeup = null;
    this.models = [];
    this.forgeProjects = [];
    this.project = "";
    this.drawer = null;
  }

  // -- Actions ------------------------------------------------------------------------

  private openOnboardDrawer(): void {
    const defaultProfile = this.forgeProfiles?.profiles[0]?.id ?? "";
    const defaultImage = this.forgeProfiles?.default_image ?? "";
    this.draft = {
      ...this.draft,
      project: "",
      projectId: "",
      forgeProfile: defaultProfile,
      forgeRepo: "",
      branch: "main",
      checkoutMode: defaultProfile ? "clone" : "local",
      checkout: "",
      image: defaultImage,
      checkCmd: "",
      scopedCheck: "",
      fastCheck: "",
      grants: ["labels", "comment", "push", "pr"],
      autoTriage: true,
      prOn: "merged",
      syncMakeup: true,
    };
    this.showNewProject = true;
  }

  private async addProject(event?: SubmitEvent): Promise<void> {
    event?.preventDefault();
    const name = this.draft.project.trim();
    if (!name) return;
    const rawId = this.draft.projectId.trim() || name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    const id = rawId || "p-" + Date.now().toString(36);
    const hasForge = this.draft.forgeProfile !== "" && this.draft.forgeRepo.trim() !== "";
    this.onboarding = true;
    try {
      await this.act(async () => {
        if (this.forgeProfiles !== null) {
          const payload: OnboardProjectRequest = {
            project_id: id,
            name,
            forge_profile: hasForge ? this.draft.forgeProfile : null,
            repo: hasForge ? this.draft.forgeRepo.trim() : null,
            branch: this.draft.branch.trim() || "main",
            grants: hasForge ? [...this.draft.grants] : [],
            auto_triage: this.draft.autoTriage,
            pr_on: this.draft.prOn,
            auto_clone: hasForge && this.draft.checkoutMode === "clone",
            checkout: this.draft.checkoutMode === "local" && this.draft.checkout.trim() ? this.draft.checkout.trim() : null,
            image: this.draft.image.trim() || null,
            check: this.draft.checkCmd.trim() || null,
            scoped_check: this.draft.scopedCheck.trim() || null,
            fast_check: this.draft.fastCheck.trim() || null,
            sync_makeup: this.draft.syncMakeup,
          };
          const res = await api.onboardProject(payload);
          this.project = res.project_id;
          this.makeup = null;
          this.showNewProject = false;
          const extras: string[] = [];
          if (res.cloned) extras.push("cloned repo");
          if (res.makeup_synced) extras.push(`synced ${res.makeup_components} components from primitives.yaml`);
          this.flashNotice(extras.length > 0 ? `Onboarded ${res.name} (${extras.join(", ")}).` : `Onboarded ${res.name}.`);
        } else {
          await api.put("Project", id, { project_id: id, name });
          this.project = id;
          this.showNewProject = false;
          this.flashNotice(`Added project ${name}.`);
        }
      });
    } finally {
      this.onboarding = false;
    }
  }

  private createTask(submitTriage: boolean): Promise<void> {
    const targetProject = this.project || this.projects[0]?.id || "";
    const title = this.draft.taskTitle.trim();
    const brief = this.draft.taskBrief.trim() || title;
    if (!targetProject || !title) return Promise.resolve();
    const id = `${targetProject}-${Date.now().toString(36).slice(-4)}`;
    return this.act(async () => {
      await api.put("Task", id, { task_id: id, title, brief });
      await api.link({ type: "of_project", source: { type: "Task", id }, target: { type: "Project", id: targetProject } });
      this.draft = { ...this.draft, taskTitle: "", taskBrief: "" };
      this.showNewTask = false;
      this.drawer = { kind: "task", id };
      if (submitTriage && this.me?.roles.includes(TRIAGE_LEAD)) {
        if (this.hasRole(TRIAGE_LEAD)) {
          const opening = this.openingOf(TRIAGE_LEAD) ?? (await api.opening(this.me.role === ALL_ROLES ? TRIAGE_LEAD : undefined)).templates[0];
          if (opening) {
            await api.send(opening, { taskId: id, projectId: targetProject, title, brief, submittedBy: this.me?.principal ?? "" });
          }
        } else {
          const previous = this.me.role;
          this.me = await api.switchRole(TRIAGE_LEAD);
          const opening = (await api.opening()).templates[0];
          if (opening) {
            await api.send(opening, { taskId: id, projectId: targetProject, title, brief, submittedBy: this.me?.principal ?? "" });
          }
          this.me = await api.switchRole(previous);
        }
      }
    }, `Created task ${id}${submitTriage ? " and submitted to Triage" : ""}.`);
  }

  private dependOn(task: Task, other: string): Promise<void> {
    return this.act(async () => {
      await api.link({ type: "depends_on", source: { type: "Task", id: task.id }, target: { type: "Task", id: other } });
      this.draft = { ...this.draft, after: "" };
    });
  }

  private assign(task: Task): Promise<void> {
    const opening = this.openingOf(LEAD);
    if (opening === null || !this.hasRole(LEAD)) return Promise.resolve();
    return this.act(
      () =>
        api.send(opening, {
          passId: passId(task.id, 1),
          taskId: task.id,
          projectId: task.project,
          title: task.title,
          brief: task.brief,
          assignedBy: this.me?.principal ?? "",
          attempt: 1,
          priorCommit: "",
          priorFix: "",
        }),
      `Assigned ${task.id} (pass 1) to Work.`,
    );
  }

  private submitToTriage(task: Task): Promise<void> {
    const opening = this.openingOf(TRIAGE_LEAD);
    if (!this.hasRole(TRIAGE_LEAD) || opening === null) return Promise.resolve();
    return this.act(
      () =>
        api.send(opening, {
          taskId: task.id,
          projectId: task.project,
          title: task.title,
          brief: task.brief,
          submittedBy: this.me?.principal ?? "",
        }),
      `Submitted ${task.id} to Triage.`,
    );
  }

  private decideTriage(task: Task, decision: "proceed" | "deferred" | "dropped"): Promise<void> {
    const turn = this.turns.find((t) => t.keys.taskId === task.id);
    const tpl = turn?.templates.find((t) => t.message === "Decide");
    if (!tpl) return Promise.resolve();
    const note = this.draft.triageNote.trim() || `${decision} by ${this.me?.principal ?? "lead"}`;
    return this.act(async () => {
      await api.send(tpl, {
        overrideBy: this.me?.principal ?? "",
        overrideNote: note,
        decision,
      });
      this.draft = { ...this.draft, triageNote: "" };
    }, `Marked ${task.id} as ${decision}.`);
  }

  private review(template: Template): Promise<void> {
    const values: Record<string, string> = {};
    for (const name of template.supply) {
      if (name === "taken") values[name] = String(template.in.commit);
      else values[name] = this.draft.fix.trim();
    }
    return this.act(async () => {
      await api.send(template, values);
      this.draft = { ...this.draft, fix: "" };
    }, `Submitted ${template.message}.`);
  }

  private async probeModels(): Promise<void> {
    this.probing = true;
    this.errorBanner = "";
    try {
      this.models = await api.probeModels();
      this.flashNotice(`Probed ${this.models.length} inference endpoint${this.models.length === 1 ? "" : "s"}.`);
    } catch (error) {
      this.fail(error);
    } finally {
      this.probing = false;
    }
  }

  private async syncForge(project?: string): Promise<void> {
    this.syncing = true;
    this.errorBanner = "";
    this.noticeBanner = "";
    try {
      const report: SyncReport = await api.forgeSync(project);
      const created = report.projects.reduce((acc, r) => acc + r.created.length, 0);
      const skipped = report.projects.reduce((acc, r) => acc + r.skipped.length, 0);
      const drifted = report.projects.reduce((acc, r) => acc + r.drifted.length, 0);
      this.flashNotice(`Forge sync complete: ${created} imported, ${skipped} existing, ${drifted} drifted.`);
      await this.readAll();
    } catch (error) {
      this.fail(error);
    } finally {
      this.syncing = false;
    }
  }

  private publishPr(task: Task): Promise<void> {
    return this.act(async () => {
      const res = await api.forgePr(task.id);
      this.flashNotice(res.created ? `Opened PR #${res.pr_number}: ${res.pr_url}` : `PR #${res.pr_number} already open: ${res.pr_url}`);
    });
  }

  private release(turn: Parked): Promise<void> {
    return this.act(() => api.release(turn.role, turn.keys), "Released parked turn.");
  }

  private retry(name: string): Promise<void> {
    return this.act(() => api.retry(name), `Retried set-aside entries for ${name}.`);
  }

  // -- Render shell -------------------------------------------------------------------

  render(): TemplateResult {
    if (this.me === null) return this.renderSignIn();

    const escalatedCount = this.allTasks.filter((t) => t.triageBand === "escalated" && !t.triageDecision).length;
    const queuePendingCount = (this.queue?.batches ?? []).filter((b) => b.status === "open" || b.status === "resolving" || b.status === "in_review").length +
      Object.values(this.queue?.projects ?? {}).flat().filter((it) => it.status === "queued").length;
    const unhealthyModels = this.models.filter((m) => m.status === "down" || m.status === "degraded").length;
    const opsIssues = this.parked.length;
    const canProbe = this.hasRole(LEAD) || this.hasRole(OPERATOR);

    return html`
      <wa-page class="factory-shell" mobile-breakpoint="920">
        <!-- Top live health strip -->
        <div slot="banner" class="health-bar wa-split wa-align-items-center">
          <div class="wa-cluster wa-gap-m wa-align-items-center">
            <span class="health-label">Health</span>
            <span class="health-pill">
              <span class="dot ${this.following && !this.runtimeAway ? "dot-healthy" : "dot-down"}"></span>
              <span>stream</span>
            </span>
            ${this.models.map(
              (m) => html`
                <span class="health-pill" title=${`${m.model} (${m.probe_class})${m.actor_error ? ` · ${m.actor_error}` : ""}`}>
                  <span class="dot dot-${m.status}"></span>
                  <span>${m.kind}:${shortModel(m.model)}</span>
                  ${m.latency_ms !== null ? html`<span class="muted">${m.latency_ms}ms</span>` : nothing}
                </span>
              `,
            )}
          </div>
          <div class="wa-cluster wa-gap-xs wa-align-items-center">
            ${canProbe && this.models.length > 0
              ? html`<wa-button size="small" appearance="plain" ?disabled=${this.probing} @click=${() => this.probeModels()}>
                  <wa-icon slot="start" name="wave-square"></wa-icon>
                  ${this.probing ? "Probing…" : "Probe"}
                </wa-button>`
              : nothing}
            ${!this.following
              ? html`<wa-button size="small" variant="warning" appearance="outlined" @click=${() => this.follow()}>Reconnect</wa-button>`
              : nothing}
          </div>
        </div>

        <!-- Sticky top bar -->
        <header slot="header" class="topbar wa-split wa-align-items-center">
          <div class="wa-cluster wa-gap-s wa-align-items-center">
            <wa-button data-toggle-nav appearance="plain" size="small" class="wa-mobile-only" aria-label="Open navigation">
              <wa-icon name="bars"></wa-icon>
            </wa-button>
            <wa-select
              class="project-select"
              size="small"
              aria-label="Project filter"
              .value=${this.project}
              @change=${(event: Event) => {
                this.project = valueOf(event);
                this.drawer = null;
                void this.readAll();
              }}
            >
              <wa-option value="">All projects</wa-option>
              ${this.projects.map((p) => html`<wa-option value=${p.id}>${p.properties.name}</wa-option>`)}
            </wa-select>
          </div>

          <div class="wa-cluster wa-gap-s wa-align-items-center">
            <span class="muted"><strong>${this.me.principal}</strong></span>
            ${this.me.roles.length > 1
              ? html`<wa-select
                  size="small"
                  aria-label="Active role"
                  .value=${this.me.role}
                  @change=${(event: Event) => {
                    const next = valueOf(event);
                    if (next && next !== this.me?.role) void this.switchRole(next);
                  }}
                >
                  <wa-option value=${ALL_ROLES}>All my roles (*)</wa-option>
                  ${this.me.roles.map((role) => html`<wa-option value=${role}>${role}</wa-option>`)}
                </wa-select>`
              : html`<wa-tag size="small" variant="neutral">${this.me.role}</wa-tag>`}
            <wa-button size="small" appearance="outlined" @click=${() => this.signOut()}>Sign out</wa-button>
          </div>
        </header>

        <!-- Sidebar brand -->
        <div slot="navigation-header" class="brand-lockup wa-cluster wa-gap-xs wa-align-items-baseline">
          <span class="brand-name">kindling</span>
          <span class="brand-eyebrow">factory</span>
        </div>

        <!-- Single responsive navigation (sidebar on desktop, drawer on mobile) -->
        <nav slot="navigation" class="sidebar-nav wa-stack wa-gap-2xs" aria-label="Main navigation">
          ${this.navButton("board", "Board", "table-columns")}
          ${this.navButton("triage", "Triage", "scale-balanced", escalatedCount > 0 ? escalatedCount : undefined, "warning")}
          ${this.navButton("queue", "Queue", "layer-group", queuePendingCount > 0 ? queuePendingCount : undefined, "brand")}
          ${this.navButton("plans", "Plans", "compass-drafting")}
          ${this.navButton("projects", "Projects", "code-branch")}
          ${this.navButton("models", "Models", "microchip", unhealthyModels > 0 ? unhealthyModels : undefined, "danger")}
          ${this.navButton("architecture", "Architecture", "cubes")}
          ${this.navButton("knowledge", "Knowledge", "database")}
          ${this.navButton("operations", "Operations", "heart-pulse", opsIssues > 0 ? opsIssues : undefined, "danger")}
        </nav>

        <!-- Main content -->
        <main class="page-body wa-stack wa-gap-l">
          ${this.errorBanner
            ? html`<wa-callout variant="danger">
                <wa-icon slot="icon" name="circle-exclamation"></wa-icon>
                <div class="wa-split wa-align-items-center">
                  <span>${this.errorBanner}</span>
                  <wa-button size="small" appearance="plain" aria-label="Dismiss error" @click=${() => (this.errorBanner = "")}>
                    <wa-icon name="xmark"></wa-icon>
                  </wa-button>
                </div>
              </wa-callout>`
            : nothing}
          ${this.noticeBanner
            ? html`<wa-callout variant="success">
                <wa-icon slot="icon" name="circle-check"></wa-icon>
                <div class="wa-split wa-align-items-center">
                  <span>${this.noticeBanner}</span>
                  <wa-button size="small" appearance="plain" aria-label="Dismiss notice" @click=${() => (this.noticeBanner = "")}>
                    <wa-icon name="xmark"></wa-icon>
                  </wa-button>
                </div>
              </wa-callout>`
            : nothing}
          ${this.runtimeAway
            ? html`<wa-callout variant="warning">
                <wa-icon slot="icon" name="triangle-exclamation"></wa-icon>
                Runtime routes are currently unavailable. The knowledge base remains readable.
              </wa-callout>`
            : nothing}
          ${this.renderCurrentView()}
        </main>
      </wa-page>
      ${this.renderDetailDrawer()}
    `;
  }

  private navButton(id: View, label: string, icon: string, count?: number, badgeVariant = "neutral"): TemplateResult {
    return html`
      <button
        type="button"
        class="nav-item wa-split wa-align-items-center"
        aria-current=${this.view === id ? "page" : "false"}
        data-drawer="close"
        @click=${() => {
          this.view = id;
          this.drawer = null;
          this.noticeBanner = "";
        }}
      >
        <span class="wa-cluster wa-gap-xs wa-align-items-center">
          <wa-icon name=${icon}></wa-icon>
          <span>${label}</span>
        </span>
        ${count !== undefined ? html`<wa-badge variant=${badgeVariant} pill>${count}</wa-badge>` : nothing}
      </button>
    `;
  }

  private renderCurrentView(): TemplateResult {
    switch (this.view) {
      case "board":
        return this.renderBoardView();
      case "triage":
        return this.renderTriageView();
      case "queue":
        return this.renderQueueView();
      case "plans":
        return this.renderPlansView();
      case "projects":
        return this.renderProjectsView();
      case "models":
        return this.renderModelsView();
      case "architecture":
        return this.renderArchitectureView();
      case "knowledge":
        return html`<kindling-knowledge
          .me=${this.me}
          .focusRef=${this.kbFocus}
          @kb-focus-consumed=${() => (this.kbFocus = null)}
        ></kindling-knowledge>`;
      case "operations":
        return this.renderOperationsView();
    }
  }

  // -- Sign in ------------------------------------------------------------------------

  private renderSignIn(): TemplateResult {
    return html`
      <wa-page class="signin-shell">
        <main class="signin-wrap">
          <form class="signin-card wa-stack wa-gap-m" @submit=${(event: SubmitEvent) => this.signIn(event)}>
            <div class="wa-cluster wa-gap-xs wa-align-items-baseline">
              <span class="brand-name">kindling</span>
              <span class="brand-eyebrow">factory</span>
            </div>
            <p class="muted">Sign in with your principal name and password or key.</p>
            <wa-input name="name" label="Principal" required autocomplete="username" placeholder="richard"></wa-input>
            <wa-input name="key" label="Password / key" type="password" password-toggle required autocomplete="current-password"></wa-input>
            <wa-select name="role" label="Role" value=${ALL_ROLES} hint="Use 'All my roles (*)' to act across every role bound to you without switching, or pick one role.">
              <wa-option value=${ALL_ROLES}>All my roles (*)</wa-option>
              <wa-option value="">Default (single role)</wa-option>
              ${SIGNIN_ROLES.map((role) => html`<wa-option value=${role}>${role}</wa-option>`)}
            </wa-select>
            <wa-button type="submit" variant="brand">Sign in</wa-button>
            ${this.errorBanner ? html`<wa-callout variant="danger">${this.errorBanner}</wa-callout>` : nothing}
          </form>
        </main>
      </wa-page>
    `;
  }

  // -- Board view ---------------------------------------------------------------------

  private renderBoardView(): TemplateResult {
    const board = this.board;
    const tasks = board?.tasks ?? [];
    const counts = {
      ready: tasks.filter((t) => board!.state(t, this.story) === "ready").length,
      working: tasks.filter((t) => ["working", "fixes"].includes(board!.state(t, this.story))).length,
      review: tasks.filter((t) => board!.state(t, this.story) === "in review").length,
      escalated: tasks.filter((t) => board!.state(t, this.story) === "escalated").length,
      done: tasks.filter((t) => board!.state(t, this.story) === "done").length,
    };

    return html`
      <div class="wa-split wa-align-items-end">
        <div class="wa-stack wa-gap-2xs">
          <h1 class="page-title">Board</h1>
          <div class="wa-cluster wa-gap-xs">
            <wa-tag size="small" variant="brand">${counts.ready} ready</wa-tag>
            <wa-tag size="small" variant="warning">${counts.working} working</wa-tag>
            <wa-tag size="small" variant="brand">${counts.review} in review</wa-tag>
            ${counts.escalated > 0 ? html`<wa-tag size="small" variant="warning">${counts.escalated} escalated</wa-tag>` : nothing}
            <wa-tag size="small" variant="success">${counts.done} done</wa-tag>
          </div>
        </div>
        <div class="wa-cluster wa-gap-xs">
          ${this.hasRole(LEAD) && this.projects.length > 0
            ? html`<wa-button size="small" variant="brand" @click=${() => (this.showNewTask = !this.showNewTask)}>
                <wa-icon slot="start" name="plus"></wa-icon>
                New task
              </wa-button>`
            : nothing}
        </div>
      </div>

      ${this.showNewTask
        ? html`<div class="inspector-card wa-stack wa-gap-s">
            <h3 class="section-heading">New task (${this.project || this.projects[0]?.id})</h3>
            <wa-input
              label="Title"
              size="small"
              .value=${this.draft.taskTitle}
              @input=${(e: Event) => (this.draft = { ...this.draft, taskTitle: valueOf(e) })}
            ></wa-input>
            <wa-textarea
              label="Brief"
              size="small"
              rows="3"
              .value=${this.draft.taskBrief}
              @input=${(e: Event) => (this.draft = { ...this.draft, taskBrief: valueOf(e) })}
            ></wa-textarea>
            <div class="wa-cluster wa-gap-xs">
              <wa-button size="small" variant="brand" ?disabled=${this.draft.taskTitle.trim() === ""} @click=${() => this.createTask(true)}>Create &amp; triage</wa-button>
              <wa-button size="small" appearance="outlined" ?disabled=${this.draft.taskTitle.trim() === ""} @click=${() => this.createTask(false)}>Create only</wa-button>
              <wa-button size="small" appearance="plain" @click=${() => (this.showNewTask = false)}>Cancel</wa-button>
            </div>
          </div>`
        : nothing}

      <div class="data-panel">
        ${tasks.length === 0
          ? html`<div class="empty-state">No tasks in this view. Create one or sync from a forge on the Projects tab.</div>`
          : html`<table class="data-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Task</th>
                  <th>Class</th>
                  <th>State</th>
                  <th>PR</th>
                </tr>
              </thead>
              <tbody>
                ${tasks.map((task) => {
                  const state = board!.state(task, this.story);
                  const isSelected = this.drawer?.kind === "task" && this.drawer.id === task.id;
                  return html`
                    <tr class="clickable" aria-selected=${isSelected} @click=${() => (this.drawer = { kind: "task", id: task.id })}>
                      <td class="mono muted">${task.id}</td>
                      <td>
                        <div class="wa-stack wa-gap-3xs">
                          <span>${task.title}</span>
                          ${task.after.length > 0 ? html`<span class="muted">after ${task.after.join(", ")}</span>` : nothing}
                        </div>
                      </td>
                      <td>
                        ${task.priority || task.kind
                          ? html`<span class="mono muted">${task.priority ?? ""} ${task.kind ?? ""}</span>`
                          : html`<span class="muted">—</span>`}
                      </td>
                      <td><wa-tag size="small" variant=${STATE_VARIANT[state]}>${state}</wa-tag></td>
                      <td>
                        ${task.prUrl
                          ? html`<a class="inline-link mono" href=${task.prUrl} target="_blank" rel="noreferrer" @click=${(e: Event) => e.stopPropagation()}>#${task.prNumber}</a>`
                          : html`<span class="muted">—</span>`}
                      </td>
                    </tr>
                  `;
                })}
              </tbody>
            </table>`}
      </div>
    `;
  }

  private renderDetailDrawer(): TemplateResult {
    const task = this.drawer?.kind === "task" ? this.board?.task(this.drawer.id) : undefined;
    const batch = this.drawer?.kind === "batch" ? this.queue?.batches.find((b) => b.batch_id === this.drawer!.id) : undefined;
    const open = Boolean(task || batch);
    const label = task ? `${task.id} — ${task.title}` : batch ? `Batch ${batch.batch_id}` : "Details";

    return html`
      <wa-drawer
        class="detail-drawer"
        placement="end"
        light-dismiss
        label=${label}
        ?open=${open}
        @wa-after-hide=${(event: Event) => {
          if (event.target === event.currentTarget) this.drawer = null;
        }}
      >
        ${task && this.board
          ? this.renderTaskInspectorBody(this.board, task)
          : batch
            ? this.renderBatchInspectorBody(batch)
            : nothing}
      </wa-drawer>
    `;
  }

  private renderTaskInspectorBody(board: Board, task: Task): TemplateResult {
    const state = board.state(task, this.story);
    const happened = this.story.of(task.id);
    const parked = this.story.parked(task.id);
    const passes = this.story.passes(task.id);
    const passKeys = passes.length > 0 ? passes : task.passId ? [task.passId] : [];
    const batchKeys = this.story.batches(task.id);
    const commit = this.story.sealed(task.id) ?? task.commit;
    const check = this.story.checked(task.id) ?? task.check;

    return html`
      <div class="wa-stack wa-gap-m">
        <div class="wa-cluster wa-gap-xs wa-align-items-center">
          <span class="mono muted">${task.id}</span>
          <wa-tag size="small" variant=${STATE_VARIANT[state]}>${state}</wa-tag>
          ${task.merge ? html`<wa-tag size="small" variant="neutral" class="mono">merge ${task.merge.slice(0, 10)}</wa-tag>` : nothing}
          ${task.issueUrl ? html`<a class="inline-link mono" href=${task.issueUrl} target="_blank" rel="noreferrer">${task.externalRef}</a>` : nothing}
          ${task.prUrl ? html`<a class="inline-link mono" href=${task.prUrl} target="_blank" rel="noreferrer">PR #${task.prNumber}</a>` : nothing}
          <wa-button size="small" appearance="plain" @click=${() => this.openInKb("Task", task.id)}>
            <wa-icon slot="start" name="database"></wa-icon>
            Open in KB
          </wa-button>
        </div>

        ${task.brief ? html`<p class="muted">${task.brief}</p>` : nothing}

        ${task.triageBand || task.kind
          ? html`<div class="wa-cluster wa-gap-xs">
              ${task.kind ? html`<wa-tag size="small" variant="neutral">${task.kind}</wa-tag>` : nothing}
              ${task.priority ? html`<wa-tag size="small" variant="neutral">${task.priority}</wa-tag>` : nothing}
              ${task.risk ? html`<wa-tag size="small" variant=${task.risk === "high" ? "danger" : task.risk === "medium" ? "warning" : "success"}>risk: ${task.risk}</wa-tag>` : nothing}
              ${task.confidence !== undefined ? html`<wa-tag size="small" variant="neutral">confidence ${(task.confidence * 100).toFixed(1)}%</wa-tag>` : nothing}
              ${task.triageBand ? html`<wa-tag size="small" variant=${task.triageBand === "auto" ? "success" : "warning"}>${task.triageBand}</wa-tag>` : nothing}
            </div>`
          : nothing}
        ${task.triageReason ? html`<p class="muted">${task.triageReason}</p>` : nothing}

        ${parked
          ? html`<wa-callout variant="danger">Turn for <strong>${parked.what}</strong> is parked: ${parked.text}</wa-callout>`
          : nothing}
        ${state === "not done" && task.reason
          ? html`<wa-callout variant="danger">
              <wa-icon slot="icon" name="circle-exclamation"></wa-icon>
              ${task.reason}
            </wa-callout>`
          : nothing}

        <!-- Actions right at the top -->
        <div class="action-box wa-stack wa-gap-s">
          <span class="health-label">Actions</span>
          ${this.renderTaskActions(board, task)}
        </div>

        <!-- Tabbed details -->
        <wa-tab-group>
          <wa-tab panel="timeline">Timeline (${happened.length})</wa-tab>
          <wa-tab panel="patch">Patch &amp; Check</wa-tab>
          <wa-tab panel="runs">Agent Runs</wa-tab>

          <wa-tab-panel name="timeline" active>
            ${happened.length === 0
              ? html`<p class="muted">No protocol events recorded yet.</p>`
              : html`<ol class="timeline-list">
                  ${happened.map(
                    (step) => html`<li class="timeline-item">
                      <div class="wa-cluster wa-gap-xs wa-align-items-center">
                        <wa-tag size="small" variant="neutral">${step.protocol}</wa-tag>
                        ${step.attempt !== undefined ? html`<span class="mono muted">p${step.attempt}</span>` : nothing}
                        <strong>${step.kind === "message" ? step.what : step.kind}</strong>
                        <span class="muted">${step.who}</span>
                      </div>
                      ${step.text ? html`<div class="muted">${step.text}</div>` : nothing}
                    </li>`,
                  )}
                </ol>`}
          </wa-tab-panel>

          <wa-tab-panel name="patch">
            <kindling-patch .task=${task.id} .commit=${commit} .check=${check} .heard=${this.story.messages(task.id).length}></kindling-patch>
          </wa-tab-panel>

          <wa-tab-panel name="runs">
            ${passKeys.length === 0 && batchKeys.length === 0
              ? html`<p class="muted">No agent runs recorded yet.</p>`
              : html`<div class="wa-stack wa-gap-m">
                  ${passKeys.map((pid) => {
                    const attempt = parsePassId(pid)?.attempt;
                    return html`<div class="wa-stack wa-gap-xs">
                      <span class="health-label">Pass ${attempt ?? pid}</span>
                      <kindling-trajectory .role=${WORKER} .keys=${{ passId: pid }}></kindling-trajectory>
                      <kindling-trajectory .role=${REVIEWER} .keys=${{ passId: pid }}></kindling-trajectory>
                    </div>`;
                  })}
                  ${batchKeys.map(
                    (bid) => html`<div class="wa-stack wa-gap-xs">
                      <span class="health-label">Merge Batch ${bid}</span>
                      <kindling-trajectory .role=${INTEGRATE_RESOLVER} .keys=${{ batchId: bid }}></kindling-trajectory>
                      <kindling-trajectory .role=${INTEGRATE_REVIEWER} .keys=${{ batchId: bid }}></kindling-trajectory>
                    </div>`,
                  )}
                </div>`}
          </wa-tab-panel>
        </wa-tab-group>
      </div>
    `;
  }

  private renderTaskActions(board: Board, task: Task): TemplateResult {
    const state = board.state(task, this.story);
    const sections: TemplateResult[] = [];

    // 1. Triage escalation decision
    if (state === "escalated") {
      if (this.hasRole(TRIAGE_LEAD)) {
        sections.push(html`
          <div class="wa-stack wa-gap-xs">
            <wa-input
              size="small"
              label="Decision note"
              placeholder="Optional reason for override, deferral, or drop"
              .value=${this.draft.triageNote}
              @input=${(e: Event) => (this.draft = { ...this.draft, triageNote: valueOf(e) })}
            ></wa-input>
            <div class="wa-cluster wa-gap-xs">
              <wa-button size="small" variant="success" @click=${() => this.decideTriage(task, "proceed")}>Approve (proceed)</wa-button>
              <wa-button size="small" variant="neutral" appearance="outlined" @click=${() => this.decideTriage(task, "deferred")}>Defer</wa-button>
              <wa-button size="small" variant="danger" appearance="outlined" @click=${() => this.decideTriage(task, "dropped")}>Drop</wa-button>
            </div>
          </div>
        `);
      } else if (this.me?.roles.includes(TRIAGE_LEAD)) {
        sections.push(html`<wa-button size="small" variant="warning" @click=${() => this.switchRole(TRIAGE_LEAD)}>Switch to Triage/lead to decide</wa-button>`);
      }
    }

    // 2. Operator parked turn release
    if (this.hasRole(OPERATOR)) {
      const parked = this.parked.find((turn) => parsePassId(turn.keys.passId)?.task === task.id || turn.keys.taskId === task.id);
      if (parked !== undefined) {
        sections.push(html`<wa-button size="small" variant="warning" @click=${() => this.release(parked)}>Release parked turn</wa-button>`);
      }
    }

    // 3. Reviewer Take / Return / Drop
    if (this.hasRole(REVIEWER)) {
      const turn = this.turns.find((one) => one.role === REVIEWER && parsePassId(one.keys.passId)?.task === task.id);
      if (turn !== undefined) {
        const take = turn.templates.find((t) => t.message === "Take");
        const ret = turn.templates.find((t) => t.message === "Return");
        const drop = turn.templates.find((t) => t.message === "Drop");
        sections.push(html`
          <div class="wa-stack wa-gap-s">
            ${take
              ? html`<wa-button size="small" variant="success" @click=${() => this.review(take)}>
                  <wa-icon slot="start" name="check"></wa-icon>
                  Approve &amp; merge (${String(take.in.commit).slice(0, 10)})
                </wa-button>`
              : nothing}
            ${ret || drop
              ? html`
                  <wa-textarea
                    size="small"
                    rows="2"
                    label="Feedback or drop reason"
                    .value=${this.draft.fix}
                    @input=${(e: Event) => (this.draft = { ...this.draft, fix: valueOf(e) })}
                  ></wa-textarea>
                  <div class="wa-cluster wa-gap-xs">
                    ${ret ? html`<wa-button size="small" appearance="outlined" ?disabled=${this.draft.fix.trim() === ""} @click=${() => this.review(ret)}>Return for fixes</wa-button>` : nothing}
                    ${drop ? html`<wa-button size="small" variant="danger" appearance="outlined" ?disabled=${this.draft.fix.trim() === ""} @click=${() => this.review(drop)}>Drop task</wa-button>` : nothing}
                  </div>
                `
              : nothing}
          </div>
        `);
      }
    }

    // 4. Work/lead & Triage/lead actions
    if (this.hasRole(LEAD) || this.hasRole(TRIAGE_LEAD)) {
      const others = board.tasks.filter((other) => other.id !== task.id && !task.after.includes(other.id));
      const hasForge = this.forgeProjects.some((fp) => fp.project === task.project);
      const canAssign = this.hasRole(LEAD) && state === "ready" && this.openingOf(LEAD) !== null;
      const canSubmitTriage = this.hasRole(TRIAGE_LEAD) && !task.triageBand && this.openingOf(TRIAGE_LEAD) !== null;
      const canPr = this.hasRole(LEAD) && hasForge && (state === "done" || state === "in review");
      const canEnqueue = this.hasRole(LEAD) && Boolean(task.commit) && state !== "done";
      const canDep = this.hasRole(LEAD) && others.length > 0 && (state === "ready" || state === "blocked");

      if (canAssign || canSubmitTriage || canPr || canEnqueue || canDep) {
        sections.push(html`
          <div class="wa-stack wa-gap-s">
            ${canAssign || canSubmitTriage || canPr || canEnqueue
              ? html`<div class="wa-cluster wa-gap-xs">
                  ${canAssign
                    ? html`<wa-button size="small" variant="brand" @click=${() => this.assign(task)}>
                        <wa-icon slot="start" name="play"></wa-icon>
                        Assign pass 1
                      </wa-button>`
                    : nothing}
                  ${canSubmitTriage
                    ? html`<wa-button size="small" appearance="outlined" @click=${() => this.submitToTriage(task)}>Submit to Triage</wa-button>`
                    : nothing}
                  ${canPr
                    ? html`<wa-button size="small" appearance="outlined" @click=${() => this.publishPr(task)}>
                        <wa-icon slot="start" name="code-pull-request"></wa-icon>
                        ${task.prNumber ? `Sync PR #${task.prNumber}` : "Open PR"}
                      </wa-button>`
                    : nothing}
                  ${canEnqueue
                    ? html`<wa-button size="small" appearance="outlined" @click=${() => this.enqueueTask(task)}>
                        <wa-icon slot="start" name="layer-group"></wa-icon>
                        Enqueue merge
                      </wa-button>`
                    : nothing}
                </div>`
              : nothing}
            ${canDep
              ? html`<div class="wa-cluster wa-gap-xs wa-align-items-end">
                  <wa-select
                    size="small"
                    label="Add dependency"
                    .value=${this.draft.after}
                    @change=${(e: Event) => (this.draft = { ...this.draft, after: valueOf(e) })}
                  >
                    ${others.map((other) => html`<wa-option value=${other.id}>${other.id} — ${other.title}</wa-option>`)}
                  </wa-select>
                  <wa-button size="small" appearance="outlined" ?disabled=${this.draft.after === ""} @click=${() => this.dependOn(task, this.draft.after)}>Link</wa-button>
                </div>`
              : nothing}
          </div>
        `);
      }
    }

    if (sections.length === 0) {
      return html`<span class="muted">No actions available in state "${state}".</span>`;
    }
    return html`<div class="wa-stack wa-gap-s">${sections}</div>`;
  }

  // -- Triage view --------------------------------------------------------------------

  private renderTriageView(): TemplateResult {
    const tasks = this.board?.tasks ?? [];
    const escalated = tasks.filter((t) => t.triageBand === "escalated" && !t.triageDecision);
    const triaged = tasks.filter((t) => t.triageBand !== undefined);

    return html`
      <div class="wa-split wa-align-items-end">
        <div class="wa-stack wa-gap-2xs">
          <h1 class="page-title">Triage</h1>
          <p class="page-subtitle">Decision-model classification and in-band policy banding. Escalated items wait for lead approval before entering Work.</p>
        </div>
        ${!this.hasRole(TRIAGE_LEAD) && this.me?.roles.includes(TRIAGE_LEAD)
          ? html`<wa-button size="small" variant="brand" @click=${() => this.switchRole(TRIAGE_LEAD)}>Switch to Triage/lead</wa-button>`
          : nothing}
      </div>

      ${escalated.length > 0
        ? html`<div class="wa-stack wa-gap-s">
            <h2 class="section-heading">Escalated (${escalated.length})</h2>
            <div class="wa-stack wa-gap-s">
              ${escalated.map(
                (task) => html`<div class="inspector-card wa-stack wa-gap-s">
                  <div class="wa-split wa-align-items-center">
                    <div class="wa-cluster wa-gap-xs wa-align-items-center">
                      <span class="mono muted">${task.id}</span>
                      <strong>${task.title}</strong>
                      ${task.kind ? html`<wa-tag size="small" variant="neutral">${task.kind}</wa-tag>` : nothing}
                      ${task.priority ? html`<wa-tag size="small" variant="neutral">${task.priority}</wa-tag>` : nothing}
                      ${task.risk ? html`<wa-tag size="small" variant=${task.risk === "high" ? "danger" : "warning"}>risk: ${task.risk}</wa-tag>` : nothing}
                      ${task.confidence !== undefined ? html`<wa-tag size="small" variant="warning">${(task.confidence * 100).toFixed(1)}%</wa-tag>` : nothing}
                    </div>
                  </div>
                  <p class="muted">${task.triageReason}</p>
                  ${this.hasRole(TRIAGE_LEAD)
                    ? html`<div class="wa-cluster wa-gap-xs wa-align-items-end">
                        <wa-input
                          size="small"
                          placeholder="Override note"
                          .value=${this.draft.triageNote}
                          @input=${(e: Event) => (this.draft = { ...this.draft, triageNote: valueOf(e) })}
                        ></wa-input>
                        <wa-button size="small" variant="success" @click=${() => this.decideTriage(task, "proceed")}>Approve</wa-button>
                        <wa-button size="small" appearance="outlined" @click=${() => this.decideTriage(task, "deferred")}>Defer</wa-button>
                        <wa-button size="small" variant="danger" appearance="outlined" @click=${() => this.decideTriage(task, "dropped")}>Drop</wa-button>
                      </div>`
                    : html`<span class="muted">Switch to Triage/lead to approve, defer, or drop.</span>`}
                </div>`,
              )}
            </div>
          </div>`
        : nothing}

      <div class="data-panel">
        ${triaged.length === 0
          ? html`<div class="empty-state">No triaged tasks yet.</div>`
          : html`<table class="data-table">
              <thead>
                <tr>
                  <th>Task</th>
                  <th>Kind</th>
                  <th>Priority</th>
                  <th>Risk</th>
                  <th>Confidence</th>
                  <th>Band</th>
                  <th>Decision</th>
                  <th>Reason</th>
                </tr>
              </thead>
              <tbody>
                ${triaged.map(
                  (task) => html`<tr
                    class="clickable"
                    aria-selected=${this.drawer?.kind === "task" && this.drawer.id === task.id}
                    @click=${() => (this.drawer = { kind: "task", id: task.id })}
                  >
                    <td>
                      <div class="wa-stack wa-gap-3xs">
                        <span class="mono muted">${task.id}</span>
                        <span>${task.title}</span>
                      </div>
                    </td>
                    <td class="mono">${task.kind ?? "—"}</td>
                    <td class="mono">${task.priority ?? "—"}</td>
                    <td><wa-tag size="small" variant=${task.risk === "high" ? "danger" : task.risk === "medium" ? "warning" : "success"}>${task.risk ?? "—"}</wa-tag></td>
                    <td class="mono">${task.confidence !== undefined ? `${(task.confidence * 100).toFixed(1)}%` : "—"}</td>
                    <td><wa-tag size="small" variant=${task.triageBand === "auto" ? "success" : "warning"}>${task.triageBand}</wa-tag></td>
                    <td>
                      ${task.triageDecision
                        ? html`<wa-tag size="small" variant=${task.triageDecision === "proceed" ? "success" : task.triageDecision === "dropped" ? "danger" : "neutral"}>${task.triageDecision}</wa-tag>`
                        : html`<span class="muted">pending</span>`}
                    </td>
                    <td class="muted">${task.triageReason ?? "—"}</td>
                  </tr>`,
                )}
              </tbody>
            </table>`}
      </div>
    `;
  }

  // -- Plans view ---------------------------------------------------------------------

  private renderPlansView(): TemplateResult {
    const targetProject = this.project || this.projects[0]?.id || "";
    return html`
      <div class="wa-stack wa-gap-2xs">
        <h1 class="page-title">Plans</h1>
        <p class="page-subtitle">Break high-level project goals into component-scoped tasks via the planner agent.</p>
      </div>
      <kindling-plans
        .me=${this.me}
        .project=${targetProject}
        .story=${this.story}
        .heard=${this.heard}
        .makeup=${this.makeup}
        .turns=${this.hasRole(PLAN_LEAD) ? this.turns.filter((t) => t.role === PLAN_LEAD) : []}
        .opening=${this.hasRole(PLAN_LEAD) ? this.openingOf(PLAN_LEAD) : null}
      ></kindling-plans>
    `;
  }

  // -- Projects view ------------------------------------------------------------------

  private renderProjectsView(): TemplateResult {
    const forgeById = new Map(this.forgeProjects.map((fp) => [fp.project, fp]));
    const canSync = this.hasRole(LEAD) || this.hasRole(OPERATOR);

    return html`
      <div class="wa-split wa-align-items-end">
        <div class="wa-stack wa-gap-2xs">
          <h1 class="page-title">Projects</h1>
          <p class="page-subtitle">Repositories the factory works on: knowledge-base metadata, forge sync grants, task counts, and local checkouts.</p>
        </div>
        <div class="wa-cluster wa-gap-xs">
          ${canSync && this.forgeProjects.length > 0
            ? html`<wa-button size="small" variant="brand" ?disabled=${this.syncing} @click=${() => this.syncForge()}>
                <wa-icon slot="start" name="rotate"></wa-icon>
                ${this.syncing ? "Syncing…" : "Sync forge"}
              </wa-button>`
            : nothing}
          ${this.hasRole(LEAD) || this.hasRole(OPERATOR)
            ? html`<wa-button size="small" appearance="outlined" @click=${() => this.openOnboardDrawer()}>
                <wa-icon slot="start" name="plus"></wa-icon>
                Add project
              </wa-button>`
            : nothing}
        </div>
      </div>

      ${this.renderOnboardProjectDrawer()}

      <div class="data-panel">
        ${this.projects.length === 0
          ? html`<div class="empty-state">No projects registered yet.</div>`
          : html`<table class="data-table">
              <thead>
                <tr>
                  <th>Project</th>
                  <th>Forge</th>
                  <th>Grants</th>
                  <th>Tasks</th>
                  <th>Open</th>
                  <th>Checkout</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                ${this.projects.map((proj) => {
                  const p = proj.properties;
                  const fp = forgeById.get(proj.id);
                  const projTasks = this.allTasks.filter((t) => t.project === proj.id);
                  const openCount = projTasks.filter((t) => t.outcome !== "done" && t.outcome !== "not_done").length;
                  const repo = fp?.repo ?? (typeof p.forge_repo === "string" ? p.forge_repo : undefined);
                  const branch = fp?.branch ?? (typeof p.branch === "string" ? p.branch : undefined);
                  const grants = fp?.grants ?? (Array.isArray(p.grants) ? (p.grants as string[]) : []);
                  const checkout = fp?.checkout ?? (typeof p.checkout === "string" ? p.checkout : undefined);
                  return html`
                    <tr class="clickable" @click=${() => ((this.project = proj.id), (this.view = "board"))}>
                      <td>
                        <div class="wa-stack wa-gap-3xs">
                          <strong>${p.name}</strong>
                          <span class="mono muted">${proj.id}</span>
                        </div>
                      </td>
                      <td class="mono muted">${repo ? `${fp?.provider ? `${fp.provider}:` : ""}${repo} @ ${branch ?? "main"}` : "—"}</td>
                      <td class="mono muted">${grants.length > 0 ? grants.join(",") : "—"}</td>
                      <td class="mono">${projTasks.length}</td>
                      <td class="mono">${openCount}</td>
                      <td class="mono muted">${checkout ?? "—"}</td>
                      <td>
                        ${canSync && fp
                          ? html`<wa-button
                              size="small"
                              appearance="outlined"
                              ?disabled=${this.syncing}
                              @click=${(e: Event) => (e.stopPropagation(), this.syncForge(proj.id))}
                              >Sync</wa-button
                            >`
                          : nothing}
                      </td>
                    </tr>
                  `;
                })}
              </tbody>
            </table>`}
      </div>
    `;
  }

  private toggleDraftGrant(grant: string, enabled: boolean): void {
    const current = new Set(this.draft.grants);
    if (enabled) current.add(grant);
    else current.delete(grant);
    this.draft = { ...this.draft, grants: [...current] };
  }

  private renderOnboardProjectDrawer(): TemplateResult {
    const profiles = this.forgeProfiles?.profiles ?? [];
    const hasProfile = this.draft.forgeProfile !== "";
    const suggestedId =
      this.draft.projectId.trim() ||
      this.draft.project
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "-")
        .replace(/^-|-$/g, "");

    return html`
      <wa-drawer
        class="detail-drawer"
        placement="end"
        light-dismiss
        label="Onboard project"
        ?open=${this.showNewProject}
        @wa-after-hide=${(event: Event) => {
          if (event.target === event.currentTarget && !this.onboarding) this.showNewProject = false;
        }}
      >
        <form class="wa-stack wa-gap-m" @submit=${(event: SubmitEvent) => void this.addProject(event)}>
          <p class="muted">
            Register a repository with Kindling's Workshop, ForgeSync, and Knowledge Base. Host-side forge credentials stay on the server.
          </p>

          <wa-input
            label="Project name *"
            placeholder="Kindling"
            required
            .value=${this.draft.project}
            @input=${(e: Event) => (this.draft = { ...this.draft, project: valueOf(e) })}
          ></wa-input>

          <wa-input
            label="Project ID"
            placeholder=${suggestedId || "kindling"}
            hint="Slug used for branches, workspaces, and KB entity IDs."
            .value=${this.draft.projectId}
            @input=${(e: Event) => (this.draft = { ...this.draft, projectId: valueOf(e) })}
          ></wa-input>

          ${this.forgeProfiles !== null
            ? html`
                <wa-divider></wa-divider>
                <h3 class="section-heading">Forge connection</h3>
                <wa-select
                  label="Forge profile"
                  .value=${this.draft.forgeProfile}
                  @change=${(e: Event) => {
                    const next = valueOf(e);
                    this.draft = {
                      ...this.draft,
                      forgeProfile: next,
                      checkoutMode: next ? this.draft.checkoutMode : "local",
                    };
                  }}
                >
                  <wa-option value="">None (local checkout only)</wa-option>
                  ${profiles.map(
                    (p) =>
                      html`<wa-option value=${p.id}>
                        ${p.id} (${p.provider} · ${p.url}${p.configured ? "" : " · no token"})
                      </wa-option>`,
                  )}
                </wa-select>

                ${hasProfile
                  ? html`
                      <wa-input
                        label="Repository (owner/name) *"
                        placeholder="owner/kindling"
                        required
                        .value=${this.draft.forgeRepo}
                        @input=${(e: Event) => (this.draft = { ...this.draft, forgeRepo: valueOf(e) })}
                      ></wa-input>

                      <div class="wa-cluster wa-gap-m">
                        <wa-input
                          label="Base branch"
                          .value=${this.draft.branch}
                          @input=${(e: Event) => (this.draft = { ...this.draft, branch: valueOf(e) })}
                        ></wa-input>
                        <wa-select
                          label="Auto-PR trigger"
                          .value=${this.draft.prOn}
                          @change=${(e: Event) =>
                            (this.draft = { ...this.draft, prOn: (valueOf(e) as "merged" | "sealed" | "manual") || "merged" })}
                        >
                          <wa-option value="merged">On merged</wa-option>
                          <wa-option value="sealed">On sealed</wa-option>
                          <wa-option value="manual">Manual only</wa-option>
                        </wa-select>
                      </div>

                      <div class="wa-stack wa-gap-xs">
                        <span class="kb-rail-heading">Forge grants</span>
                        <div class="wa-cluster wa-gap-m">
                          ${(["labels", "comment", "push", "pr"] as const).map(
                            (g) => html`
                              <wa-switch
                                ?checked=${this.draft.grants.includes(g)}
                                @change=${(e: Event) => this.toggleDraftGrant(g, Boolean((e.target as HTMLInputElement).checked))}
                              >
                                ${g}
                              </wa-switch>
                            `,
                          )}
                        </div>
                      </div>

                      <wa-switch
                        ?checked=${this.draft.autoTriage}
                        @change=${(e: Event) => (this.draft = { ...this.draft, autoTriage: Boolean((e.target as HTMLInputElement).checked) })}
                      >
                        Auto-triage imported forge issues
                      </wa-switch>
                    `
                  : nothing}

                <wa-divider></wa-divider>
                <h3 class="section-heading">Checkout & execution sandbox</h3>

                ${hasProfile
                  ? html`
                      <wa-select
                        label="Checkout source"
                        .value=${this.draft.checkoutMode}
                        @change=${(e: Event) =>
                          (this.draft = { ...this.draft, checkoutMode: valueOf(e) === "clone" ? "clone" : "local" })}
                      >
                        <wa-option value="clone">Auto-clone into managed checkouts directory</wa-option>
                        <wa-option value="local">Existing local checkout path</wa-option>
                      </wa-select>
                    `
                  : nothing}

                ${!hasProfile || this.draft.checkoutMode === "local"
                  ? html`
                      <wa-input
                        label="Local checkout path"
                        placeholder="/path/to/repo"
                        hint="Existing git checkout directory on the host."
                        .value=${this.draft.checkout}
                        @input=${(e: Event) => (this.draft = { ...this.draft, checkout: valueOf(e) })}
                      ></wa-input>
                    `
                  : nothing}

                <wa-input
                  label="Container image"
                  placeholder=${this.forgeProfiles.default_image ?? "kindling-python:3.13"}
                  hint=${this.forgeProfiles.images.length > 0 ? `Detected images: ${this.forgeProfiles.images.join(", ")}` : "Docker image for worker/check containers."}
                  .value=${this.draft.image}
                  @input=${(e: Event) => (this.draft = { ...this.draft, image: valueOf(e) })}
                ></wa-input>

                <wa-input
                  label="Authoritative check command"
                  placeholder="python -m pytest -q"
                  .value=${this.draft.checkCmd}
                  @input=${(e: Event) => (this.draft = { ...this.draft, checkCmd: valueOf(e) })}
                ></wa-input>

                <wa-input
                  label="Diff-scoped check (optional)"
                  placeholder="python -m pytest -q {test_files}"
                  .value=${this.draft.scopedCheck}
                  @input=${(e: Event) => (this.draft = { ...this.draft, scopedCheck: valueOf(e) })}
                ></wa-input>

                <wa-switch
                  ?checked=${this.draft.syncMakeup}
                  @change=${(e: Event) => (this.draft = { ...this.draft, syncMakeup: Boolean((e.target as HTMLInputElement).checked) })}
                >
                  Auto-import primitives.yaml into Knowledge Base if present
                </wa-switch>
              `
            : nothing}

          <div class="wa-cluster wa-gap-xs">
            <wa-button
              type="submit"
              variant="brand"
              ?disabled=${this.onboarding || this.draft.project.trim() === "" || (hasProfile && this.draft.forgeRepo.trim() === "")}
            >
              ${this.onboarding ? "Onboarding…" : "Onboard project"}
            </wa-button>
            <wa-button type="button" appearance="outlined" ?disabled=${this.onboarding} @click=${() => (this.showNewProject = false)}>
              Cancel
            </wa-button>
          </div>
        </form>
      </wa-drawer>
    `;
  }

  // -- Models view --------------------------------------------------------------------

  private renderModelsView(): TemplateResult {
    const canProbe = this.hasRole(LEAD) || this.hasRole(OPERATOR);
    return html`
      <div class="wa-split wa-align-items-end">
        <div class="wa-stack wa-gap-2xs">
          <h1 class="page-title">Models</h1>
          <p class="page-subtitle">Inference endpoints auto-discovered from mounted agents and decision roles. Probes send real lightweight requests; actor refusals stay degraded until a real turn succeeds.</p>
        </div>
        ${canProbe
          ? html`<wa-button size="small" variant="brand" ?disabled=${this.probing} @click=${() => this.probeModels()}>
              <wa-icon slot="start" name="wave-square"></wa-icon>
              ${this.probing ? "Probing…" : "Probe all"}
            </wa-button>`
          : nothing}
      </div>

      <div class="data-panel">
        ${this.models.length === 0
          ? html`<div class="empty-state">No model endpoints discovered in this deployment.</div>`
          : html`<table class="data-table">
              <thead>
                <tr>
                  <th>Kind</th>
                  <th>Model</th>
                  <th>Endpoint</th>
                  <th>Status</th>
                  <th>Probe</th>
                  <th>Latency</th>
                  <th>Roles</th>
                  <th>Actor Error</th>
                </tr>
              </thead>
              <tbody>
                ${this.models.map(
                  (m) => html`<tr>
                    <td><wa-tag size="small" variant="neutral">${m.kind}</wa-tag></td>
                    <td class="mono">${m.model}</td>
                    <td class="mono muted">${m.url}</td>
                    <td><wa-tag size="small" variant=${HEALTH_VARIANT[m.status]}>${m.status}</wa-tag></td>
                    <td class="mono muted">${m.probe_class}${m.probe_detail ? ` (${m.probe_detail})` : ""}</td>
                    <td class="mono">${m.latency_ms !== null ? `${m.latency_ms}ms` : "—"}</td>
                    <td class="mono muted">${m.roles.join(", ") || "—"}</td>
                    <td class="muted">${m.actor_error ? html`<span class="text-danger">${m.actor_error}</span>` : "—"}</td>
                  </tr>`,
                )}
              </tbody>
            </table>`}
      </div>
    `;
  }

  // -- Architecture view --------------------------------------------------------------

  private renderArchitectureView(): TemplateResult {
    const makeup = this.makeup;
    return html`
      <div class="wa-stack wa-gap-2xs">
        <h1 class="page-title">Architecture</h1>
        <p class="page-subtitle">Components, design docs, and decision records imported into the knowledge base via <span class="mono">python -m kindling.makeup</span>.</p>
      </div>
      ${makeup === null || makeup.components.length === 0
        ? html`<div class="inspector-card empty-state">No architecture components imported for this project yet.</div>`
        : html`<div class="wa-stack wa-gap-m">
            ${makeup.components.map((component) => this.renderComponentCard(component))}
          </div>`}
    `;
  }

  private renderComponentCard(component: Component): TemplateResult {
    return html`
      <div class="inspector-card wa-stack wa-gap-s">
        <div class="wa-split wa-align-items-center wa-gap-s">
          <div class="wa-cluster wa-gap-xs wa-align-items-center">
            <h3 class="section-heading">${component.name}</h3>
            ${component.group ? html`<wa-tag size="small" variant="neutral">${component.group}</wa-tag>` : nothing}
          </div>
          <wa-button size="small" appearance="plain" @click=${() => this.openInKb("Component", component.id)}>
            <wa-icon slot="start" name="database"></wa-icon>
            Open in KB
          </wa-button>
        </div>
        ${component.summary ? html`<p class="muted">${component.summary}</p>` : nothing}
        ${component.documents.map(
          (doc) => html`
            <wa-details summary=${`${doc.title} (${doc.path}${doc.kind === "decision" ? " · ADR" : ""})`} @wa-show=${(event: Event) => this.openDoc(event, doc)}>
              <div class="wa-stack wa-gap-s">
                ${(this.read.get(doc.id) ?? []).map(
                  (section) => html`<div class="wa-stack wa-gap-2xs">
                    <strong>${section.heading}</strong>
                    <pre class="code-block">${section.text}</pre>
                  </div>`,
                )}
              </div>
            </wa-details>
          `,
        )}
      </div>
    `;
  }

  // -- Merge Queue view ---------------------------------------------------------------

  private async enqueueTask(task: Task): Promise<void> {
    await this.act(async () => {
      const res = await api.integrateEnqueue(task.project, task.id, task.commit || undefined, true);
      this.flashNotice(res.batch_id ? `Enqueued ${task.id} and opened batch ${res.batch_id}.` : `Enqueued ${task.id} into ${task.project} merge train.`);
    });
  }

  private async flushQueue(): Promise<void> {
    this.flushing = true;
    try {
      await this.act(async () => {
        const res = await api.integrateFlush(this.project || undefined);
        this.flashNotice(res.started.length > 0 ? `Started batches: ${res.started.join(", ")}.` : "No queued items ready to flush.");
      });
    } finally {
      this.flushing = false;
    }
  }

  private async reviewBatch(batchId: string, approve: boolean, resolvedCommit: string): Promise<void> {
    const turn = this.turns.find((t) => t.keys.batchId === batchId);
    if (!turn) return;
    const msg = approve ? "ApproveResolution" : "RejectResolution";
    const template = turn.templates.find((t) => t.message === msg);
    if (!template) return;
    const values = approve ? { takenCommit: resolvedCommit } : { dropReason: this.draft.fix.trim() || "Rejected by reviewer" };
    await this.act(
      () => api.send(template, values),
      approve ? `Approved conflict resolution for ${batchId}.` : `Rejected conflict resolution for ${batchId}.`,
    );
  }

  private renderQueueView(): TemplateResult {
    const canWrite = this.hasRole(LEAD) || this.hasRole(INTEGRATE_LEAD) || this.hasRole(OPERATOR);
    const isIntegrateReviewer = this.hasRole(INTEGRATE_REVIEWER);
    const items = Object.values(this.queue?.projects ?? {}).flat();
    const batches = [...(this.queue?.batches ?? [])].reverse();
    const badgeOf = (status: string): string => {
      if (status === "landed") return "success";
      if (status === "failed") return "danger";
      if (status === "resolving" || status === "in_review" || status === "split") return "warning";
      return "brand";
    };

    return html`
      <div class="wa-split wa-align-items-end">
        <div class="wa-stack wa-gap-2xs">
          <h1 class="page-title">Merge Queue</h1>
          <p class="page-subtitle">Disjoint-file merge train, automatic bisection on semantic failure, and agent conflict resolution with mandatory review.</p>
        </div>
        <div class="wa-cluster wa-gap-xs">
          ${canWrite
            ? html`<wa-button size="small" variant="brand" ?disabled=${this.flushing} @click=${() => this.flushQueue()}>
                <wa-icon slot="start" name="play"></wa-icon>
                ${this.flushing ? "Flushing…" : "Flush queue"}
              </wa-button>`
            : nothing}
          <wa-button size="small" appearance="outlined" @click=${() => void this.readAll()}>
            <wa-icon slot="start" name="rotate"></wa-icon>
            Refresh
          </wa-button>
        </div>
      </div>

      <div class="wa-stack wa-gap-m">
        <h2 class="section-heading">Integration batches (${batches.length})</h2>
        <div class="data-panel">
          ${batches.length === 0
            ? html`<div class="empty-state">No integration batches recorded yet.</div>`
            : html`<table class="data-table">
                <thead>
                  <tr>
                    <th>Batch</th>
                    <th>Project</th>
                    <th>Tasks</th>
                    <th>Status</th>
                    <th>Check</th>
                    <th>Result / Action</th>
                  </tr>
                </thead>
                <tbody>
                  ${batches.map((b) => {
                    const checkVal = b.resolved_check ?? b.check;
                    const isSelected = this.drawer?.kind === "batch" && this.drawer.id === b.batch_id;
                    const summary = b.merge_sha
                      ? `merge ${b.merge_sha.slice(0, 12)}`
                      : b.split_left.length > 0 || b.split_right.length > 0
                        ? `split L:[${b.split_left.join(",")}] · R:[${b.split_right.join(",")}]`
                        : b.conflict_task
                          ? `conflict: ${b.conflict_task}${b.conflict_files.length ? ` (${b.conflict_files.join(", ")})` : ""}`
                          : b.reason ?? "—";
                    return html`<tr class="clickable" aria-selected=${isSelected} @click=${() => (this.drawer = { kind: "batch", id: b.batch_id })}>
                      <td class="mono">${b.batch_id}</td>
                      <td>${b.project}</td>
                      <td class="mono">${b.task_ids.join(", ")}</td>
                      <td><wa-tag size="small" variant=${badgeOf(b.status)}>${b.status}</wa-tag></td>
                      <td>
                        ${checkVal
                          ? html`<wa-tag size="small" variant=${checkVal === "passed" ? "success" : checkVal === "failed" ? "danger" : "neutral"}>${checkVal}</wa-tag>`
                          : html`<span class="muted">—</span>`}
                      </td>
                      <td class=${b.reason ? "text-danger" : "mono muted"}>${summary}</td>
                    </tr>`;
                  })}
                </tbody>
              </table>`}
        </div>

        <h2 class="section-heading">Queued &amp; tracked tasks (${items.length})</h2>
        <div class="data-panel">
          ${items.length === 0
            ? html`<div class="empty-state">No tasks in the merge queue.</div>`
            : html`<table class="data-table">
                <thead>
                  <tr>
                    <th>Task</th>
                    <th>Project</th>
                    <th>Commit</th>
                    <th>Touched files</th>
                    <th>Status</th>
                    <th>Batch</th>
                    <th>Outcome</th>
                  </tr>
                </thead>
                <tbody>
                  ${items.map((it) => {
                    const openTarget = (): void => {
                      if (this.board?.task(it.task_id)) {
                        this.drawer = { kind: "task", id: it.task_id };
                      } else if (it.batch_id) {
                        this.drawer = { kind: "batch", id: it.batch_id };
                      }
                    };
                    return html`<tr class="clickable" @click=${openTarget}>
                      <td class="mono">${it.task_id}</td>
                      <td>${it.project}</td>
                      <td class="mono">${it.commit.slice(0, 10)}</td>
                      <td class="mono muted">${it.touched_files.slice(0, 4).join(", ") || "—"}</td>
                      <td><wa-tag size="small" variant=${badgeOf(it.status)}>${it.status}</wa-tag></td>
                      <td class="mono">${it.batch_id ?? "—"}</td>
                      <td>${it.merge_sha ? html`<span class="mono">${it.merge_sha.slice(0, 12)}</span>` : it.reason ? html`<span class="text-danger">${it.reason}</span>` : html`<span class="muted">—</span>`}</td>
                    </tr>`;
                  })}
                </tbody>
              </table>`}
        </div>
      </div>
    `;
  }

  private renderBatchInspectorBody(b: BatchSummary): TemplateResult {
    const isIntegrateReviewer = this.hasRole(INTEGRATE_REVIEWER);
    const checkVal = b.resolved_check ?? b.check;
    const badgeOf = (status: string): string => {
      if (status === "landed") return "success";
      if (status === "failed") return "danger";
      if (status === "resolving" || status === "in_review" || status === "split") return "warning";
      return "brand";
    };

    return html`
      <div class="wa-stack wa-gap-m">
        <div class="wa-cluster wa-gap-xs wa-align-items-center">
          <wa-tag size="small" variant=${badgeOf(b.status)}>${b.status}</wa-tag>
          ${checkVal
            ? html`<wa-tag size="small" variant=${checkVal === "passed" ? "success" : checkVal === "failed" ? "danger" : "neutral"}>check: ${checkVal}</wa-tag>`
            : nothing}
          <span class="mono muted">${b.project} · ${b.target_branch}</span>
        </div>

        <div class="action-box wa-stack wa-gap-xs">
          <div class="wa-split">
            <span class="muted">Tasks</span>
            <span class="mono">${b.task_ids.join(", ")}</span>
          </div>
          <div class="wa-split">
            <span class="muted">Base SHA</span>
            <span class="mono">${b.base_sha.slice(0, 12)}</span>
          </div>
          ${b.merge_sha
            ? html`<div class="wa-split">
                <span class="muted">Merge SHA</span>
                <span class="mono">${b.merge_sha.slice(0, 12)}</span>
              </div>`
            : nothing}
          ${b.conflict_files.length > 0
            ? html`<div class="wa-split">
                <span class="muted">Conflict files</span>
                <span class="mono">${b.conflict_files.join(", ")}</span>
              </div>`
            : nothing}
          ${b.split_left.length > 0 || b.split_right.length > 0
            ? html`<div class="wa-split">
                <span class="muted">Split</span>
                <span class="mono">L:[${b.split_left.join(",")}] · R:[${b.split_right.join(",")}]</span>
              </div>`
            : nothing}
        </div>

        ${b.status === "in_review" && b.resolved_commit
          ? html`<div class="action-box wa-stack wa-gap-s">
              <span class="health-label">Resolution Review</span>
              ${isIntegrateReviewer
                ? html`<div class="wa-cluster wa-gap-xs">
                    <wa-button size="small" variant="success" @click=${() => this.reviewBatch(b.batch_id, true, b.resolved_commit!)}>Approve resolution</wa-button>
                    <wa-button size="small" variant="danger" appearance="outlined" @click=${() => this.reviewBatch(b.batch_id, false, b.resolved_commit!)}>Reject resolution</wa-button>
                  </div>`
                : this.me?.roles.includes(INTEGRATE_REVIEWER)
                  ? html`<wa-button size="small" variant="warning" appearance="outlined" @click=${() => this.switchRole(INTEGRATE_REVIEWER)}>Switch to Integrate/reviewer</wa-button>`
                  : html`<span class="muted">Waiting for Integrate/reviewer approval.</span>`}
            </div>`
          : nothing}

        ${b.reason
          ? html`<wa-callout variant="danger">
              <wa-icon slot="icon" name="circle-exclamation"></wa-icon>
              ${b.reason}
            </wa-callout>`
          : nothing}

        ${b.conflict_reason
          ? html`<div class="wa-stack wa-gap-xs">
              <span class="health-label">Conflict detail</span>
              <pre class="code-block">${b.conflict_reason}</pre>
            </div>`
          : nothing}

        ${b.resolution_summary
          ? html`<div class="wa-stack wa-gap-xs">
              <span class="health-label">Resolution summary</span>
              <p class="muted">${b.resolution_summary}</p>
            </div>`
          : nothing}

        ${b.conflict_task
          ? html`<div class="wa-stack wa-gap-s">
              <span class="health-label">Agent Runs</span>
              <kindling-trajectory .role=${INTEGRATE_RESOLVER} .keys=${{ batchId: b.batch_id }}></kindling-trajectory>
              <kindling-trajectory .role=${INTEGRATE_REVIEWER} .keys=${{ batchId: b.batch_id }}></kindling-trajectory>
            </div>`
          : nothing}
      </div>
    `;
  }

  // -- Operations view ----------------------------------------------------------------

  private renderOperationsView(): TemplateResult {
    const isOp = this.hasRole(OPERATOR);
    return html`
      <div class="wa-stack wa-gap-2xs">
        <h1 class="page-title">Operations</h1>
        <p class="page-subtitle">Deployment plugins, parked protocol turns, and log consumer progress.</p>
      </div>

      ${isOp
        ? html`<div class="wa-stack wa-gap-l">
            <div class="wa-stack wa-gap-s">
              <h2 class="section-heading">Plugins</h2>
              <kindling-parts></kindling-parts>
            </div>
            <div class="workspace-split">
              <div class="inspector-card wa-stack wa-gap-s">
                <h3 class="section-heading">Parked turns (${this.parked.length})</h3>
                ${this.parked.length === 0
                  ? html`<p class="muted">None.</p>`
                  : html`<ul class="timeline-list">
                      ${this.parked.map(
                        (turn) => html`<li class="timeline-item wa-stack wa-gap-xs">
                          <div class="wa-split wa-align-items-center">
                            <strong class="mono">${turn.role} ${JSON.stringify(turn.keys)}</strong>
                            <wa-button size="small" variant="warning" @click=${() => this.release(turn)}>Release</wa-button>
                          </div>
                          <span class="text-danger">${turn.error}: ${turn.why} (${turn.reason}, attempts=${turn.attempts})</span>
                        </li>`,
                      )}
                    </ul>`}
              </div>

              <div class="inspector-card wa-stack wa-gap-s">
                <h3 class="section-heading">Log consumers (${this.consumers.length})</h3>
                ${this.consumers.length === 0
                  ? html`<p class="muted">None attached.</p>`
                  : html`<ul class="timeline-list">
                      ${this.consumers.map(
                        (con) => html`<li class="timeline-item wa-stack wa-gap-xs">
                          <div class="wa-split wa-align-items-center">
                            <strong class="mono">${con.name}</strong>
                            <span class="mono muted">${con.offset} / ${con.end} (lag ${con.end - con.offset})</span>
                          </div>
                          ${con.set_aside.length > 0
                            ? html`<div class="wa-stack wa-gap-2xs">
                                ${con.set_aside.map((sa) => html`<span class="text-danger mono">@${sa.offset} ${sa.error}: ${sa.why}</span>`)}
                                <wa-button size="small" appearance="outlined" @click=${() => this.retry(con.name)}>Retry set-aside</wa-button>
                              </div>`
                            : html`<span class="muted">No set-aside entries.</span>`}
                        </li>`,
                      )}
                    </ul>`}
              </div>
            </div>
          </div>`
        : html`<wa-callout variant="neutral">Sign in as <strong>operator</strong> (oscar) to view deployment plugins, release parked turns, and retry consumers.</wa-callout>`}
    `;
  }
}

function shortModel(name: string): string {
  return name.length > 22 ? name.slice(0, 22) + "…" : name;
}
