// Ontology-driven Knowledge Base viewer and CRUD editor (<kindling-knowledge>).

import { LitElement, html, nothing, type PropertyValues, type TemplateResult } from "lit";
import { customElement, property, state } from "lit/decorators.js";

import {
  api,
  type Entity,
  type EntityVersion,
  type Json,
  type Link,
  type Me,
  type Ontology,
  type OntologyEntityType,
  type OntologyEnumValue,
  type OntologyProperty,
  type OntologyRelationship,
  type Ref,
  type SearchHit,
} from "./api";

const MEMORY_TYPES = new Set(["Convention", "AcceptanceCriterion", "PassNote", "Component"]);
const MEDALLION_TYPES = new Set(["Component", "Document", "Section", "Convention", "PassNote"]);
const PAGE_SIZE = 100;

const SUMMARY_PRIORITY = [
  "name",
  "title",
  "heading",
  "summary",
  "statement",
  "tier",
  "status",
  "kind",
  "priority",
  "outcome",
  "path",
  "group",
  "source",
  "attempt",
  "position",
  "completed",
];

const LONG_TEXT_FIELDS = new Set([
  "brief",
  "spec",
  "patch",
  "text",
  "statement",
  "dead_ends",
  "completed",
  "remaining",
  "fix",
  "evidence",
  "summary",
  "reason",
  "triage_reason",
  "check",
  "source",
]);

interface LinkOption {
  key: string;
  direction: "out" | "in";
  rel: OntologyRelationship;
  peerType: string;
  label: string;
}

function valueOf(event: Event): string {
  return String((event.target as HTMLInputElement).value ?? "");
}

function checkedOf(event: Event): boolean {
  return Boolean((event.target as HTMLInputElement).checked);
}

function truncate(text: string, max = 96): string {
  const clean = text.replace(/\s+/g, " ").trim();
  return clean.length > max ? clean.slice(0, max - 1) + "…" : clean;
}

function tagVariant(value: string): string {
  switch (value) {
    case "done":
    case "passed":
    case "active":
    case "proceed":
    case "low":
    case "auto":
      return "success";
    case "failed":
    case "not_done":
    case "dropped":
    case "high":
    case "P0":
    case "pitfall":
    case "deprecated":
    case "revoked":
    case "superseded":
    case "expired":
      return "danger";
    case "gold":
    case "pending":
    case "fixes":
    case "medium":
    case "P1":
    case "escalated":
    case "invariant":
    case "proposed":
    case "hitl":
      return "warning";
    case "silver":
    case "convention":
    case "feature":
    case "test":
    case "command":
    case "decision":
      return "brand";
    case "bronze":
    default:
      return "neutral";
  }
}

function entityLabel(entity: Entity): string {
  for (const key of ["name", "title", "heading", "summary", "statement", "path"]) {
    const val = entity.properties[key];
    if (typeof val === "string" && val.trim() !== "") return truncate(val, 64);
  }
  return "";
}

function formatCell(value: unknown): string {
  if (value === undefined || value === null) return "—";
  if (typeof value === "string") return truncate(value, 84);
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") return String(value);
  if (Array.isArray(value)) return `${value.length} item${value.length === 1 ? "" : "s"}`;
  return truncate(JSON.stringify(value), 64);
}

@customElement("kindling-knowledge")
export class KindlingKnowledge extends LitElement {
  @property({ attribute: false }) me: Me | null = null;
  @property({ attribute: false }) focusRef: Ref | null = null;

  @state() private ontology: Ontology | null = null;
  @state() private scopes = new Set<string>();
  @state() private selectedType = "";
  @state() private entitiesByType = new Map<string, Entity[]>();
  @state() private versionsByKey = new Map<string, EntityVersion>();
  @state() private loading = false;
  @state() private errorBanner = "";
  @state() private noticeBanner = "";

  @state() private searchQuery = "";
  @state() private searchScope: "all" | "type" = "all";
  @state() private tierFilter: "all" | "gold" | "silver" | "bronze" = "all";
  @state() private searchHits: SearchHit[] | null = null;
  @state() private searching = false;
  @state() private medallionBusy = false;
  @state() private groundingInput = "";

  @state() private drawerMode: "closed" | "edit" | "create" = "closed";
  @state() private activeType = "";
  @state() private activeEntity: Entity | null = null;
  @state() private formValues: Record<string, string | boolean | undefined> = {};
  @state() private jsonErrors: Record<string, string> = {};
  @state() private saving = false;
  @state() private drawerError = "";
  @state() private drawerNotice = "";

  @state() private outgoingLinks: Link[] = [];
  @state() private incomingLinks: Link[] = [];
  @state() private loadingLinks = false;
  @state() private entityHistory: EntityVersion[] = [];
  @state() private loadingHistory = false;
  @state() private linkBusy = false;
  @state() private newLinkKey = "";
  @state() private newLinkPeerId = "";

  @state() private confirmDelete: { entity: Entity; linkCount: number | null } | null = null;
  @state() private deleting = false;

  private lastAuthKey = "";
  private lastFocusKey = "";
  private searchTimer?: number;
  private noticeTimer?: number;

  protected createRenderRoot(): HTMLElement {
    return this;
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.lastAuthKey = this.authKey();
    void this.loadAll();
  }

  disconnectedCallback(): void {
    if (this.searchTimer !== undefined) window.clearTimeout(this.searchTimer);
    if (this.noticeTimer !== undefined) window.clearTimeout(this.noticeTimer);
    super.disconnectedCallback();
  }

  protected updated(changed: PropertyValues<this>): void {
    if (changed.has("me")) {
      const nextKey = this.authKey();
      if (nextKey !== this.lastAuthKey) {
        this.lastAuthKey = nextKey;
        void this.loadAll();
      }
    }
    if (changed.has("focusRef") && this.focusRef !== null) {
      const key = `${this.focusRef.type}:${this.focusRef.id}`;
      if (key !== this.lastFocusKey) {
        this.lastFocusKey = key;
        void this.openRef(this.focusRef);
      }
    }
  }

  private authKey(): string {
    return this.me ? `${this.me.principal}:${this.me.role}` : "";
  }

  private flashNotice(message: string): void {
    this.noticeBanner = message;
    if (this.noticeTimer !== undefined) window.clearTimeout(this.noticeTimer);
    this.noticeTimer = window.setTimeout(() => {
      this.noticeBanner = "";
      this.noticeTimer = undefined;
    }, 4500);
  }

  // -- Scope helpers ------------------------------------------------------------------

  private canRead(type: string): boolean {
    return this.scopes.has(`${type}:read`) || this.scopes.has("*:read") || this.scopes.has("*");
  }

  private canWrite(type: string): boolean {
    return this.scopes.has(`${type}:write`) || this.scopes.has("*:write") || this.scopes.has("*");
  }

  private canEditLink(sourceType: string, targetType: string): boolean {
    return this.canWrite(sourceType) && this.canRead(targetType);
  }

  private schemaOf(type: string): OntologyEntityType | undefined {
    return this.ontology?.entity_types.find((t) => t.label === type);
  }

