const LEGACY_KEY = "aspirova:pending-apply";
export const PENDING_APPLY_KEY = "aspirova:pending-apply:v2";
export const DAY_MS = 24 * 60 * 60 * 1000;
const MAX_ENTRIES = 20;

type Entries = Record<string, number>;
type PendingApplies = Map<string, Entries>;

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function pruneEntries(value: unknown, now: number): Entries {
  if (!isRecord(value)) return {};
  const current = Object.entries(value).filter((entry): entry is [string, number] => {
    const at = entry[1];
    return typeof at === "number" && at >= now - DAY_MS && at <= now;
  });
  return Object.fromEntries(current.sort((a, b) => b[1] - a[1]).slice(0, MAX_ENTRIES));
}

function updatePendingApplies<T>(update: (pending: PendingApplies, now: number) => T): T | undefined {
  try {
    const storage = window.localStorage;
    const raw = storage.getItem(PENDING_APPLY_KEY);
    let stored: unknown = null;
    if (raw !== null) {
      try {
        stored = JSON.parse(raw);
      } catch {
        // Discard corrupt data. The next apply click can still record an entry.
      }
    }

    const now = Date.now();
    const pending: PendingApplies = new Map();
    if (isRecord(stored)) {
      for (const [userId, value] of Object.entries(stored)) {
        const entries = pruneEntries(value, now);
        if (Object.keys(entries).length > 0) pending.set(userId, entries);
      }
    }

    const result = update(pending, now);
    if (pending.size === 0) {
      if (raw !== null) storage.removeItem(PENDING_APPLY_KEY);
    } else {
      const next = JSON.stringify(Object.fromEntries(pending));
      if (next !== raw) storage.setItem(PENDING_APPLY_KEY, next);
    }
    return result;
  } catch {
    // Applying still works when storage is unavailable.
    return undefined;
  }
}

export function clearLegacyPendingApply(): void {
  try {
    window.localStorage.removeItem(LEGACY_KEY);
  } catch {
    // Ignore storage restrictions.
  }
}

export function recordPendingApply(userId: string, slug: string): void {
  updatePendingApplies((pending, now) => {
    const entries = pending.get(userId) ?? {};
    delete entries[slug];
    const newestFirst = Object.entries(entries);
    newestFirst.unshift([slug, now]);
    pending.set(userId, Object.fromEntries(newestFirst.slice(0, MAX_ENTRIES)));
  });
}

export function getPendingApply(userId: string, slug: string): number | undefined {
  return updatePendingApplies((pending) => {
    const entries = pending.get(userId);
    return entries && Object.hasOwn(entries, slug) ? entries[slug] : undefined;
  });
}

export function clearPendingApply(userId: string, slug: string): void {
  updatePendingApplies((pending) => {
    const entries = pending.get(userId);
    if (!entries) return;
    delete entries[slug];
    if (Object.keys(entries).length === 0) pending.delete(userId);
  });
}

export function clearPendingAppliesForUser(userId: string): void {
  updatePendingApplies((pending) => pending.delete(userId));
}
