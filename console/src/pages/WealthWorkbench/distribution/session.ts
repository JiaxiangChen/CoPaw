import type { DistributeTarget } from "../types";
import type { Institution } from "./api";
import { InstitutionIndex } from "./tree";

export const BATCH_WINDOW_MS = 500;
type RequestStatus = "waiting" | "loading" | "error";
interface Intent {
  selected: boolean;
  order: number;
  excludesEmpty?: boolean;
}
export interface DistributionSnapshot {
  current: string | null;
  selected: DistributeTarget[];
  people: DistributeTarget[] | undefined;
  statuses: Map<string, RequestStatus>;
  errors: Map<string, string>;
  anchors: string[];
  emptyInstitutions: string[];
  blocked: boolean;
}
type QueryPeople = (
  nodes: Institution[],
  signal: AbortSignal,
) => Promise<DistributeTarget[]>;

/** One form owns its queue/cache. The tree cache has a separate, longer lifetime. */
export class DistributionSession {
  readonly index: InstitutionIndex;
  private queriedIds = new Map<string, Set<string>>();
  private cache = new Map<string, DistributeTarget[]>();
  private selected = new Map<string, DistributeTarget>();
  // Keep the institutions used to select each recipient separate from API metadata.
  private selectionScopes = new Map<string, Set<string>>();
  private intents = new Map<string, Intent>();
  private pendingSelections = new Set<string>();
  private pendingExclusions = new Set<string>();
  private personIntents = new Map<string, Intent>();
  private anchors = new Set<string>();
  private emptyInstitutions = new Set<string>();
  private statuses = new Map<string, RequestStatus>();
  private errors = new Map<string, string>();
  private queue = new Map<string, number>();
  private current: string | null = null;
  private order = 0;
  private active: AbortController | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private disposed = false;
  private listeners = new Set<() => void>();
  private snapshot: DistributionSnapshot;