  private enumOf(typeName: string): OntologyEnumValue[] | undefined {
    return this.ontology?.enumerations[typeName];
  }

  // -- Data loading -------------------------------------------------------------------

  private async fetchAllEntities(type: string): Promise<Entity[]> {
    const all: Entity[] = [];
    for (let offset = 0; ; offset += PAGE_SIZE) {
      const page = await api.entities(type, { limit: String(PAGE_SIZE), offset: String(offset) });
      all.push(...page);
      if (page.length < PAGE_SIZE) break;
    }
    return all;
  }

  private async loadAll(): Promise<void> {
    this.loading = true;
    this.errorBanner = "";
    try {
      const [ontology, scopeList] = await Promise.all([api.ontology(), api.scopes()]);
      this.ontology = ontology;
      this.scopes = new Set(scopeList);

      const readable = ontology.entity_types.filter((t) => this.canRead(t.label));
      const errors: string[] = [];
      const versionMap = new Map<string, EntityVersion>();
      const entries = await Promise.all(
        readable.map(async (t): Promise<[string, Entity[]]> => {
          try {
            const [items, versions] = await Promise.all([
              this.fetchAllEntities(t.label),
              MEDALLION_TYPES.has(t.label)
                ? api.entityVersions(t.label, { limit: 200 }).catch(() => [] as EntityVersion[])
                : Promise.resolve([] as EntityVersion[]),
            ]);
            for (const v of versions) {
              versionMap.set(`${v.type}:${v.id}`, v);
            }
            return [t.label, items];
          } catch (error) {
            errors.push(`${t.label}: ${error instanceof Error ? error.message : String(error)}`);
            return [t.label, []];
          }
        }),
      );
      this.entitiesByType = new Map(entries);
      this.versionsByKey = versionMap;
      if (errors.length > 0) {
        this.errorBanner = errors.join(" · ");
      }

      if (!readable.some((t) => t.label === this.selectedType)) {
        const nonEmpty = readable.filter((t) => (this.entitiesByType.get(t.label)?.length ?? 0) > 0);
        const preferred =
          nonEmpty.find((t) => t.label === "Convention") ??
          nonEmpty[0] ??
          readable.find((t) => t.label === "Convention") ??
          readable[0];
        this.selectedType = preferred?.label ?? "";
      }

      if (this.focusRef !== null && `${this.focusRef.type}:${this.focusRef.id}` !== this.lastFocusKey) {
        this.lastFocusKey = `${this.focusRef.type}:${this.focusRef.id}`;
        await this.openRef(this.focusRef);
      } else if (this.drawerMode === "edit" && this.activeEntity !== null) {
        const refreshed = this.entitiesByType.get(this.activeEntity.type)?.find((e) => e.id === this.activeEntity?.id);
        if (refreshed) {
          this.activeEntity = refreshed;
          this.populateForm(refreshed);
        }
      }
    } catch (error) {
      this.errorBanner = error instanceof Error ? error.message : String(error);
    } finally {
      this.loading = false;
    }
  }

  private async reloadType(type: string): Promise<void> {
    if (!this.canRead(type)) return;
    try {
      const items = await this.fetchAllEntities(type);
      const next = new Map(this.entitiesByType);
      next.set(type, items);
      this.entitiesByType = next;
    } catch (error) {
      this.errorBanner = error instanceof Error ? error.message : String(error);
    }
  }

  // -- Search -------------------------------------------------------------------------

  private onSearchInput(value: string): void {
    this.searchQuery = value;
    if (this.searchTimer !== undefined) window.clearTimeout(this.searchTimer);
    const trimmed = value.trim();
    if (trimmed.length < 3) {
      this.searchHits = null;
      this.searching = false;
      return;
    }
    this.searchTimer = window.setTimeout(() => {
      void this.runSearch(trimmed);
    }, 240);
  }

  private async runSearch(queryText: string): Promise<void> {
    this.searching = true;
    this.errorBanner = "";
    try {
      const hits = await api.searchKnowledge(queryText, {
        type: this.searchScope === "type" && this.selectedType ? this.selectedType : undefined,
        limit: 40,
        least: 0.35,
      });
      if (this.searchQuery.trim() === queryText) {
        this.searchHits = hits;
      }
    } catch (error) {
      this.errorBanner = error instanceof Error ? error.message : String(error);
    } finally {
      this.searching = false;
    }
  }

  private clearSearch(): void {
    this.searchQuery = "";
    this.searchHits = null;
    this.searching = false;
  }

  // -- Inspector / Editor drawer ------------------------------------------------------

  private populateForm(entity: Entity | null): void {
    const schema = this.schemaOf(this.activeType);
    const values: Record<string, string | boolean | undefined> = {};
    if (schema) {
      for (const prop of schema.properties) {
        const raw = entity?.properties[prop.name];
        if (raw === undefined || raw === null) {
          values[prop.name] = prop.type === "boolean" ? undefined : "";
        } else if (prop.type === "boolean") {
          values[prop.name] = Boolean(raw);
        } else if (prop.type === "json") {
          values[prop.name] = JSON.stringify(raw, null, 2);
        } else {
          values[prop.name] = String(raw);
        }
      }
    }
    this.formValues = values;
    this.jsonErrors = {};
    this.drawerError = "";
    this.drawerNotice = "";
  }

  private openCreate(type: string): void {
    this.activeType = type;
    this.activeEntity = null;
    this.drawerMode = "create";
    this.outgoingLinks = [];
    this.incomingLinks = [];
    this.newLinkKey = "";
    this.newLinkPeerId = "";
    this.populateForm(null);
  }

  private async openEntity(entity: Entity): Promise<void> {
    this.activeType = entity.type;
    this.activeEntity = entity;
    this.drawerMode = "edit";
    this.newLinkKey = "";
    this.newLinkPeerId = "";
    this.populateForm(entity);
    await this.loadLinks(entity);
  }

  private async openRef(ref: Ref): Promise<void> {
    if (!this.ontology) return;
    if (this.canRead(ref.type)) {
      this.selectedType = ref.type;
    }
    try {
      const fresh = await api.entity(ref.type, ref.id);
      await this.openEntity(fresh);
    } catch (error) {
      const cached = this.entitiesByType.get(ref.type)?.find((e) => e.id === ref.id);
      if (cached) {
        await this.openEntity(cached);
      } else {
        this.errorBanner = error instanceof Error ? error.message : String(error);
      }
    }
    this.dispatchEvent(new CustomEvent("kb-focus-consumed", { bubbles: true, composed: true }));
  }

  private closeDrawer(): void {
    this.drawerMode = "closed";
    this.activeEntity = null;
    this.entityHistory = [];
    this.drawerError = "";
    this.drawerNotice = "";
  }

  private async loadLinks(entity: Entity): Promise<void> {
    this.loadingLinks = true;
    this.loadingHistory = true;
    try {
      const [outgoing, incoming, history] = await Promise.all([
        api.links({ source_type: entity.type, source_id: entity.id }),
        api.links({ target_type: entity.type, target_id: entity.id }),
        api.entityHistory(entity.type, entity.id).catch(() => [] as EntityVersion[]),
      ]);
      this.outgoingLinks = outgoing;
      this.incomingLinks = incoming;
      this.entityHistory = history;
    } catch (error) {
      this.drawerError = error instanceof Error ? error.message : String(error);
    } finally {
      this.loadingLinks = false;
      this.loadingHistory = false;
    }
  }

