import { readerDetails, type ReaderDetails } from "./eligibilityComparison";
import type { AccountMe } from "./types";

let entry: { token: string; userId: string; details: ReaderDetails | null; revision: number; loaded: boolean } | null = null;
let revision = 0;
const listeners = new Set<() => void>();

export function setEligibilitySession(token?: string, userId?: string) {
  if (entry?.token === token && entry?.userId === userId) return;
  entry = token && userId ? (entry?.userId === userId
    ? { ...entry, token }
    : { token, userId, details: null, revision: ++revision, loaded: false }) : null;
  listeners.forEach(listener => listener());
}

export function publishEligibility(token: string, account: AccountMe, readRevision?: number) {
  if (entry?.token !== token || (readRevision !== undefined && readRevision !== entry.revision)) return;
  const details = readerDetails(account);
  if (entry.loaded && JSON.stringify(entry.details) === JSON.stringify(details)) return;
  entry = { ...entry, details, revision: entry.loaded ? ++revision : entry.revision, loaded: true };
  listeners.forEach(listener => listener());
}

export function eligibilitySnapshot(token?: string) {
  return entry?.token === token ? entry : null;
}

export function subscribeEligibility(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