  constructor(
    root: Institution,
    initial: DistributeTarget[],
    private query: QueryPeople,
    private onChange: (snapshot: DistributionSnapshot) => void = () => {},
  ) {
    this.index = new InstitutionIndex(root);
    initial.forEach((user) => this.selected.set(user.sapId, user));
    this.snapshot = this.buildSnapshot();
  }
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };
  getSnapshot = () => this.snapshot;
  dispose() {
    this.disposed = true;
    this.active?.abort();
    if (this.timer) clearTimeout(this.timer);
    this.listeners.clear();
  }
  people(code: string): DistributeTarget[] | undefined {
    return this.cache.get(code);
  }
  restoreInstitutionPeople(people: DistributeTarget[]) {
    if (this.disposed) return;
    const byInstitution = new Map<string, DistributeTarget[]>();
    for (const code of this.index.nodes.keys()) byInstitution.set(code, []);

    for (const user of people) {
      const path = this.index.path(user.bbkOrgId ?? "");
      // An unrecognized institution could belong to any subtree.
      if (!path.length) return;
      for (const node of path) byInstitution.get(node.mOrgCode)?.push(user);
    }

    for (const [code, users] of byInstitution) {
      if (!this.queriedIds.has(code) && !this.statuses.has(code)) {
        this.cachePeople(code, users);
      }
    }
    this.emit();
  }
  matchedInstitution(sapId: string) {
    let matched: string | undefined;
    for (const [code, ids] of this.queriedIds) {
      if (
        ids.has(sapId) &&
        (matched === undefined || this.index.contains(matched, code))
      )
        matched = code;
    }
    return matched;
  }
  private orgIntent(code: string): Intent | undefined {
    let latest: Intent | undefined;
    for (const [scope, intent] of this.intents) {
      if (
        this.index.contains(scope, code) &&
        (!latest || latest.order < intent.order)
      )
        latest = intent;
    }
    return latest;
  }
  isPendingSelection(code: string) {
    return this.pendingSelections.has(code);
  }
  private hasExcludedEmptyDescendant(code: string) {
    return [...(this.index.descendants.get(code) ?? [])].some(
      (scope) =>
        this.people(scope)?.length === 0 &&
        this.orgIntent(scope)?.excludesEmpty === true,
    );
  }
  isInstitutionSelected(code: string) {
    const people = this.people(code);
    if (!people) {
      const intent = this.orgIntent(code);
      if (this.hasExcludedDescendant(code)) return false;
      if (
        intent?.selected === false &&
        [...this.intents].some(
          ([scope, selection]) =>
            selection === intent && this.isExcluded(scope),
        )
      )
        return false;
      if (this.pendingSelections.has(code))
        return this.statuses.get(code) !== "error";

      let parent = this.index.parents.get(code);
      while (parent !== undefined) {
        const parentPeople = this.people(parent);
        if (parentPeople)
          return this.inheritsSelection(code, parent, parentPeople);
        parent = this.index.parents.get(parent);
      }
      return false;
    }
    if (!people.length && !this.emptyInstitutions.has(code)) return false;
    return (
      people.every((user) => this.isPersonSelectedIn(code, user)) &&
      !this.hasExcludedDescendant(code)
    );
  }
  private inheritsSelection(
    code: string,
    parent: string,
    people: DistributeTarget[],
  ) {
    if (this.isInstitutionSelected(parent)) return true;

    // A whole-institution exclusion only affects its own subtree.
    const otherExclusions = [...this.intents.keys()].filter(
      (scope) =>
        this.index.contains(parent, scope) &&
        !this.index.contains(scope, code) &&
        !this.index.contains(code, scope) &&
        this.isExcluded(scope),
    );
    return (
      otherExclusions.length > 0 &&
      people.every(
        (user) =>
          this.isPersonSelectedIn(parent, user) ||
          otherExclusions.some((scope) => this.includesPerson(scope, user)),
      )
    );
  }
  private hasExcludedDescendant(code: string) {
    return [...(this.index.descendants.get(code) ?? [])].some(
      (scope) => scope !== code && this.isExcluded(scope),
    );
  }
  private isExcluded(code: string) {
    const intent = this.intents.get(code);
    if (intent?.selected !== false || this.orgIntent(code) !== intent)
      return false;

    const people = this.people(code);
    return (
      !people?.length ||
      people.some((user) => !this.isPersonSelectedIn(code, user))
    );
  }
  cancelPending(code: string) {
    this.intents.set(code, { selected: false, order: ++this.order });
    this.clearPendingSelections(code);
    // Cancelling a failed bulk operation must preserve recipients selected before it.
    for (const user of this.selected.values()) {
      if (this.isPersonSelectedIn(code, user))
        this.personIntents.set(user.sapId, {
          selected: true,
          order: ++this.order,
        });
    }
    this.prune();
    this.emit();
    this.schedule();
  }
  private wants(code: string) {
    return this.orgIntent(code)?.selected === true;
  }
  private includesPerson(code: string, user: DistributeTarget) {
    return this.queriedIds.get(code)?.has(user.sapId) ?? false;
  }
  isPersonSelectedIn(code: string, user: DistributeTarget) {
    const selected = this.selected.get(user.sapId);
    if (!selected) return false;
    const scopes = this.selectionScopes.get(user.sapId);
    if (!scopes) {
      return this.includesPerson(code, user);
    }
    return [...scopes].some((scope) =>
      this.selectionCovers(code, scope, selected),
    );
  }
  hasSelectedPeopleInSubtree(code: string) {
    for (const user of this.selected.values()) {
      if (this.isPersonSelectedIn(code, user)) return true;
    }
    for (const [scope, people] of this.cache) {
      if (
        scope !== code &&
        this.index.contains(code, scope) &&
        people.some((user) => this.isPersonSelectedIn(scope, user))
      )
        return true;
    }
    return false;
  }
  private selectionCovers(code: string, scope: string, user: DistributeTarget) {
    return (
      this.index.contains(code, scope) ||
      (this.index.contains(scope, code) && this.includesPerson(code, user))
    );
  }
  private selectPerson(user: DistributeTarget, scope: string | null) {
    this.selected.set(user.sapId, user);
    if (scope !== null) {
      const scopes = this.selectionScopes.get(user.sapId) ?? new Set<string>();
      scopes.add(scope);
      this.selectionScopes.set(user.sapId, scopes);
    }
  }
  private deselectPerson(user: DistributeTarget, code?: string | null) {
    const scopes = this.selectionScopes.get(user.sapId);
    if (code && scopes) {
      for (const scope of scopes) {
        if (this.selectionCovers(code, scope, user)) scopes.delete(scope);
      }
      if (scopes.size) return;
    }
    this.selected.delete(user.sapId);
    this.selectionScopes.delete(user.sapId);
  }
  private applyIntents(users: DistributeTarget[], scopes: string[]) {
    for (const user of users) {
      // Lookup results may refresh metadata, but only unfinished choices add recipients.
      const selectionScope = scopes.find((code) =>
        this.includesPerson(code, user),
      );
      if (selectionScope === undefined) {
        if (this.selected.has(user.sapId)) this.selected.set(user.sapId, user);
        continue;
      }
      let latest = this.personIntents.get(user.sapId);
      for (const [scope, intent] of this.intents) {
        if (
          this.selectionCovers(scope, selectionScope, user) &&
          (!latest || latest.order < intent.order)
        )
          latest = intent;
      }
      if (latest?.selected || (!latest && this.selected.has(user.sapId)))
        this.selectPerson(user, selectionScope);
      else if (latest && this.isPersonSelectedIn(selectionScope, user))
        this.deselectPerson(user, selectionScope);
    }
  }
  private buildSnapshot(): DistributionSnapshot {
    const blocked = [...this.statuses].some(
      ([code, status]) =>
        status !== "error" ||
        (this.wants(code) && this.pendingSelections.has(code)) ||
        this.pendingExclusions.has(code),
    );
    return {
      current: this.current,
      selected: [...this.selected.values()],
      people:
        this.current && this.queriedIds.has(this.current)
          ? this.cache.get(this.current)
          : undefined,
      statuses: new Map(this.statuses),
      errors: new Map(this.errors),
      anchors: [...this.anchors],
      emptyInstitutions: [...this.emptyInstitutions],
      blocked,
    };
  }
  private emit() {
    if (this.disposed) return;
    for (const code of this.emptyInstitutions) {
      if (this.people(code)?.length || this.hasExcludedEmptyDescendant(code))
        this.emptyInstitutions.delete(code);
    }
    for (const anchor of this.anchors) {
      if (
        !this.emptyInstitutions.has(anchor) &&
        ![...this.selected.values()].some((user) =>
          this.isPersonSelectedIn(anchor, user),
        )
      )
        this.anchors.delete(anchor);
    }
    this.snapshot = this.buildSnapshot();
    this.onChange(this.snapshot);
    this.listeners.forEach((listener) => listener());
  }
  view(code: string) {
    this.current = code;
    this.enqueue(code);
    this.prune();
    this.emit();
    this.schedule();
  }
  toggleInstitution(code: string) {
    const people = this.queriedIds.has(code) ? this.cache.get(code) : undefined;
    const status = this.statuses.get(code);
    const pending =
      this.isPendingSelection(code) &&
      (status === "waiting" || status === "loading");
    const full = this.isInstitutionSelected(code);
    if (pending && !full) {
      this.cancelPending(code);
      return;
    }
    if (full) {
      this.removeInstitution(code);
      return;
    }
    this.current = code;
    this.intents.set(code, { selected: true, order: ++this.order });
    this.clearPendingExclusions(code);
    if (people) {
      this.applyIntents(people, [code]);
      this.addSelectionAnchor(code);
    } else {
      this.pendingSelections.add(code);
    }
    this.enqueue(code);
    this.prune();
    this.emit();
    this.schedule();
  }
  removeInstitution(code: string) {
    const needsLookup =
      code !== this.index.root.mOrgCode &&
      !this.queriedIds.has(code) &&
      this.isInstitutionSelected(code);
    const excludesEmpty = [...this.emptyInstitutions].some((scope) =>
      this.index.contains(code, scope),
    );
    this.intents.set(code, {
      selected: false,
      order: ++this.order,
      excludesEmpty,
    });
    this.clearPendingSelections(code);
    this.clearPendingExclusions(code);
    if (needsLookup) {
      this.pendingExclusions.add(code);
      this.enqueue(code);
    }
    for (const empty of this.emptyInstitutions) {
      if (this.index.contains(code, empty) || this.index.contains(empty, code))
        this.emptyInstitutions.delete(empty);
    }
    for (const user of this.selected.values()) {
      if (
        !needsLookup &&
        (code === this.index.root.mOrgCode ||
          this.isPersonSelectedIn(code, user))
      )
        this.deselectPerson(user, code);
    }
    for (const anchor of this.anchors) {
      if (this.index.contains(code, anchor)) this.anchors.delete(anchor);
    }
    this.prune();
    this.emit();
    this.schedule();
  }
  togglePerson(user: DistributeTarget) {
    const selected = this.current
      ? !this.isPersonSelectedIn(this.current, user)
      : !this.selected.has(user.sapId);
    this.personIntents.set(user.sapId, { selected, order: ++this.order });
    if (selected) {
      this.selectPerson(user, this.current);
      if (this.current) this.anchors.add(this.current);
    } else this.deselectPerson(user, this.current);
    this.emit();
  }
  selectPeople(users: DistributeTarget[]) {
    const current = this.current;
    const selected = !users.every((user) =>
      current
        ? this.isPersonSelectedIn(current, user)
        : this.selected.has(user.sapId),
    );
    const order = ++this.order;
    for (const user of users) {
      this.personIntents.set(user.sapId, { selected, order });
      if (selected) this.selectPerson(user, this.current);
      else this.deselectPerson(user, this.current);
    }
    if (selected && this.current) this.anchors.add(this.current);
    this.emit();
  }
  removeRecipients(users: DistributeTarget[]) {
    const order = ++this.order;
    for (const user of users) {
      this.deselectPerson(user);
      this.personIntents.set(user.sapId, { selected: false, order });
    }
    this.emit();
  }
  clear() {
    this.removeInstitution(this.index.root.mOrgCode);
  }
  retry(code: string) {
    this.enqueue(code);
    this.emit();
    this.schedule();
  }
  private clearPendingSelections(code: string) {
    for (const pending of this.pendingSelections) {
      if (this.index.contains(code, pending))
        this.pendingSelections.delete(pending);
    }
  }
  private clearPendingExclusions(code: string) {
    for (const pending of this.pendingExclusions) {
      if (this.index.contains(code, pending))
        this.pendingExclusions.delete(pending);
    }
  }
  private addSelectionAnchor(code: string) {
    for (const scope of this.index.descendants.get(code) ?? []) {
      if (this.people(scope)?.length === 0 && this.wants(scope))
        this.emptyInstitutions.add(scope);
    }
    if (this.people(code)?.length === 0) {
      if (this.isInstitutionSelected(code)) this.anchors.add(code);
      return;
    }
    // Pending bulk choices must not regroup recipients already selected elsewhere.
    if (this.people(code)?.some((user) => this.isPersonSelectedIn(code, user)))
      this.anchors.add(code);
  }
  private cachePeople(code: string, users: DistributeTarget[]) {
    this.cache.set(code, users);
    this.queriedIds.set(code, new Set(users.map(({ sapId }) => sapId)));
  }
  private enqueue(code: string) {
    if (
      this.queriedIds.has(code) ||
      this.statuses.get(code) === "loading" ||
      this.queue.has(code)
    )
      return;
    this.queue.set(code, Date.now());
    this.statuses.set(code, "waiting");
    this.errors.delete(code);
  }
  private prune() {
    for (const [code, status] of this.statuses) {
      if (status === "loading") continue;
      if (
        this.queriedIds.has(code) ||
        (!this.wants(code) &&
          !this.pendingExclusions.has(code) &&
          this.current !== code)
      ) {
        this.statuses.delete(code);
        this.errors.delete(code);
        this.queue.delete(code);
      }
    }
  }
  private schedule() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    if (this.disposed || this.active || !this.queue.size) return;
    const first = Math.min(...this.queue.values());
    const remaining = BATCH_WINDOW_MS - (Date.now() - first);
    if (remaining > 0)
      this.timer = setTimeout(() => {
        void this.flush();
      }, remaining);
    else void this.flush();
  }
  private async flush() {
    this.timer = null;
    if (this.disposed || this.active) return;
    this.prune();
    // Each scope needs its own flat response, including for queued selections.
    const code = this.queue.keys().next().value;
    if (code === undefined) {
      this.emit();
      return;
    }
    this.queue.delete(code);
    this.statuses.set(code, "loading");
    const controller = new AbortController();
    this.active = controller;
    this.emit();
    try {
      const users = await this.query(
        [this.index.nodes.get(code)!],
        controller.signal,
      );
      if (this.disposed) return;
      this.cachePeople(code, users);
      if (this.pendingExclusions.delete(code)) this.applyIntents(users, [code]);
      const completed = [...this.pendingSelections].filter((code) =>
        this.queriedIds.has(code),
      );
      this.applyIntents(users, completed);
      completed.forEach((code) => {
        this.addSelectionAnchor(code);
        this.pendingSelections.delete(code);
      });
      this.statuses.delete(code);
      this.errors.delete(code);
      if (this.current && !this.statuses.has(this.current))
        this.enqueue(this.current);
      this.prune();
    } catch (error) {
      if (this.disposed) return;
      const message =
        error instanceof Error ? error.message : "人员查询失败，请重试";
      this.statuses.set(code, "error");
      this.errors.set(code, message);
      this.prune();
    } finally {
      this.active = null;
      if (!this.disposed) {
        this.emit();
        this.schedule();
      }
    }
  }
}