  private updateField(prop: OntologyProperty, value: string | boolean | undefined): void {
    this.formValues = { ...this.formValues, [prop.name]: value };
    this.drawerNotice = "";
    if (prop.type === "json") {
      const text = typeof value === "string" ? value.trim() : "";
      const nextErrors = { ...this.jsonErrors };
      if (text === "") {
        delete nextErrors[prop.name];
      } else {
        try {
          JSON.parse(text);
          delete nextErrors[prop.name];
        } catch (err) {
          nextErrors[prop.name] = err instanceof Error ? err.message : "Invalid JSON";
        }
      }
      this.jsonErrors = nextErrors;
    }
  }

  private coerceValue(prop: OntologyProperty, raw: string | boolean | undefined): { empty: boolean; value: unknown; error?: string } {
    if (prop.type === "boolean") {
      if (raw === undefined) return { empty: true, value: null };
      return { empty: false, value: Boolean(raw) };
    }
    const text = typeof raw === "string" ? raw : "";
    if (text.trim() === "") {
      return { empty: true, value: null };
    }
    if (prop.type === "integer") {
      if (!/^-?\d+$/.test(text.trim())) {
        return { empty: false, value: null, error: `'${prop.name}' must be an integer.` };
      }
      return { empty: false, value: Number.parseInt(text.trim(), 10) };
    }
    if (prop.type === "float") {
      const parsed = Number(text.trim());
      if (!Number.isFinite(parsed)) {
        return { empty: false, value: null, error: `'${prop.name}' must be a valid number.` };
      }
      return { empty: false, value: parsed };
    }
    if (prop.type === "json") {
      try {
        return { empty: false, value: JSON.parse(text) };
      } catch (err) {
        return { empty: false, value: null, error: `'${prop.name}' is not valid JSON: ${err instanceof Error ? err.message : String(err)}` };
      }
    }
    return { empty: false, value: text };
  }

  private async saveForm(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const schema = this.schemaOf(this.activeType);
    if (!schema || !this.canWrite(this.activeType)) return;
    if (Object.keys(this.jsonErrors).length > 0) {
      this.drawerError = "Fix JSON syntax errors before saving.";
      return;
    }

    const identityProp = schema.properties.find((p) => p.identity);
    if (!identityProp) {
      this.drawerError = `No identity property defined for ${schema.label}.`;
      return;
    }

    this.saving = true;
    this.drawerError = "";
    this.drawerNotice = "";

    try {
      if (this.drawerMode === "create") {
        const id = String(this.formValues[identityProp.name] ?? "").trim();
        if (!id) {
          this.drawerError = `'${identityProp.name}' is required.`;
          return;
        }
        const payload: Json = { [identityProp.name]: id };
        for (const prop of schema.properties) {
          if (prop.identity) continue;
          const coerced = this.coerceValue(prop, this.formValues[prop.name]);
          if (coerced.error) {
            this.drawerError = coerced.error;
            return;
          }
          if (coerced.empty) {
            if (prop.required) {
              this.drawerError = `'${prop.name}' is required.`;
              return;
            }
            continue;
          }
          payload[prop.name] = coerced.value;
        }
        const created = await api.put(schema.label, id, payload);
        this.upsertCached(created);
        this.selectedType = schema.label;
        this.activeEntity = created;
        this.drawerMode = "edit";
        this.populateForm(created);
        this.drawerNotice = `Created ${created.type} '${created.id}'.`;
        this.flashNotice(`Created ${created.type} '${created.id}'.`);
        await this.loadLinks(created);
      } else if (this.drawerMode === "edit" && this.activeEntity !== null) {
        const existing = this.activeEntity;
        const patch: Json = {};
        for (const prop of schema.properties) {
          if (prop.identity) continue;
          const coerced = this.coerceValue(prop, this.formValues[prop.name]);
          if (coerced.error) {
            this.drawerError = coerced.error;
            return;
          }
          const prev = existing.properties[prop.name];
          const prevUnset = prev === undefined || prev === null;
          if (coerced.empty) {
            if (prop.required) {
              this.drawerError = `'${prop.name}' is required.`;
              return;
            }
            if (!prevUnset) {
              patch[prop.name] = null;
            }
          } else {
            const changed =
              prop.type === "json"
                ? JSON.stringify(prev) !== JSON.stringify(coerced.value)
                : prev !== coerced.value;
            if (changed) {
              patch[prop.name] = coerced.value;
            }
          }
        }
        if (Object.keys(patch).length === 0) {
          this.drawerNotice = "No changes to save.";
          return;
        }
        const updated = await api.patchEntity(existing.type, existing.id, patch);
        this.upsertCached(updated);
        this.activeEntity = updated;
        this.populateForm(updated);
        this.drawerNotice = "Saved changes.";
        this.flashNotice(`Updated ${updated.type} '${updated.id}'.`);
        this.entityHistory = await api.entityHistory(updated.type, updated.id).catch(() => this.entityHistory);
      }
    } catch (error) {
      this.drawerError = error instanceof Error ? error.message : String(error);
    } finally {
      this.saving = false;
    }
  }

  private upsertCached(entity: Entity): void {
    const next = new Map(this.entitiesByType);
    const list = [...(next.get(entity.type) ?? [])];
    const index = list.findIndex((item) => item.id === entity.id);
    if (index >= 0) {
      list[index] = entity;
    } else {
      list.unshift(entity);
    }
    next.set(entity.type, list);
    this.entitiesByType = next;
  }

  private removeCached(type: string, id: string): void {
    const next = new Map(this.entitiesByType);
    const list = (next.get(type) ?? []).filter((item) => item.id !== id);
    next.set(type, list);
    this.entitiesByType = next;
    if (this.searchHits !== null) {
      this.searchHits = this.searchHits.filter((hit) => !(hit.entity.type === type && hit.entity.id === id));
    }
  }

  // -- Links CRUD ---------------------------------------------------------------------

  private linkOptionsFor(type: string): LinkOption[] {
    const rels = this.ontology?.relationships ?? [];
    const options: LinkOption[] = [];
    for (const rel of rels) {
      if (rel.source === type && this.canEditLink(rel.source, rel.target)) {
        options.push({
          key: `out|${rel.type}|${rel.target}`,
          direction: "out",
          rel,
          peerType: rel.target,
          label: `${rel.type} → ${rel.target}`,
        });
      }
      if (rel.target === type && this.canEditLink(rel.source, rel.target)) {
        options.push({
          key: `in|${rel.type}|${rel.source}`,
          direction: "in",
          rel,
          peerType: rel.source,
          label: `${rel.source} → ${rel.type} → this`,
        });
      }
    }
    return options;
  }

  private async addLink(): Promise<void> {
    if (!this.activeEntity || !this.newLinkKey || !this.newLinkPeerId) return;
    const option = this.linkOptionsFor(this.activeEntity.type).find((o) => o.key === this.newLinkKey);
    if (!option) return;

    const selfRef: Ref = { type: this.activeEntity.type, id: this.activeEntity.id };
    const peerRef: Ref = { type: option.peerType, id: this.newLinkPeerId };
    const link: Link =
      option.direction === "out"
        ? { type: option.rel.type, source: selfRef, target: peerRef }
        : { type: option.rel.type, source: peerRef, target: selfRef };

    this.linkBusy = true;
    this.drawerError = "";
    try {
      await api.link(link);
      this.newLinkPeerId = "";
      await this.loadLinks(this.activeEntity);
      this.drawerNotice = `Linked ${link.source.id} —[${link.type}]→ ${link.target.id}.`;
    } catch (error) {
      this.drawerError = error instanceof Error ? error.message : String(error);
    } finally {
      this.linkBusy = false;
    }
  }

  private async removeLink(link: Link): Promise<void> {
    if (!this.activeEntity) return;
    this.linkBusy = true;
    this.drawerError = "";
    try {
      await api.unlink(link);
      await this.loadLinks(this.activeEntity);
      this.drawerNotice = `Removed link ${link.type}.`;
    } catch (error) {
      this.drawerError = error instanceof Error ? error.message : String(error);
    } finally {
      this.linkBusy = false;
    }
  }

  // -- Delete confirmation ------------------------------------------------------------

  private async requestDelete(entity: Entity): Promise<void> {
    const knownCount =
      this.activeEntity?.type === entity.type && this.activeEntity?.id === entity.id
        ? this.outgoingLinks.length + this.incomingLinks.length
        : null;
    this.confirmDelete = { entity, linkCount: knownCount };
    if (knownCount === null) {
      try {
        const [outgoing, incoming] = await Promise.all([
          api.links({ source_type: entity.type, source_id: entity.id }),
          api.links({ target_type: entity.type, target_id: entity.id }),
        ]);
        if (this.confirmDelete?.entity.type === entity.type && this.confirmDelete?.entity.id === entity.id) {
          this.confirmDelete = { entity, linkCount: outgoing.length + incoming.length };
        }
      } catch {
        // Leave linkCount null if link inspection is unavailable.
      }
    }
  }

  private async performDelete(): Promise<void> {
    const target = this.confirmDelete?.entity;
    if (!target) return;
    this.deleting = true;
    this.errorBanner = "";
    try {
      await api.deleteEntity(target.type, target.id);
      this.removeCached(target.type, target.id);
      if (this.activeEntity?.type === target.type && this.activeEntity?.id === target.id) {
        this.closeDrawer();
      }
      this.confirmDelete = null;
      this.flashNotice(`Deleted ${target.type} '${target.id}'.`);
    } catch (error) {
      this.errorBanner = error instanceof Error ? error.message : String(error);
      this.confirmDelete = null;
    } finally {
      this.deleting = false;
    }
  }

  // -- Column selection & local filtering ---------------------------------------------

  private summaryColumns(schema: OntologyEntityType): OntologyProperty[] {
    const nonIdentity = schema.properties.filter((p) => !p.identity);
    const maxCols = MEDALLION_TYPES.has(schema.label) ? 4 : 3;
    const chosen: OntologyProperty[] = [];
    for (const name of SUMMARY_PRIORITY) {
      const found = nonIdentity.find((p) => p.name === name);
      if (found && chosen.length < maxCols) chosen.push(found);
    }
    for (const prop of nonIdentity) {
      if (chosen.length >= maxCols) break;
      if (!chosen.includes(prop)) chosen.push(prop);
    }
    return chosen;
  }

  private latestVersionOf(entity: Entity): EntityVersion | undefined {
    if (this.activeEntity && this.activeEntity.type === entity.type && this.activeEntity.id === entity.id && this.entityHistory.length > 0) {
      return this.entityHistory[this.entityHistory.length - 1];
    }
    return this.versionsByKey.get(`${entity.type}:${entity.id}`);
  }

  private filteredEntities(type: string): Entity[] {
    let list = this.entitiesByType.get(type) ?? [];
    if (MEDALLION_TYPES.has(type) && this.tierFilter !== "all") {
      list = list.filter((entity) => (this.versionsByKey.get(`${entity.type}:${entity.id}`)?.tier ?? "bronze") === this.tierFilter);
    }
    const needle = this.searchQuery.trim().toLowerCase();
    if (!needle) return list;
    return list.filter((entity) => {
      if (entity.id.toLowerCase().includes(needle)) return true;
      for (const value of Object.values(entity.properties)) {
        if (value === null || value === undefined) continue;
        const text = typeof value === "string" ? value : JSON.stringify(value);
        if (text.toLowerCase().includes(needle)) return true;
      }
      return false;
    });
  }

  private async runMedallionAction(action: "silver" | "gold" | "revoke"): Promise<void> {
    const entity = this.activeEntity;
    if (!entity) return;
    this.medallionBusy = true;
    this.drawerError = "";
    this.drawerNotice = "";
    try {
      const grounding = this.groundingInput.trim();
      const version =
        action === "revoke"
          ? await api.revokeEntity(entity.type, entity.id, {})
          : await api.promoteEntity(entity.type, entity.id, {
              target_tier: action,
              ...(grounding ? { grounding } : {}),
            });
      const updated: Entity = { type: version.type, id: version.id, properties: version.properties ?? entity.properties };
      this.activeEntity = updated;
      this.populateForm(updated);
      const next = new Map(this.entitiesByType);
      const items = (next.get(updated.type) ?? []).map((item) => (item.id === updated.id ? updated : item));
      next.set(updated.type, items);
      this.entitiesByType = next;
      const nextVersions = new Map(this.versionsByKey);
      nextVersions.set(`${updated.type}:${updated.id}`, version);
      this.versionsByKey = nextVersions;
      this.entityHistory = await api.entityHistory(updated.type, updated.id).catch(() => this.entityHistory);
      this.groundingInput = "";
      this.drawerNotice =
        action === "revoke"
          ? `Revoked ${updated.type}/${updated.id} (v${version.version}, excluded from agent hydration).`
          : `Promoted ${updated.type}/${updated.id} to ${action} (v${version.version}).`;
    } catch (error) {
      this.drawerError = error instanceof Error ? error.message : String(error);
    } finally {
      this.medallionBusy = false;
    }
  }

  // -- Render -------------------------------------------------------------------------

  render(): TemplateResult {
    const ontology = this.ontology;
    const readableTypes = ontology?.entity_types.filter((t) => this.canRead(t.label)) ?? [];
    const memoryTypes = readableTypes.filter((t) => MEMORY_TYPES.has(t.label));
    const coreTypes = readableTypes.filter((t) => !MEMORY_TYPES.has(t.label));
    const currentSchema = this.schemaOf(this.selectedType);
    const showingSearch = this.searchQuery.trim().length >= 3 && this.searchHits !== null;

    return html`
      <div class="wa-stack wa-gap-l">
        <div class="wa-split wa-align-items-end wa-gap-m">
          <div class="wa-stack wa-gap-2xs">
            <h1 class="page-title">Knowledge</h1>
            <p class="page-subtitle">
              Inspect, edit, link, and prune entities in the knowledge base. Forms and link rules are generated directly from the active ontology and gated by your role scopes.
            </p>
          </div>
          <div class="wa-cluster wa-gap-xs wa-align-items-center">
            ${this.selectedType && this.canWrite(this.selectedType)
              ? html`<wa-button size="small" variant="brand" @click=${() => this.openCreate(this.selectedType)}>
                  <wa-icon slot="start" name="plus"></wa-icon>
                  New ${this.selectedType}
                </wa-button>`
              : nothing}
            <wa-button size="small" appearance="outlined" ?disabled=${this.loading} @click=${() => void this.loadAll()}>
              <wa-icon slot="start" name="arrows-rotate"></wa-icon>
              Refresh
            </wa-button>
          </div>
        </div>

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
              ${this.noticeBanner}
            </wa-callout>`
          : nothing}

        ${this.loading && ontology === null
          ? html`<div class="inspector-card empty-state wa-cluster wa-gap-s wa-justify-content-center wa-align-items-center">
              <wa-spinner></wa-spinner>
              <span>Loading ontology and knowledge base…</span>
            </div>`
          : readableTypes.length === 0
            ? html`<div class="inspector-card empty-state">
                Your active role (<strong>${this.me?.role ?? "none"}</strong>) does not have read scopes on any knowledge base entity types.
              </div>`
            : html`
                <div class="kb-layout">
                  <aside class="kb-rail wa-stack wa-gap-m" aria-label="Entity types">
                    ${memoryTypes.length > 0 ? this.renderTypeGroup("Neuro-Symbolic", memoryTypes) : nothing}
                    ${coreTypes.length > 0 ? this.renderTypeGroup("Core Entities", coreTypes) : nothing}
                  </aside>

                  <section class="wa-stack wa-gap-m kb-main">
                    <div class="kb-toolbar wa-cluster wa-gap-s wa-align-items-center">
                      <wa-input
                        class="kb-search-input"
                        size="small"
                        with-clear
                        placeholder="Search KB (3+ chars for full-text search, or filter table)…"
                        .value=${this.searchQuery}
                        @input=${(event: Event) => this.onSearchInput(valueOf(event))}
                        @wa-clear=${() => this.clearSearch()}
                      >
                        <wa-icon slot="start" name="magnifying-glass"></wa-icon>
                      </wa-input>
                      <wa-select
                        class="kb-scope-select"
                        size="small"
                        aria-label="Search scope"
                        .value=${this.searchScope}
                        @change=${(event: Event) => {
                          this.searchScope = valueOf(event) === "type" ? "type" : "all";
                          if (this.searchQuery.trim().length >= 3) {
                            void this.runSearch(this.searchQuery.trim());
                          }
                        }}
                      >
                        <wa-option value="all">All types</wa-option>
                        <wa-option value="type">${this.selectedType || "Selected"} only</wa-option>
                      </wa-select>
                      ${MEDALLION_TYPES.has(this.selectedType) && !showingSearch
                        ? html`<wa-select
                            class="kb-scope-select"
                            size="small"
                            aria-label="Authority tier filter"
                            .value=${this.tierFilter}
                            @change=${(event: Event) => {
                              const next = valueOf(event);
                              this.tierFilter = next === "gold" || next === "silver" || next === "bronze" ? next : "all";
                            }}
                          >
                            <wa-option value="all">All tiers</wa-option>
                            <wa-option value="gold">Gold (canon)</wa-option>
                            <wa-option value="silver">Silver (verified)</wa-option>
                            <wa-option value="bronze">Bronze (ephemeral)</wa-option>
                          </wa-select>`
                        : nothing}
                      ${this.searching ? html`<wa-spinner></wa-spinner>` : nothing}
                    </div>

                    ${showingSearch
                      ? this.renderSearchResults()
                      : currentSchema
                        ? this.renderEntityTable(currentSchema)
                        : html`<div class="inspector-card empty-state">Select an entity type on the left.</div>`}
                  </section>
                </div>
              `}
      </div>
      ${this.renderEditorDrawer()}
      ${this.renderDeleteDialog()}
    `;
  }

  private renderTypeGroup(heading: string, types: OntologyEntityType[]): TemplateResult {
    return html`
      <div class="wa-stack wa-gap-2xs">
        <span class="kb-rail-heading">${heading}</span>
        ${types.map((t) => {
          const count = this.entitiesByType.get(t.label)?.length ?? 0;
          const writable = this.canWrite(t.label);
          const selected = this.selectedType === t.label && this.searchHits === null;
          return html`
            <button
              type="button"
              class="nav-item wa-split wa-align-items-center"
              aria-current=${selected ? "page" : "false"}
              @click=${() => {
                this.selectedType = t.label;
                if (this.searchHits !== null) this.clearSearch();
              }}
            >
              <span class="wa-cluster wa-gap-xs wa-align-items-center">
                <span>${t.label}</span>
                ${!writable ? html`<wa-icon name="lock" class="kb-lock-icon" label="Read-only"></wa-icon>` : nothing}
              </span>
              <wa-badge variant=${selected ? "brand" : "neutral"} pill>${count}</wa-badge>
            </button>
          `;
        })}
      </div>
    `;
  }

  private renderSearchResults(): TemplateResult {
    const hits = this.searchHits ?? [];
    return html`
      <div class="wa-stack wa-gap-s">
        <div class="wa-split wa-align-items-center">
          <span class="muted">
            Full-text search for <strong class="mono">${this.searchQuery.trim()}</strong>: ${hits.length} match${hits.length === 1 ? "" : "es"}
          </span>
          <wa-button size="small" appearance="plain" @click=${() => this.clearSearch()}>Clear search</wa-button>
        </div>
        <div class="data-panel">
          ${hits.length === 0
            ? html`<div class="empty-state">No entities matched that query.</div>`
            : html`<table class="data-table">
                <thead>
                  <tr>
                    <th>Type</th>
                    <th>ID</th>
                    <th>Summary</th>
                    <th>Match</th>
                  </tr>
                </thead>
                <tbody>
                  ${hits.map((hit) => {
                    const active = this.activeEntity?.type === hit.entity.type && this.activeEntity?.id === hit.entity.id;
                    return html`<tr class="clickable" aria-selected=${active} @click=${() => void this.openEntity(hit.entity)}>
                      <td><wa-tag size="small" variant="neutral">${hit.entity.type}</wa-tag></td>
                      <td class="mono">${hit.entity.id}</td>
                      <td>${entityLabel(hit.entity) || html`<span class="muted">—</span>`}</td>
                      <td><wa-tag size="small" variant="brand">${Math.round(hit.score * 100)}%</wa-tag></td>
                    </tr>`;
                  })}
                </tbody>
              </table>`}
        </div>
      </div>
    `;
  }

  private renderEntityTable(schema: OntologyEntityType): TemplateResult {
    const rows = this.filteredEntities(schema.label);
    const total = this.entitiesByType.get(schema.label)?.length ?? 0;
    const columns = this.summaryColumns(schema);
    const writable = this.canWrite(schema.label);

    return html`
      <div class="wa-stack wa-gap-s">
        <div class="wa-split wa-align-items-center wa-gap-s">
          <div class="wa-cluster wa-gap-xs wa-align-items-center">
            <h2 class="section-heading">${schema.label}</h2>
            <wa-tag size="small" variant="neutral">${rows.length}${rows.length !== total ? ` of ${total}` : ""}</wa-tag>
            ${!writable ? html`<wa-tag size="small" variant="neutral">read-only</wa-tag>` : nothing}
          </div>
          ${schema.description ? html`<span class="muted">${schema.description}</span>` : nothing}
        </div>

        <div class="data-panel">
          ${rows.length === 0
            ? html`<div class="empty-state">
                ${total === 0 ? `No ${schema.label} entities stored yet.` : `No ${schema.label} entities match "${this.searchQuery.trim()}".`}
              </div>`
            : html`<table class="data-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    ${columns.map((col) => html`<th>${col.name}</th>`)}
                    ${writable ? html`<th class="kb-actions-col"></th>` : nothing}
                  </tr>
                </thead>
                <tbody>
                  ${rows.map((entity) => {
                    const selected = this.activeEntity?.type === entity.type && this.activeEntity?.id === entity.id;
                    return html`<tr class="clickable" aria-selected=${selected} @click=${() => void this.openEntity(entity)}>
                      <td class="mono">${entity.id}</td>
                      ${columns.map((col) => this.renderSummaryCell(col, entity.properties[col.name]))}
                      ${writable
                        ? html`<td class="kb-actions-col">
                            <wa-button
                              size="small"
                              appearance="plain"
                              variant="danger"
                              aria-label=${`Delete ${entity.type} ${entity.id}`}
                              @click=${(event: Event) => {
                                event.stopPropagation();
                                void this.requestDelete(entity);
                              }}
                            >
                              <wa-icon name="trash"></wa-icon>
                            </wa-button>
                          </td>`
                        : nothing}
                    </tr>`;
                  })}
                </tbody>
              </table>`}
        </div>
      </div>
    `;
  }

  private renderSummaryCell(prop: OntologyProperty, value: unknown): TemplateResult {
    if (value === undefined || value === null || value === "") {
      return html`<td class="muted">—</td>`;
    }
    if (this.enumOf(prop.type) && typeof value === "string") {
      return html`<td><wa-tag size="small" variant=${tagVariant(value)}>${value}</wa-tag></td>`;
    }
    if (prop.type === "boolean") {
      return html`<td><wa-tag size="small" variant=${value ? "success" : "neutral"}>${value ? "true" : "false"}</wa-tag></td>`;
    }
    return html`<td>${formatCell(value)}</td>`;
  }

  private renderEditorDrawer(): TemplateResult {
    const open = this.drawerMode !== "closed";
    const schema = this.schemaOf(this.activeType);
    const writable = this.activeType !== "" && this.canWrite(this.activeType);
    const label =
      this.drawerMode === "create"
        ? `New ${this.activeType}`
        : this.activeEntity
          ? `${this.activeEntity.type} / ${this.activeEntity.id}`
          : "Knowledge Entity";

    return html`
      <wa-drawer
        class="detail-drawer"
        placement="end"
        light-dismiss
        label=${label}
        ?open=${open}
        @wa-after-hide=${(event: Event) => {
          if (event.target === event.currentTarget) this.closeDrawer();
        }}
      >
        ${open && schema
          ? html`
              <div class="wa-stack wa-gap-l">
                ${this.drawerError
                  ? html`<wa-callout variant="danger">
                      <wa-icon slot="icon" name="circle-exclamation"></wa-icon>
                      ${this.drawerError}
                    </wa-callout>`
                  : nothing}
                ${this.drawerNotice
                  ? html`<wa-callout variant="success">
                      <wa-icon slot="icon" name="circle-check"></wa-icon>
                      ${this.drawerNotice}
                    </wa-callout>`
                  : nothing}
                ${!writable
                  ? html`<wa-callout variant="neutral">
                      <wa-icon slot="icon" name="lock"></wa-icon>
                      Read-only under your active role (missing <span class="mono">${schema.label}:write</span>).
                    </wa-callout>`
                  : nothing}

                <form class="wa-stack wa-gap-m" @submit=${(event: SubmitEvent) => void this.saveForm(event)}>
                  ${this.drawerMode === "edit" && this.activeEntity
                    ? (() => {
                        const latest = this.latestVersionOf(this.activeEntity);
                        const tier = latest?.tier;
                        const status = latest?.status;
                        return html`<div class="wa-stack wa-gap-xs">
                        <div class="wa-cluster wa-gap-xs wa-align-items-center">
                          <wa-tag size="small" variant="brand">${this.activeEntity.type}</wa-tag>
                          <span class="mono">${this.activeEntity.id}</span>
                          ${tier
                            ? html`<wa-tag size="small" variant=${tagVariant(tier)}>${tier}</wa-tag>`
                            : nothing}
                          ${status
                            ? html`<wa-tag size="small" variant=${tagVariant(status)}>${status}</wa-tag>`
                            : nothing}
                        </div>
                        ${writable && MEDALLION_TYPES.has(this.activeEntity.type)
                          ? html`<div class="wa-stack wa-gap-xs">
                              <wa-input
                                size="small"
                                label="Empirical grounding (for Silver promotion)"
                                placeholder="e.g. commit:abc123; pytest tests/test_medallion.py"
                                .value=${this.groundingInput}
                                @input=${(event: Event) => {
                                  this.groundingInput = (event.target as HTMLInputElement).value;
                                }}
                              ></wa-input>
                              <div class="wa-cluster wa-gap-xs wa-align-items-center">
                                <wa-button
                                  size="small"
                                  appearance="outlined"
                                  variant="brand"
                                  ?loading=${this.medallionBusy}
                                  ?disabled=${this.medallionBusy || tier === "silver" || tier === "gold"}
                                  @click=${() => void this.runMedallionAction("silver")}
                                >
                                  Promote to Silver
                                </wa-button>
                                <wa-button
                                  size="small"
                                  appearance="outlined"
                                  variant="warning"
                                  ?loading=${this.medallionBusy}
                                  ?disabled=${this.medallionBusy || tier === "gold"}
                                  @click=${() => void this.runMedallionAction("gold")}
                                >
                                  Promote to Gold
                                </wa-button>
                                <wa-button
                                  size="small"
                                  appearance="outlined"
                                  variant="danger"
                                  ?loading=${this.medallionBusy}
                                  ?disabled=${this.medallionBusy || status === "revoked" || status === "superseded"}
                                  @click=${() => void this.runMedallionAction("revoke")}
                                >
                                  Revoke
                                </wa-button>
                              </div>
                            </div>`
                          : nothing}
                      </div>`;
                      })()
                    : nothing}

                  ${schema.properties.map((prop) => this.renderPropertyField(prop, writable))}

                  ${writable
                    ? html`<div class="wa-cluster wa-gap-xs wa-align-items-center">
                        <wa-button type="submit" variant="brand" ?disabled=${this.saving || Object.keys(this.jsonErrors).length > 0}>
                          ${this.saving ? "Saving…" : this.drawerMode === "create" ? `Create ${schema.label}` : "Save changes"}
                        </wa-button>
                        <wa-button
                          type="button"
                          appearance="outlined"
                          ?disabled=${this.saving}
                          @click=${() => this.populateForm(this.activeEntity)}
                        >
                          Reset
                        </wa-button>
                      </div>`
                    : nothing}
                </form>

                ${this.drawerMode === "edit" && this.activeEntity ? this.renderLinksPanel(this.activeEntity) : nothing}

                ${this.drawerMode === "edit" && this.activeEntity ? this.renderHistoryPanel() : nothing}

                ${this.drawerMode === "edit" && this.activeEntity && writable
                  ? html`
                      <wa-divider></wa-divider>
                      <div class="action-box wa-stack wa-gap-s">
                        <div class="wa-split wa-align-items-center wa-gap-s">
                          <div class="wa-stack wa-gap-2xs">
                            <strong class="text-danger">Danger zone</strong>
                            <span class="muted">Deleting this entity also removes all incoming and outgoing links.</span>
                          </div>
                          <wa-button
                            size="small"
                            variant="danger"
                            appearance="outlined"
                            @click=${() => void this.requestDelete(this.activeEntity!)}
                          >
                            <wa-icon slot="start" name="trash"></wa-icon>
                            Delete ${this.activeEntity.type}
                          </wa-button>
                        </div>
                      </div>
                    `
                  : nothing}
              </div>
            `
          : nothing}
      </wa-drawer>
    `;
  }

  private renderPropertyField(prop: OntologyProperty, writable: boolean): TemplateResult {
    if (prop.identity && this.drawerMode === "edit") {
      return html``;
    }

    const disabled = !writable || this.saving;
    const label = prop.required || prop.identity ? `${prop.name} *` : prop.name;
    const enumValues = this.enumOf(prop.type);
    const current = this.formValues[prop.name];

    if (enumValues) {
      const selectedVal = typeof current === "string" ? current : "";
      const selectedDesc = enumValues.find((item) => item.value === selectedVal)?.description;
      const hint = selectedDesc ?? prop.description ?? undefined;
      return html`
        <wa-select
          label=${label}
          hint=${hint ?? ""}
          .value=${selectedVal}
          ?required=${prop.required}
          ?disabled=${disabled}
          @change=${(event: Event) => this.updateField(prop, valueOf(event))}
        >
          ${!prop.required ? html`<wa-option value="">— unset —</wa-option>` : nothing}
          ${enumValues.map((item) => html`<wa-option value=${item.value}>${item.value}</wa-option>`)}
        </wa-select>
      `;
    }

    if (prop.type === "boolean") {
      const isSet = current !== undefined;
      return html`
        <div class="wa-split wa-align-items-center kb-switch-row">
          <wa-switch
            ?checked=${Boolean(current)}
            ?disabled=${disabled}
            @change=${(event: Event) => this.updateField(prop, checkedOf(event))}
          >
            ${label}${!isSet ? " (unset)" : ""}
          </wa-switch>
          ${!prop.required && isSet && writable
            ? html`<wa-button size="small" appearance="plain" @click=${() => this.updateField(prop, undefined)}>Clear</wa-button>`
            : nothing}
        </div>
      `;
    }

    if (prop.type === "integer" || prop.type === "float") {
      return html`
        <wa-input
          type="number"
          step=${prop.type === "integer" ? "1" : "any"}
          label=${label}
          hint=${prop.description ?? ""}
          .value=${typeof current === "string" ? current : ""}
          ?required=${prop.required || prop.identity}
          ?disabled=${disabled}
          @input=${(event: Event) => this.updateField(prop, valueOf(event))}
        ></wa-input>
      `;
    }

    if (prop.type === "json") {
      const jsonError = this.jsonErrors[prop.name];
      return html`
        <div class="wa-stack wa-gap-2xs">
          <wa-textarea
            class="kb-code-input"
            label=${`${label} (JSON)`}
            hint=${prop.description ?? "Enter valid JSON array, object, or scalar."}
            rows="4"
            resize="auto"
            .value=${typeof current === "string" ? current : ""}
            ?required=${prop.required}
            ?disabled=${disabled}
            @input=${(event: Event) => this.updateField(prop, valueOf(event))}
          ></wa-textarea>
          ${jsonError ? html`<span class="text-danger mono">${jsonError}</span>` : nothing}
        </div>
      `;
    }

    const stringVal = typeof current === "string" ? current : "";
    const useTextarea = !prop.identity && (LONG_TEXT_FIELDS.has(prop.name) || stringVal.length > 90 || stringVal.includes("\n"));
    if (useTextarea) {
      return html`
        <wa-textarea
          label=${label}
          hint=${prop.description ?? ""}
          rows="3"
          resize="auto"
          .value=${stringVal}
          ?required=${prop.required}
          ?disabled=${disabled}
          @input=${(event: Event) => this.updateField(prop, valueOf(event))}
        ></wa-textarea>
      `;
    }

    return html`
      <wa-input
        label=${label}
        hint=${prop.identity ? `Unique identity for this ${this.activeType}.` : (prop.description ?? "")}
        .value=${stringVal}
        ?required=${prop.required || prop.identity}
        ?disabled=${disabled}
        @input=${(event: Event) => this.updateField(prop, valueOf(event))}
      ></wa-input>
    `;
  }

  private renderLinksPanel(entity: Entity): TemplateResult {
    const linkOptions = this.linkOptionsFor(entity.type);
    const chosenOption = linkOptions.find((o) => o.key === this.newLinkKey);
    const candidatePeers = chosenOption ? (this.entitiesByType.get(chosenOption.peerType) ?? []) : [];

    return html`
      <wa-divider></wa-divider>
      <div class="wa-stack wa-gap-m">
        <div class="wa-split wa-align-items-center">
          <h3 class="section-heading">Relationships</h3>
          <wa-tag size="small" variant="neutral">${this.outgoingLinks.length + this.incomingLinks.length}</wa-tag>
        </div>

        ${this.loadingLinks
          ? html`<div class="wa-cluster wa-gap-xs wa-align-items-center muted">
              <wa-spinner></wa-spinner>
              <span>Loading links…</span>
            </div>`
          : html`
              <div class="wa-stack wa-gap-s">
                <div class="wa-stack wa-gap-2xs">
                  <span class="kb-rail-heading">Outgoing (${this.outgoingLinks.length})</span>
                  ${this.outgoingLinks.length === 0
                    ? html`<span class="muted">None</span>`
                    : this.outgoingLinks.map((link) => this.renderLinkRow(link, "out"))}
                </div>

                <div class="wa-stack wa-gap-2xs">
                  <span class="kb-rail-heading">Incoming (${this.incomingLinks.length})</span>
                  ${this.incomingLinks.length === 0
                    ? html`<span class="muted">None</span>`
                    : this.incomingLinks.map((link) => this.renderLinkRow(link, "in"))}
                </div>
              </div>
            `}

        ${linkOptions.length > 0
          ? html`
              <div class="action-box wa-stack wa-gap-s">
                <span class="kb-rail-heading">Add relationship</span>
                <wa-select
                  size="small"
                  label="Relationship"
                  placeholder="Select relationship type"
                  .value=${this.newLinkKey}
                  ?disabled=${this.linkBusy}
                  @change=${(event: Event) => {
                    this.newLinkKey = valueOf(event);
                    this.newLinkPeerId = "";
                    const nextOpt = linkOptions.find((o) => o.key === this.newLinkKey);
                    if (nextOpt && !this.entitiesByType.has(nextOpt.peerType)) {
                      void this.reloadType(nextOpt.peerType);
                    }
                  }}
                >
                  <wa-option value="">Choose relationship…</wa-option>
                  ${linkOptions.map((opt) => html`<wa-option value=${opt.key}>${opt.label}</wa-option>`)}
                </wa-select>

                ${chosenOption
                  ? html`
                      <wa-select
                        size="small"
                        label=${chosenOption.peerType}
                        placeholder=${`Choose ${chosenOption.peerType}`}
                        .value=${this.newLinkPeerId}
                        ?disabled=${this.linkBusy}
                        @change=${(event: Event) => (this.newLinkPeerId = valueOf(event))}
                      >
                        <wa-option value="">Choose ${chosenOption.peerType}…</wa-option>
                        ${candidatePeers.map((peer) => {
                          const desc = entityLabel(peer);
                          return html`<wa-option value=${peer.id}>${peer.id}${desc ? ` — ${desc}` : ""}</wa-option>`;
                        })}
                      </wa-select>
                      <div class="wa-cluster wa-gap-xs">
                        <wa-button
                          size="small"
                          variant="brand"
                          ?disabled=${this.linkBusy || !this.newLinkPeerId}
                          @click=${() => void this.addLink()}
                        >
                          <wa-icon slot="start" name="link"></wa-icon>
                          ${this.linkBusy ? "Linking…" : "Add link"}
                        </wa-button>
                      </div>
                    `
                  : nothing}
              </div>
            `
          : nothing}
      </div>
    `;
  }

  private renderLinkRow(link: Link, direction: "out" | "in"): TemplateResult {
    const peer = direction === "out" ? link.target : link.source;
    const canRemove = this.canEditLink(link.source.type, link.target.type);
    const peerEntity = this.entitiesByType.get(peer.type)?.find((e) => e.id === peer.id);
    const peerDesc = peerEntity ? entityLabel(peerEntity) : "";

    return html`
      <div class="kb-link-row wa-split wa-align-items-center wa-gap-xs">
        <div class="wa-cluster wa-gap-xs wa-align-items-center">
          <wa-tag size="small" variant="neutral" class="mono">${link.type}</wa-tag>
          <span class="muted">${direction === "out" ? "→" : "←"}</span>
          <button type="button" class="kb-ref-button mono" @click=${() => void this.openRef(peer)}>
            ${peer.type}:${peer.id}
          </button>
          ${peerDesc ? html`<span class="muted">${peerDesc}</span>` : nothing}
        </div>
        ${canRemove
          ? html`<wa-button
              size="small"
              appearance="plain"
              variant="danger"
              aria-label=${`Remove ${link.type} link`}
              ?disabled=${this.linkBusy}
              @click=${() => void this.removeLink(link)}
            >
              <wa-icon name="link-slash"></wa-icon>
            </wa-button>`
          : nothing}
      </div>
    `;
  }

  private renderHistoryPanel(): TemplateResult {
    const versions = [...this.entityHistory].reverse();
    return html`
      <wa-divider></wa-divider>
      <div class="wa-stack wa-gap-s">
        <div class="wa-split wa-align-items-center">
          <div class="wa-cluster wa-gap-xs wa-align-items-center">
            <strong>Bi-Temporal History</strong>
            <wa-badge variant="neutral" pill>${versions.length}</wa-badge>
          </div>
          ${this.loadingHistory ? html`<wa-spinner></wa-spinner>` : nothing}
        </div>
        ${versions.length === 0
          ? html`<p class="muted">No version history recorded yet.</p>`
          : html`
              <div class="wa-stack wa-gap-xs">
                ${versions.map(
                  (v) => html`
                    <div class="kb-link-row wa-stack wa-gap-2xs">
                      <div class="wa-cluster wa-gap-xs wa-align-items-center">
                        <wa-tag size="small" variant="neutral" class="mono">v${v.version}</wa-tag>
                        <wa-tag size="small" variant=${v.op === "revoke" || v.op === "delete" ? "danger" : v.op === "promote" ? "success" : "brand"}>${v.op}</wa-tag>
                        <wa-tag size="small" variant=${tagVariant(v.tier)}>${v.tier}</wa-tag>
                        <wa-tag size="small" variant=${tagVariant(v.status)}>${v.status}</wa-tag>
                        ${v.authored_by ? html`<span class="muted">by ${v.authored_by}</span>` : nothing}
                      </div>
                      <div class="muted mono" style="font-size: 0.78rem;">
                        recorded: ${v.recorded_at}${v.superseded_at ? ` → ${v.superseded_at}` : " (current)"}
                      </div>
                      <div class="muted mono" style="font-size: 0.78rem;">
                        valid: [${v.valid_from} .. ${v.valid_to ?? "∞"}]
                      </div>
                      ${v.grounding ? html`<div class="muted" style="font-size: 0.82rem;">grounding: <span class="mono">${v.grounding}</span></div>` : nothing}
                    </div>
                  `,
                )}
              </div>
            `}
      </div>
    `;
  }

  private renderDeleteDialog(): TemplateResult {
    const target = this.confirmDelete;
    return html`
      <wa-dialog
        label="Delete knowledge entity"
        ?open=${target !== null}
        @wa-after-hide=${(event: Event) => {
          if (event.target === event.currentTarget && !this.deleting) {
            this.confirmDelete = null;
          }
        }}
      >
        ${target
          ? html`
              <div class="wa-stack wa-gap-s">
                <p>
                  Permanently delete <wa-tag size="small" variant="neutral">${target.entity.type}</wa-tag>
                  <strong class="mono">${target.entity.id}</strong>?
                </p>
                ${target.linkCount !== null && target.linkCount > 0
                  ? html`<wa-callout variant="warning">
                      <wa-icon slot="icon" name="triangle-exclamation"></wa-icon>
                      This will also remove <strong>${target.linkCount}</strong> incident relationship link${target.linkCount === 1 ? "" : "s"}.
                    </wa-callout>`
                  : html`<p class="muted">Any incoming or outgoing links connected to this entity will also be removed.</p>`}
              </div>
            `
          : nothing}
        <wa-button slot="footer" appearance="outlined" data-dialog="close" ?disabled=${this.deleting}>Cancel</wa-button>
        <wa-button slot="footer" variant="danger" ?disabled=${this.deleting} @click=${() => void this.performDelete()}>
          ${this.deleting ? "Deleting…" : "Delete permanently"}
        </wa-button>
      </wa-dialog>
    `;
  }
}
